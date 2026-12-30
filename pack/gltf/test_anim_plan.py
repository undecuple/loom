"""anim_plan.py on GLBs written here: rate choice, the engine-default fallback (default mode, which never refuses a
file) and refusals (strict mode) for unsupported, past-limit, unfitting and malformed files, engine versions, the
plan record and the command line. No Godot needed (the Godot side is fidelity/scene/test_anim_bake.py)."""
import contextlib
import io
import json
import os
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import anim_plan  # noqa: E402

ENGINE = "4.7.2"
FAKES = [0]


def fake_godot(folder, version, timeout=False, child=None):
    """A stand-in Godot binary in folder: `--version` prints `version` the way Godot does (None: exit 1; with timeout,
    it hangs). With child "hang" it is a wrapper that does not exec: it starts a 20 s sleep sharing its stdout, then
    hangs; with child "leave" it prints the version, starts that sleep and exits. Both write [own PID, sleep's PID] to
    the file named by its .pids attribute. A run applies the viewer's plan rule to the plan after -- GLB --plan PLAN (a
    linear-grid-v1 plan must name this engine version, an engine-default plan loads on any) and prints an import
    report, then appends the plan to folder/plans.jsonl. Every call's arguments go to folder/calls.jsonl."""
    FAKES[0] += 1
    path = Path(folder)/("godot-%d" % FAKES[0])
    pids = Path(folder)/("godot-%d.pids" % FAKES[0])
    path.write_text("#!%s\n" % sys.executable + "VERSION, LOG, HANG, CHILD, PIDS, CALLS = %r, %r, %r, %r, %r, %r\n" % (
        version, str(Path(folder)/"plans.jsonl"), timeout, child, str(pids), str(Path(folder)/"calls.jsonl")) + '''
import json, os, subprocess, sys, time
args = sys.argv[1:]
with open(CALLS, "a") as log:
    log.write(json.dumps(args) + "\\n")
if args == ["--version"]:
    if CHILD:
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        with open(PIDS, "w") as f:
            json.dump([os.getpid(), sleeper.pid], f)
        if CHILD == "leave":
            print(VERSION, flush=True)
            os._exit(0)
        time.sleep(20)
        sys.exit(0)
    if HANG:
        time.sleep(30)
    if VERSION is None:
        sys.exit(1)
    print(VERSION)
    sys.exit(0)

def key(text):
    numbers = []
    for part in text.split("."):
        if not part.isdigit() or len(numbers) == 3:
            break
        numbers.append(int(part))
    return numbers + [0] * (3 - len(numbers))

user = args[args.index("--") + 1:] if "--" in args else []
if "--plan" in user:
    with open(user[user.index("--plan") + 1]) as f:
        plan = json.load(f)
    with open(LOG, "a") as log:
        log.write(json.dumps(plan) + "\\n")
    if plan["policy"] == "linear-grid-v1" and key(plan["engine"]) != key(VERSION):
        print("Invalid animation plan for this GLB and engine")
        sys.exit(2)
print("Imported scene meshes=2 surfaces=2 textured=2 list_triangles=2 bounds=(-1.0, -1.0, 0.0)..(4.0, 1.0, 0.0)")
''')
    path.chmod(0o755)
    return path


def fake_calls(folder):
    """The argument lists the stand-in Godots in folder were called with, in order."""
    log = Path(folder)/"calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def gone(pid, wait=5.0):
    """Whether process pid has ended (no longer listed, or a zombie awaiting its reaper) within wait seconds."""
    deadline = time.monotonic() + wait
    while True:
        try:
            with open("/proc/%d/stat" % pid) as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except FileNotFoundError:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def stop_leftovers(pids):
    """Test cleanup: end each process a stand-in started that is still running, by its own PID."""
    for pid in pids:
        if not gone(pid, 0):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def hanging_godot(folder, stubborn):
    """A stand-in that starts a child, records both PIDs in "pids" and hangs; a stubborn one only notes SIGTERM, in
    "term". Returns the paths (godot, pids, term)."""
    godot, pids, term = Path(folder)/"godot", Path(folder)/"pids", Path(folder)/"term"
    godot.write_text("#!%s\n" % sys.executable + "STUBBORN, PIDS, TERM = %r, %r, %r\n" % (
        stubborn, str(pids), str(term)) + '''
import os, signal, subprocess, sys, time
if STUBBORN:
    signal.signal(signal.SIGTERM, lambda *a: open(TERM, "w").close())
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(PIDS + ".part", "w") as f:
    f.write("%d %d" % (os.getpid(), sleeper.pid))
os.replace(PIDS + ".part", PIDS)
end = time.monotonic() + 60
while time.monotonic() < end:
    time.sleep(0.1)
''')
    godot.chmod(0o755)
    return godot, pids, term


def fake_plans(folder):
    """The plans the stand-in Godots in folder were given, in order."""
    log = Path(folder)/"plans.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def scene(clips=(), nodes=1, edit=None, text=None):
    """A GLB with `nodes` nodes and one animation per clip: dict(name, times, fps (hint), path, interpolation,
    node). Each clip has its own input and output accessors; translation and scale outputs are VEC3, rotation VEC4.
    edit changes the document, text its JSON text."""
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": list(range(nodes))}],
           "nodes": [{"name": "n%d" % i} for i in range(nodes)], "bufferViews": [], "accessors": []}
    data = bytearray()
    animations = []
    for clip in clips:
        times = clip["times"]
        path = clip.get("path", "translation")
        width = 4 if path == "rotation" else 3
        keys = struct.pack("<%df" % len(times), *times)
        values = struct.pack("<%df" % (len(times) * width), *([0.0] * (len(times) * width)))
        first = len(doc["accessors"])
        for blob, kind, count in ((keys, "SCALAR", len(times)), (values, "VEC%d" % width, len(times))):
            doc["bufferViews"].append({"buffer": 0, "byteOffset": len(data), "byteLength": len(blob)})
            doc["accessors"].append({"bufferView": len(doc["bufferViews"]) - 1, "componentType": 5126,
                                     "count": count, "type": kind})
            data.extend(blob)
        animation = {"name": clip["name"],
                     "channels": [{"sampler": 0, "target": {"node": clip.get("node", 0), "path": path}}],
                     "samplers": [{"input": first, "output": first + 1,
                                   "interpolation": clip.get("interpolation", "LINEAR")}]}
        if "fps" in clip:
            animation["extras"] = {"spindle_fps": clip["fps"]}
        animations.append(animation)
    if animations:
        doc["animations"] = animations
    if data:
        doc["buffers"] = [{"byteLength": len(data)}]
    if edit:
        edit(doc)
    meta = json.dumps(doc)
    meta = (text(meta) if text else meta).encode()
    meta += b" " * (-len(meta) % 4)
    body = struct.pack("<I4s", len(meta), b"JSON") + meta
    if data:
        data.extend(b"\0" * (-len(data) % 4))
        body += struct.pack("<I4s", len(data), b"BIN\0") + bytes(data)
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def shared(channels, times):
    """One animation whose `channels` translation channels, one per node, all use one sampler: one input of `times`
    and one output."""
    def edit(doc):
        doc["animations"][0]["channels"] = [{"sampler": 0, "target": {"node": n, "path": "translation"}}
                                            for n in range(channels)]
    return scene([dict(name="shared", times=times)], nodes=channels, edit=edit)


def pulse(name, hz, **extra):
    return dict(name=name, times=[0, 1/hz, 2/hz], fps=hz, **extra)


def rate(blob):
    return anim_plan.plan(blob, ENGINE, "strict")["bake_hz"]


def fallback(blob):
    """The default mode's plan for a file the planner cannot settle: engine-default at rate 0, with its reasons."""
    record = anim_plan.plan(blob, ENGINE)
    assert (record["policy"], record["bake_hz"]) == ("engine-default", 0), record
    return record["reasons"]


class Choice(unittest.TestCase):
    def test_static_scene_is_zero(self):
        for mode in anim_plan.MODES:
            record = anim_plan.plan(scene(), ENGINE, mode)
            self.assertEqual((record["policy"], record["bake_hz"], record["channels"], record["candidates"]),
                             ("linear-grid-v1", 0, 0, []))
            self.assertFalse(anim_plan.recorded(record))
        self.assertEqual(rate(scene(edit=lambda d: d.update(animations=[]))), 0)

    def test_linear_pulse_same_in_both_modes(self):
        blob = scene([pulse("pulse60", 60)])
        default, strict = (anim_plan.plan(blob, ENGINE, mode) for mode in ("default", "strict"))
        self.assertEqual(default, strict)
        self.assertEqual((default["policy"], default["bake_hz"], default["reasons"]), ("linear-grid-v1", 60, []))
        self.assertTrue(anim_plan.recorded(default))

    def test_sixty(self):
        self.assertEqual(rate(scene([pulse("pulse60", 60)])), 60)
        jitter = dict(name="jitter60", times=[k / 60 for k in range(61)], fps=60)
        record = anim_plan.plan(scene([jitter]), ENGINE)
        self.assertEqual((record["bake_hz"], record["source_keys"], record["baked_keys"]), (60, 61, 61))

    def test_twenty_five_only(self):
        self.assertEqual(rate(scene([pulse("pulse25", 25)])), 25)
        # Without the hint the same keys need a candidate on their grid: none up to 120 Hz holds 0.04 s.
        with self.assertRaisesRegex(ValueError, "no bake rate up to 120 Hz"):
            rate(scene([dict(name="pulse25", times=[0, 0.04, 0.08])]))

    def test_mixed_25_and_60(self):
        """Strict refuses it; the default mode falls back to engine-default with the same reason."""
        blob = scene([pulse("pulse60", 60), pulse("pulse25", 25)])
        with self.assertRaises(ValueError) as caught:
            anim_plan.plan(blob, ENGINE, "strict")
        message = str(caught.exception)
        for part in ("no bake rate up to 120 Hz", "candidates 25, 30, 60, 120", "'pulse25'", "n0 translation",
                     "t=0.04 s", "(0.00167 s away; tolerance 1e-05 s)"):
            self.assertIn(part, message)
        reasons = fallback(blob)
        self.assertEqual(len(reasons), 1)
        self.assertEqual("animation plan: " + reasons[0], message)
        record = anim_plan.plan(blob, ENGINE)
        self.assertEqual((record["channels"], record["source_keys"], record["baked_keys"], record["candidates"]),
                         (0, 0, 0, []))
        self.assertTrue(anim_plan.recorded(record))

    def test_smallest_fit_and_actual_keys(self):
        self.assertEqual(rate(scene([dict(name="slow", times=[0, 0.5, 1.0])])), 30)
        self.assertEqual(rate(scene([pulse("pulse30", 30)])), 30)
        self.assertEqual(rate(scene([pulse("pulse120", 120)])), 120)
        # A 25 Hz hint on keys that sit on the 60 Hz grid: the keys decide, not the hint.
        self.assertEqual(rate(scene([dict(name="late25", times=[0.2, 1.2], fps=25)])), 25)
        self.assertEqual(rate(scene([dict(name="late", times=[0.2, 1.0 + 1/60])])), 60)
        # Key times are float32: within 1e-5 s of the grid passes.
        self.assertEqual(rate(scene([dict(name="near", times=[0, 1/60 + 0.9e-5])])), 60)
        with self.assertRaisesRegex(ValueError, "first key off the 120 Hz grid at t=0.0166867"):
            rate(scene([dict(name="off", times=[0, 1/60 + 2e-5])]))

    def test_long_clips_float32(self):
        """Key times are float32: past 256 s an exact 60 Hz key can sit more than 1e-5 s from its grid point, but
        within two float32 steps. A 400 s clip of exact 60 Hz keys plans 60 Hz; a key 1 ms off the grid there falls
        back, and so does a time where float32 cannot place a 120 Hz grid point (from 16384 s on)."""
        record = anim_plan.plan(scene([dict(name="long60", times=[k / 60 for k in range(400 * 60 + 1)])]), ENGINE,
                                "strict")
        self.assertEqual((record["policy"], record["bake_hz"], record["source_keys"]), ("linear-grid-v1", 60, 24001))
        off = dict(name="long-off", times=[k / 60 for k in range(400 * 60)] + [400 + 1e-3])
        self.assertRegex(fallback(scene([off]))[0], r"'long-off', n0 translation, first key off the 120 Hz grid at "
                                                     r"t=400\.001 s \(0\.00101 s away; tolerance 6\.1e-05 s\)")
        coarse = dict(name="coarse", times=[0, 16384 + 1/120])
        self.assertRegex(fallback(scene([coarse]))[0], r"first key off the 120 Hz grid at t=16384 s \(0\.000521 s "
                                                       r"away; tolerance 0\.00391 s\)")
        self.assertEqual([anim_plan.tolerance(t) for t in (0.0, 1.0, 63.9, 400.0, 16384.0)],
                         [1e-5, 1e-5, 1e-5, 2 ** -14, 2 ** -8])

    def test_oversized_hints_ignored(self):
        """A hint too large for a float, or for an int conversion, is ignored like any other hint outside 1..120:
        the key times decide."""
        for fps in (10 ** 400, -10 ** 400, 121, 0, 25.5, float("inf"), True):
            self.assertIsNone(anim_plan.hint({"extras": {"spindle_fps": fps}}), fps)
        self.assertEqual([anim_plan.hint({"extras": {"spindle_fps": fps}}) for fps in (1, 25, 120, 50.0)],
                         [1, 25, 120, 50])
        for number in ("1" + "0" * 400, "-" + "1" * 400, "1" + "0" * 5000, "1e400", "-1e400", "60.5"):
            with self.subTest(digits=len(number)):
                blob = scene([dict(name="p", times=[0, 1/60, 2/60], fps="HINT")],
                             text=lambda meta: meta.replace('"HINT"', number))
                self.assertEqual(rate(blob), 60)
                blob = scene([dict(name="p25", times=[0, 0.04, 0.08], fps="HINT")],
                             text=lambda meta: meta.replace('"HINT"', number))
                self.assertRegex(fallback(blob)[0],
                                 "no bake rate up to 120 Hz holds every key \\(candidates 30, 60, 120\\)")

    def test_distinct_hints_bounded(self):
        """At most MAX_HINTS distinct hints besides the base rates become candidates, so the scans stay bounded: the
        8 smallest are kept and the rest are ignored with a reason, and the plan goes on as usual."""
        hints = [37, 7, 11, 13, 17, 19, 23, 29, 31]          # nine, in no particular order
        clips = [pulse("pulse60", 60)] + [dict(name="h%d" % fps, times=[0, 1.0], fps=fps) for fps in hints + [30, 60]]
        for mode in anim_plan.MODES:
            record = anim_plan.plan(scene(clips), ENGINE, mode)
            self.assertEqual((record["policy"], record["bake_hz"], record["candidates"], record["reasons"]),
                             ("linear-grid-v1", 60, [7, 11, 13, 17, 19, 23, 29, 30, 31, 60, 120],
                              ["ignored 1 spindle_fps hint past the limit of 8 distinct ones: 37 Hz"]))
        self.assertEqual(anim_plan.plan(scene(clips[:-3]), ENGINE)["reasons"], [])
        # A hint beyond the limit that would have fitted does not count: the file falls back, the note kept.
        late = [dict(name="h%d" % fps, times=[0, 1/fps], fps=fps) for fps in sorted(hints)]
        reasons = fallback(scene(late))
        self.assertRegex(reasons[0], "^no bake rate up to 120 Hz")
        self.assertEqual(reasons[-1], "ignored 1 spindle_fps hint past the limit of 8 distinct ones: 37 Hz")

    def test_shared_input_scanned_once(self):
        """Channels sharing one large input: it is read and scanned once per candidate, not once per channel (1.2e8
        time checks here), and the plan is the one a single channel gets, with the counts per channel."""
        times = [k / 60 for k in range(15000)]
        blob = shared(8000, times)
        with patch.object(anim_plan, "MAX_BAKED_KEYS", 10 ** 9):
            started = time.monotonic()
            record = anim_plan.plan(blob, ENGINE, "strict")
            took = time.monotonic() - started
        self.assertLess(took, 2.0)
        self.assertEqual((record["policy"], record["bake_hz"], record["candidates"], record["channels"],
                          record["source_keys"], record["baked_keys"]),
                         ("linear-grid-v1", 60, [30, 60, 120], 8000, 8000 * 15000, 8000 * 15000))
        self.assertEqual({**record, "glb_sha256": "", "channels": 1, "source_keys": 15000, "baked_keys": 15000},
                         {**anim_plan.plan(shared(1, times), ENGINE), "glb_sha256": ""})

    def test_baked_bound_before_scanning(self):
        """A candidate whose bake would pass MAX_BAKED_KEYS ends the search before its scan: 4000 channels on a
        15000-key input bake 3e7 keys even at 30 Hz, so nothing is scanned."""
        blob = shared(4000, [k / 60 for k in range(15000)])
        with patch.object(anim_plan, "off_grid", side_effect=AssertionError("scanned")):
            started = time.monotonic()
            reasons = fallback(blob)
            took = time.monotonic() - started
        self.assertEqual(reasons, ["30000000 baked keys at 30 Hz exceed the limit of 20000000"])
        self.assertLess(took, 3.0)

    def test_hints_only_add_candidates(self):
        for fps in (240, 0, -60, 24.5, True, "60", None):
            hinted = pulse("pulse25", 25)
            hinted["fps"] = fps
            with self.assertRaisesRegex(ValueError, "no bake rate"):
                rate(scene([hinted]))
        self.assertEqual(rate(scene([dict(name="p", times=[0, 1/90, 2/90], fps=90.0)])), 90)
        self.assertEqual(rate(scene([dict(name="p", times=[0, 1/60], fps=25)])), 60)

    def test_every_channel_checked(self):
        two = scene([pulse("a", 60), pulse("b", 60, node=1)], nodes=2)
        self.assertEqual(rate(two), 60)
        with self.assertRaisesRegex(ValueError, "'b', n1 rotation"):
            rate(scene([pulse("a", 60), dict(name="b", times=[0, 0.004], path="rotation", node=1)], nodes=2))
        self.assertEqual(rate(scene([dict(name="s", times=[0, 1/60], path="scale")])), 60)


class Refusals(unittest.TestCase):
    def refused(self, blob, pattern):
        """Malformed: refused in strict mode; the default mode records it and keeps the engine's own call."""
        self.unsettled(blob, pattern)

    def unsettled(self, blob, pattern):
        """Outside what the planner reads: refused in strict mode, engine-default with the reason by default."""
        with self.assertRaisesRegex(ValueError, pattern):
            anim_plan.plan(blob, ENGINE, "strict")
        self.assertRegex(" | ".join(fallback(blob)), pattern)

    def test_times(self):
        for times, pattern in (([0, float("nan")], "finite"), ([0, float("inf")], "finite"),
                               ([-0.1, 0], "non-negative"), ([0, 0.5, 0.5], "increase strictly"),
                               ([0, 0.5, 0.25], "increase strictly")):
            self.refused(scene([dict(name="t", times=times)]), pattern)

    def test_unsupported(self):
        for interpolation in ("STEP", "CUBICSPLINE"):
            self.unsettled(scene([dict(pulse("p", 60), interpolation=interpolation)]),
                         "unsupported %s interpolation" % interpolation)

        def weights(doc):
            doc["animations"][0]["channels"][0]["target"]["path"] = "weights"
        self.unsettled(scene([pulse("p", 60)], edit=weights), "unsupported channel path 'weights'")

        def no_node(doc):
            del doc["animations"][0]["channels"][0]["target"]["node"]
        self.unsettled(scene([pulse("p", 60)], edit=no_node), "unsupported .* without a target node")

        def sparse(doc):
            doc["accessors"][0]["sparse"] = {"count": 1}
        self.unsettled(scene([pulse("p", 60)], edit=sparse), "unsupported sparse accessor")

        def short(doc):
            doc["accessors"][0]["componentType"] = 5123
        self.unsettled(scene([pulse("p", 60)], edit=short), "unsupported accessor 0 component type")

        def external(doc):
            doc["buffers"][0]["uri"] = "keys.bin"
        self.unsettled(scene([pulse("p", 60)], edit=external), "unsupported external buffer")

    def test_every_unsupported_track_listed(self):
        """Each unsupported track is a reason, and LINEAR tracks beside them are still checked."""
        blob = scene([dict(pulse("a", 60), interpolation="STEP"), dict(pulse("b", 60), interpolation="CUBICSPLINE"),
                      pulse("c", 60)])
        reasons = fallback(blob)
        self.assertEqual(len(reasons), 2)
        self.assertIn("STEP interpolation in 'a'", reasons[0])
        self.assertIn("CUBICSPLINE interpolation in 'b'", reasons[1])
        with self.assertRaisesRegex(ValueError, "STEP interpolation in 'a' .*\\(and 1 more\\)"):
            anim_plan.plan(blob, ENGINE, "strict")
        bad = scene([dict(pulse("a", 60), interpolation="STEP"), dict(name="c", times=[0, 0.5, 0.25])])
        self.refused(bad, "increase strictly")
        many = scene([dict(pulse("p%d" % i, 60), interpolation="STEP") for i in range(20)])
        reasons = fallback(many)
        self.assertEqual(len(reasons), anim_plan.MAX_REASONS + 1)
        self.assertEqual(reasons[-1], "and 4 more")

    def test_bounds(self):
        edits = {
            "accessor 0 outside its view": lambda d: d["accessors"][0].update(count=4),
            "view outside its buffer": lambda d: d["bufferViews"][0].update(byteOffset=1 << 20),
            "misaligned accessor": lambda d: d["accessors"][0].update(byteOffset=2),
            "invalid byte stride": lambda d: d["bufferViews"][0].update(byteStride=2),
            "invalid accessor index": lambda d: d["animations"][0]["samplers"][0].update(input=9),
            "invalid sampler index": lambda d: d["animations"][0]["channels"][0].update(sampler=1),
            "invalid node index": lambda d: d["animations"][0]["channels"][0]["target"].update(node=5),
            "buffer longer than the BIN chunk": lambda d: d["buffers"][0].update(byteLength=1 << 20),
            "expected SCALAR": lambda d: d["accessors"][0].update(type="VEC2"),
            "accessor 0 is empty": lambda d: d["accessors"][0].update(count=0),
            "output and input counts differ": lambda d: d["accessors"][1].update(count=2),
            "invalid animations": lambda d: d.update(animations={}),
            "invalid accessor count": lambda d: d["accessors"][0].update(count=-1),
        }
        for pattern, edit in edits.items():
            with self.subTest(pattern):
                self.refused(scene([pulse("p", 60)], edit=edit), pattern)

    def test_container(self):
        good = scene([pulse("p", 60)])
        self.refused(good[:16], "expected a GLB")
        self.refused(good + b"\0\0\0\0", "expected a GLB 2.0 container")
        self.refused(b"glTF" + struct.pack("<II", 1, len(good)) + good[12:], "expected a GLB 2.0 container")
        length = struct.unpack_from("<I", good, 12)[0]
        self.refused(good[:12] + struct.pack("<I", length + 4) + good[16:], "BIN chunk out of bounds|invalid JSON")
        hinted = pulse("p", 25)
        hinted["fps"] = float("inf")
        self.refused(scene([hinted]), "non-finite JSON number Infinity")

    def test_limits(self):
        """Past a limit the planner does not read on: strict refuses, the default mode keeps the engine's call."""
        blob = scene([dict(name="many", times=[k / 60 for k in range(100)])])
        with patch.object(anim_plan, "MAX_TIMES", 99):
            self.unsettled(blob, "more than 99 key times")
        with patch.object(anim_plan, "MAX_BAKED_KEYS", 99):
            self.unsettled(blob, "100 baked keys at 60 Hz exceed the limit of 99")
        with patch.object(anim_plan, "MAX_ANIMATIONS", 1):
            self.unsettled(scene([pulse("a", 60), pulse("b", 60)]), "more than 1 animations")
        with patch.object(anim_plan, "MAX_CHANNELS", 1):
            self.unsettled(scene([pulse("a", 60), pulse("b", 60)]), "more than 1 animation channels")
        with patch.object(anim_plan, "MAX_JSON", 16):
            self.unsettled(blob, "JSON chunk larger than the planner's limit of 16 bytes")

    def test_unreadable_data_is_a_reason(self):
        """An error the named checks do not cover is still no refusal by default, and a ValueError in strict mode."""
        with patch.object(anim_plan, "key_times", side_effect=KeyError("x")):
            self.unsettled(scene([pulse("p", 60)]), r"unreadable animation data \(KeyError\)")
        with patch.object(anim_plan, "key_times", side_effect=struct.error("x")):
            self.unsettled(scene([pulse("p", 60)]), r"unreadable animation data \(error\)")

    def test_mode(self):
        with self.assertRaisesRegex(ValueError, "unknown mode 'lenient'"):
            anim_plan.plan(scene(), ENGINE, "lenient")


class Record(unittest.TestCase):
    def test_plan_fields(self):
        blob = scene([pulse("pulse60", 60)])
        record = anim_plan.plan(blob, ENGINE)
        import hashlib
        self.assertEqual(record, {
            "schema": "loom.animation-plan/1", "glb_sha256": hashlib.sha256(blob).hexdigest(),
            "policy": "linear-grid-v1", "bake_hz": 60, "max_hz": 120, "candidates": [30, 60, 120],
            "trim": False, "remove_immutable_tracks": True, "time_tolerance_s": 1e-5, "time_tolerance_ulps": 2,
            "engine": ENGINE,
            "animations": 1, "channels": 1, "source_keys": 3, "baked_keys": 3, "reasons": []})
        self.assertEqual(anim_plan.encode(record), anim_plan.encode(anim_plan.plan(blob, ENGINE)))
        self.assertEqual(anim_plan.pinned_engine(), "4.7.2")

    def test_engine_versions(self):
        """MAJOR.MINOR[.PATCH], compared as numbers with a missing patch read as 0."""
        self.assertEqual(anim_plan.engine_version("4.7.2"), anim_plan.engine_version("4.7.2"))
        self.assertEqual(anim_plan.engine_version("4.8"), anim_plan.engine_version("4.8.0"))
        self.assertNotEqual(anim_plan.engine_version("4.7.2"), anim_plan.engine_version("4.7.3"))
        self.assertEqual(anim_plan.engine_version("10.0.12"), (10, 0, 12))
        for bad in ("4", "4.7.2.1", "4.7.x", "v4.7", "4.07", "4.7.2-stable", "", " 4.7", None, 4.7):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "malformed engine version"):
                anim_plan.plan(scene(), bad)

    def test_godot_version(self):
        """The version a Godot binary reports, as MAJOR.MINOR[.PATCH]; anything else is no version."""
        with tempfile.TemporaryDirectory() as d:
            for printed, want in (("4.7.2.stable.nixpkgs.ed1daf0bf", "4.7.2"), ("4.8.stable.official.0123abc", "4.8"),
                                  ("4.8.1.rc2.official.0123abc", "4.8.1"), ("4.7.3", "4.7.3"),
                                  ("10.0.12.dev.custom_build", "10.0.12")):
                with self.subTest(printed=printed):
                    self.assertEqual(anim_plan.godot_version(fake_godot(d, printed)), want)
            for printed in ("", "Godot Engine v4.7.2", "4.07.stable", "4.7.2.stable\n4.8.stable", "4.7.2-stable",
                            "4.7.2.1.stable", None):
                with self.subTest(printed=printed), \
                        self.assertRaisesRegex(ValueError, "could not read the Godot version"):
                    anim_plan.godot_version(fake_godot(d, printed))
            with self.assertRaisesRegex(ValueError, r"could not read the Godot version \(FileNotFoundError\)"):
                anim_plan.godot_version(Path(d)/"no-godot")
            with self.assertRaisesRegex(ValueError, r"could not read the Godot version \(TimeoutExpired\)"):
                anim_plan.godot_version(fake_godot(d, "4.7.2.stable", timeout=True), timeout=1)

    def test_plan_for_the_running_godot(self):
        """A plan that goes to the viewer names the version of the Godot that will load the GLB, not Loom's pin; a
        static scene and a strict refusal run no Godot."""
        animated, mixed = scene([pulse("pulse60", 60)]), scene([pulse("pulse60", 60), pulse("pulse25", 25)])
        with tempfile.TemporaryDirectory() as d:
            godot = fake_godot(d, "4.8.stable.official.0123abc")
            record = anim_plan.plan_for(animated, godot)
            self.assertEqual((record["policy"], record["bake_hz"], record["engine"]), ("linear-grid-v1", 60, "4.8"))
            self.assertEqual({**record, "engine": ENGINE}, anim_plan.plan(animated, ENGINE))
            self.assertEqual(fake_calls(d), [["--version"]])
            # An engine-default plan holds on any engine: no version is read, and it names Loom's pin.
            self.assertEqual(anim_plan.plan_for(mixed, godot), anim_plan.plan(mixed, ENGINE))
            missing = Path(d)/"no-godot"
            self.assertEqual(anim_plan.plan_for(scene(), missing), anim_plan.plan(scene(), ENGINE))
            self.assertEqual(anim_plan.plan_for(mixed, missing), anim_plan.plan(mixed, ENGINE))
            with self.assertRaisesRegex(ValueError, "no bake rate"):
                anim_plan.plan_for(mixed, missing, "strict")
            self.assertEqual(fake_calls(d), [["--version"]])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                (Path(d)/"good.glb").write_bytes(animated)
                self.assertEqual(anim_plan.main([str(Path(d)/"good.glb"), "--godot", str(godot)]), 0)
            self.assertIn(" engine=4.8 ", out.getvalue())

    def test_unreadable_version_falls_back(self):
        """A Godot whose version cannot be read (odd output, two lines, none, a failure, no binary): a planned rate
        cannot be tied to an engine, so the default mode falls back to engine-default with that reason and strict
        mode refuses. A file that falls back anyway reads no version."""
        animated, mixed = scene([pulse("pulse60", 60)]), scene([pulse("pulse60", 60), pulse("pulse25", 25)])
        with tempfile.TemporaryDirectory() as d:
            for printed in ("4.7.2-custom", "4.7.2.stable\n4.8.stable", "", None, "missing"):
                godot = Path(d)/"no-godot" if printed == "missing" else fake_godot(d, printed)
                with self.subTest(printed=printed):
                    record = anim_plan.plan_for(animated, godot)
                    self.assertEqual((record["policy"], record["bake_hz"], record["engine"]),
                                     ("engine-default", 0, ENGINE))
                    self.assertRegex(record["reasons"][0], "^could not read the Godot version")
                    with self.assertRaisesRegex(ValueError, "could not read the Godot version"):
                        anim_plan.plan_for(animated, godot, "strict")
                    calls = len(fake_calls(d))
                    self.assertEqual(anim_plan.plan_for(mixed, godot)["policy"], "engine-default")
                    self.assertEqual(len(fake_calls(d)), calls)

    def test_version_timeout_stops_its_group(self):
        """A Godot that does not answer in time is stopped with everything it started: a wrapper that hangs after
        starting a sleep, and one that exits leaving the sleep holding its output. Each call returns within a few
        seconds of its timeout, and no process it started is left."""
        with tempfile.TemporaryDirectory() as d:
            for child in ("hang", "leave"):
                godot = fake_godot(d, "4.7.2.stable", child=child)
                pids = Path(str(godot) + ".pids")
                with self.subTest(child=child):
                    try:
                        started = time.monotonic()
                        with self.assertRaisesRegex(ValueError,
                                                    r"could not read the Godot version \(TimeoutExpired\)"):
                            anim_plan.godot_version(godot, timeout=1)
                        self.assertLess(time.monotonic() - started, 6)
                        for pid in json.loads(pids.read_text()):
                            self.assertTrue(gone(pid), "process %d left running" % pid)
                    finally:
                        # Whatever happened, nothing the stand-in started outlives the test (each by its own PID).
                        if pids.exists():
                            self.addCleanup(stop_leftovers, json.loads(pids.read_text()))

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_ctrl_c_stops_its_group(self):
        """Ctrl-C while a Godot is asked for its version stops it and what it started, also one that ignores SIGTERM,
        and also when a second Ctrl-C comes while it is being stopped."""
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        for stubborn, presses in ((False, 1), (True, 1), (True, 2)):
            with self.subTest(stubborn=stubborn, presses=presses), tempfile.TemporaryDirectory() as d:
                godot, pids, term = hanging_godot(d, stubborn)
                pressed = []

                def press(signum, frame):
                    if len(pressed) == presses:
                        return
                    if (term if pressed else pids).exists():
                        pressed.append(1)
                        if len(pressed) < presses:
                            signal.setitimer(signal.ITIMER_REAL, 0.1)
                        os.kill(os.getpid(), signal.SIGINT)
                    else:
                        signal.setitimer(signal.ITIMER_REAL, 0.1)
                old = signal.signal(signal.SIGALRM, press)
                try:
                    signal.setitimer(signal.ITIMER_REAL, 0.1)
                    with self.assertRaises(KeyboardInterrupt):
                        anim_plan.godot_version(godot, timeout=30)
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    self.assertEqual(len(pressed), presses)
                    for pid in map(int, pids.read_text().split()):
                        self.assertTrue(gone(pid), "process %d left running" % pid)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    signal.signal(signal.SIGALRM, old)
                    if pids.exists():
                        stop_leftovers(list(map(int, pids.read_text().split())))

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_sigterm_or_sighup_stops_its_group(self):
        """The planner as its own process: a SIGTERM or SIGHUP ends it as that signal does, and also the Godot it is
        asking for its version, with what that started, also when Godot ignores SIGTERM."""
        ask = "import sys; sys.path.insert(0, sys.argv[1]); import anim_plan; anim_plan.godot_version(sys.argv[2])"
        for sig, stubborn in ((signal.SIGTERM, False), (signal.SIGTERM, True), (signal.SIGHUP, False)):
            with self.subTest(sig=sig.name, stubborn=stubborn), tempfile.TemporaryDirectory() as d:
                godot, pids, _ = hanging_godot(d, stubborn)
                planner = subprocess.Popen([sys.executable, "-I", "-B", "-c", ask,
                                            os.path.dirname(os.path.abspath(anim_plan.__file__)), str(godot)],
                                           preexec_fn=lambda: signal.signal(sig, signal.SIG_DFL))
                try:
                    end = time.monotonic() + 60
                    while not pids.exists() and time.monotonic() < end and planner.poll() is None:
                        time.sleep(0.02)
                    self.assertTrue(pids.exists(), "the stand-in did not start")
                    planner.send_signal(sig)
                    self.assertEqual(planner.wait(timeout=30), -sig)
                    for pid in map(int, pids.read_text().split()):
                        self.assertTrue(gone(pid), "process %d left running" % pid)
                finally:
                    if planner.poll() is None:
                        planner.kill()      # by its own PID
                        planner.wait(timeout=10)
                    if pids.exists():
                        stop_leftovers(list(map(int, pids.read_text().split())))

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_signal_right_after_the_start_stops_its_group(self):
        """Ctrl-C the moment Godot exists, before anything has been waited for."""
        real, started = subprocess.Popen, []

        def start(*args, **kw):
            started.append(real(*args, **kw))
            os.kill(os.getpid(), signal.SIGINT)
            return started[-1]
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        with tempfile.TemporaryDirectory() as d:
            godot, pids, _ = hanging_godot(d, False)
            try:
                with patch.object(subprocess, "Popen", start), self.assertRaises(KeyboardInterrupt):
                    anim_plan.godot_version(godot, timeout=30)
                self.assertTrue(gone(started[0].pid), "Godot left running")
            finally:
                for process in started:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)      # its own group
                        process.wait(timeout=10)
                    process.stdout.close()

    def test_command_line_plans_first(self):
        """--godot is asked its version only when the plan needs it: not for a strict refusal or a static scene, once
        for an animated one."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/"mixed.glb").write_bytes(scene([pulse("pulse60", 60), pulse("pulse25", 25)]))
            (root/"static.glb").write_bytes(scene())
            (root/"good.glb").write_bytes(scene([pulse("pulse60", 60)]))
            godot = str(fake_godot(d, "4.8.stable.official.0123abc"))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(anim_plan.main([str(root/"mixed.glb"), "--godot", godot, "--anim-plan", "strict"]), 1)
                self.assertEqual(anim_plan.main([str(root/"static.glb"), "--godot", godot]), 0)
                self.assertEqual(anim_plan.main([str(root/"mixed.glb"), "--godot", godot]), 0)
                self.assertEqual(fake_calls(d), [])
                self.assertEqual(anim_plan.main([str(root/"good.glb"), "--godot", godot]), 0)
            self.assertEqual(fake_calls(d), [["--version"]])
            self.assertIn(" engine=4.8 ", out.getvalue().splitlines()[-1])

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/"good.glb").write_bytes(scene([pulse("pulse60", 60)]))
            (root/"mixed.glb").write_bytes(scene([pulse("pulse60", 60), pulse("pulse25", 25)]))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(anim_plan.main([str(root/"good.glb"), "--out", str(root/"plan.json")]), 0)
                self.assertEqual(anim_plan.main([str(root/"mixed.glb"), "--out", str(root/"mixed.json"),
                                                 "--anim-plan", "strict"]), 1)
                self.assertEqual(anim_plan.main([str(root/"missing.glb")]), 1)
                self.assertEqual(anim_plan.main([str(root/"mixed.glb"), "--out", str(root/"fallback.json")]), 0)
                self.assertEqual(anim_plan.main([str(root/"good.glb"), "--engine", "4.7.2.stable"]), 1)
            lines = out.getvalue().splitlines()
            self.assertTrue(lines[0].startswith("ANIMATION PLAN PASS policy=linear-grid-v1 bake_hz=60 animations=1 "
                                                "channels=1 source_keys=3 baked_keys=3 engine=4.7.2 sha256="), lines[0])
            self.assertTrue(lines[1].startswith("ANIMATION PLAN FAIL: animation plan: no bake rate"), lines[1])
            self.assertEqual(lines[2], "ANIMATION PLAN FAIL: FileNotFoundError")
            self.assertTrue(lines[3].startswith("ANIMATION PLAN PASS policy=engine-default bake_hz=0 animations=2 "),
                            lines[3])
            self.assertIn(" reasons=1 first: no bake rate up to 120 Hz", lines[3])
            self.assertTrue(lines[4].startswith("ANIMATION PLAN FAIL: animation plan: malformed engine version"),
                            lines[4])
            self.assertEqual(json.loads((root/"plan.json").read_text())["bake_hz"], 60)
            self.assertFalse((root/"mixed.json").exists())
            self.assertEqual(json.loads((root/"fallback.json").read_text())["policy"], "engine-default")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as usage:
                anim_plan.main([])
            self.assertEqual(usage.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
