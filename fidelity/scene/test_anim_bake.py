"""Animation bake rate through port_kit's viewer, on GLBs this test writes itself.

The pulse moves node "pulse" along X through 0, 1, 0 at 0, 1/60 and 2/60 s (LINEAR). Godot 4.7's default import bakes
animations at 30 Hz, so viewer.read_scene(path) loses the middle pose while the duration stays right; read_scene(path,
60) keeps it. Poses are sampled at every source key and every midpoint and compared with a piecewise-linear
expectation computed here from the source keys (tolerance 1e-5), not with Godot's own numbers. A pulse whose middle
key is flattened, with the same duration and key count, must fail that comparison. A static marker loads unchanged at
every accepted rate, and rates outside (0, 120] other than 0 are refused. The 60 Hz pulse is also packed, saved as a
.scn, reloaded through world_scene and compared again.

The planned cases go through pack/gltf/anim_plan.py and the viewer's plan_rate: the 60 Hz pulse gets 60 and keeps
every pose (also after a .scn round trip), a 25 Hz pulse gets 25 and keeps its peak, the static marker gets 0 and
loads as before, and the 25 and 60 Hz pulses in one GLB are refused (at 60 Hz the 25 Hz peak is lost, shown here). A
plan for other bytes, schema or policy, other flags, an out-of-policy rate (one that is not among the plan's
candidates, or candidates without the base rates), another key-time tolerance, a malformed engine version or (a
planned rate) another engine gives -1; an engine-default plan made on another engine version loads as the old call.

Needs godot on PATH (the flake's scene check); without it only the comparator cases run."""
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO/"pack"/"gltf"))
import anim_plan  # noqa: E402
GODOT = shutil.which("godot")
TOLERANCE = 1e-5
PULSE = [(0.0, 0.0), (1/60, 1.0), (2/60, 0.0)]          # (time s, X)
FLAT = [(0.0, 0.0), (1/60, 0.0), (2/60, 0.0)]
PULSE25 = [(0.0, 0.0), (0.04, 1.0), (0.08, 0.0)]


def ramp(keys):
    """Z of every clip: a straight ramp from 0 to 1 over the clip. It keeps a flattened pulse's track from being
    constant, which Godot's import would drop as immutable."""
    return [(t, t / keys[-1][0]) for t, _ in keys]


def container(doc, binary=b""):
    """A GLB: the JSON chunk, then the BIN chunk when there is one."""
    meta = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    meta += b" " * (-len(meta) % 4)
    binary += b"\0" * (-len(binary) % 4)
    body = struct.pack("<I4s", len(meta), b"JSON") + meta
    if binary:
        body += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def pulse(keys, name="pulse60", fps=60, more=()):
    """One node and one LINEAR translation channel per clip moving X through the keys, Y at 0 and Z on its ramp: the
    clip (keys, name, fps), then each (keys, name, fps) in more, all on the same node."""
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
           "nodes": [{"name": "pulse"}], "bufferViews": [], "accessors": [], "animations": []}
    data = b""
    for keys, name, fps in [(keys, name, fps), *more]:
        times = struct.pack("<%df" % len(keys), *(t for t, _ in keys))
        values = b"".join(struct.pack("<3f", x, 0, z) for (_, x), (_, z) in zip(keys, ramp(keys)))
        first = len(doc["accessors"])
        doc["bufferViews"] += [{"buffer": 0, "byteOffset": len(data), "byteLength": len(times)},
                               {"buffer": 0, "byteOffset": len(data) + len(times), "byteLength": len(values)}]
        doc["accessors"] += [{"bufferView": first, "componentType": 5126, "count": len(keys), "type": "SCALAR",
                              "min": [keys[0][0]], "max": [keys[-1][0]]},
                             {"bufferView": first + 1, "componentType": 5126, "count": len(keys), "type": "VEC3"}]
        doc["animations"].append({"name": name, "extras": {"spindle_fps": fps},
                                  "channels": [{"sampler": 0, "target": {"node": 0, "path": "translation"}}],
                                  "samplers": [{"input": first, "output": first + 1, "interpolation": "LINEAR"}]})
        data += times + values
    doc["buffers"] = [{"byteLength": len(data)}]
    return container(doc, data)


def marker():
    """A static scene: one node at (3, 0, 0), no animation."""
    return container({"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
                      "nodes": [{"name": "marker", "translation": [3, 0, 0]}]})


def expected(keys, t):
    """X at time t by linear interpolation between the source keys, held before the first and after the last."""
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, x0), (t1, x1) in zip(keys, keys[1:]):
        if t <= t1:
            return x0 + (x1 - x0) * (t - t0) / (t1 - t0)
    return keys[-1][1]


def sample_times(keys):
    """Every source key time and every midpoint between neighbouring keys."""
    times = []
    for (t0, _), (t1, _) in zip(keys, keys[1:]):
        times += [t0, (t0 + t1) / 2]
    return times + [keys[-1][0]]


def mismatches(keys, times, samples, tolerance=TOLERANCE):
    """(time, expected X, actual X) for every sample off the expectation (X from the keys, Y 0, Z on the ramp), or
    non-finite."""
    bad = []
    for t, (x, y, z) in zip(times, samples, strict=True):
        want = expected(keys, t)
        if not all(math.isfinite(v) for v in (x, y, z)) or abs(x - want) > tolerance \
                or abs(y) > tolerance or abs(z - expected(ramp(keys), t)) > tolerance:
            bad.append((t, want, x))
    return bad


def source_keys(keys):
    return {t for t, _ in keys}


def probe(cases):
    """Run anim_probe.gd once over the cases in a temporary project holding a copy of port_kit."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = root/"project"
        (project/"addons").mkdir(parents=True)
        shutil.copytree(REPO/"addons"/"port_kit", project/"addons"/"port_kit")
        shutil.copyfile(HERE/"anim_probe.gd", project/"anim_probe.gd")
        (project/"project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="anim-bake"\n')
        rows = []
        for i, case in enumerate(cases):
            path = root/("case%d.glb" % i)
            path.write_bytes(case["blob"])
            row = dict(glb=str(path), rate=case.get("rate", 0), times=case.get("times", []), scn=case.get("scn", False))
            if "plan" in case:
                row["plan"] = str(root/("case%d.plan.json" % i))
                Path(row["plan"]).write_bytes(case["plan"])
            rows.append(row)
        (root/"cases.json").write_text(json.dumps(rows))
        env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp, XDG_CACHE_HOME=tmp, XDG_CONFIG_HOME=tmp)
        result = subprocess.run([GODOT, "--headless", "--audio-driver", "Dummy", "--path", str(project),
                                 "--script", "res://anim_probe.gd", "--", str(root/"cases.json"),
                                 str(root/"result.json")],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        if result.returncode != 0 or "Animation probe complete" not in result.stdout.splitlines() \
                or "leaked at exit" in result.stdout:
            raise AssertionError("anim_probe.gd failed:\n" + result.stdout)
        data = json.loads((root/"result.json").read_text())
        return data["engine"], data["cases"], result.stdout


def plan_bytes(blob, **changes):
    """The plan anim_plan.py writes for blob (default mode) on the engine this test runs, with fields changed."""
    plan = anim_plan.plan(blob, ENGINE[0])
    plan.update(changes)
    return json.dumps(plan).encode()


ENGINE = [None]          # the running Godot's x.y.z, read once before the planned cases are written


def next_patch():
    """The running engine's (major, minor, patch + 1)."""
    major, minor, patch = anim_plan.engine_version(ENGINE[0])
    return major, minor, patch + 1


def engine_version():
    out = subprocess.run([GODOT, "--version"], stdout=subprocess.PIPE, text=True, timeout=60, check=True).stdout
    return ".".join(out.strip().split(".")[:3])


def position_track(record, name):
    """The one position track of animation `name` in a probe record."""
    tracks = [t for t in record["animations"][name]["tracks"] if "samples" in t]
    if len(tracks) != 1:
        raise AssertionError("expected one position track in %s, got %r" % (name, record["animations"][name]))
    return tracks[0]


class Comparator(unittest.TestCase):
    """The expectation and the comparison, without Godot."""

    def test_expectation(self):
        self.assertEqual(sample_times(PULSE), [0, 1/120, 1/60, 3/120, 2/60])
        for t, want in zip(sample_times(PULSE), [0, 0.5, 1, 0.5, 0], strict=True):
            self.assertAlmostEqual(expected(PULSE, t), want, delta=1e-12)
        self.assertEqual((expected(PULSE, -1), expected(PULSE, 1)), (0, 0))

    def test_mismatches(self):
        times = sample_times(PULSE)
        good = [[expected(PULSE, t), 0.0, expected(ramp(PULSE), t)] for t in times]
        self.assertEqual(mismatches(PULSE, times, good), [])
        near = [row[:] for row in good]
        near[2][0] -= 0.9e-5
        self.assertEqual(mismatches(PULSE, times, near), [])
        flat = [row[:] for row in good]
        flat[2][0] = 0.0
        self.assertEqual(mismatches(PULSE, times, flat), [(1/60, 1.0, 0.0)])
        odd = [row[:] for row in good]
        odd[0][1] = float("nan")
        self.assertEqual(len(mismatches(PULSE, times, odd)), 1)
        tilted = [row[:] for row in good]
        tilted[1][2] += 1e-3
        self.assertEqual(mismatches(PULSE, times, tilted), [(1/120, 0.5, 0.5)])
        with self.assertRaises(ValueError):
            mismatches(PULSE, times, good[:-1])

    def test_fixtures(self):
        blob = pulse(PULSE)
        self.assertEqual(blob[:4], b"glTF")
        self.assertEqual(struct.unpack_from("<I", blob, 8)[0], len(blob))
        self.assertEqual(len(pulse(FLAT)), len(blob))         # the flattened pulse differs only in one value
        self.assertNotEqual(pulse(FLAT), blob)


@unittest.skipUnless(GODOT, "needs godot on PATH")
class Bake(unittest.TestCase):
    """One Godot run over every case; each test reads its own rows."""

    @classmethod
    def setUpClass(cls):
        times = sample_times(PULSE)
        cls.cases = {
            "default": dict(blob=pulse(PULSE), rate=0, times=times),
            "60": dict(blob=pulse(PULSE), rate=60, times=times, scn=True),
            "flat60": dict(blob=pulse(FLAT), rate=60, times=times),
            "still0": dict(blob=marker(), rate=0),
            "still60": dict(blob=marker(), rate=60, scn=True),
            "negative": dict(blob=pulse(PULSE), rate=-1),
            "above": dict(blob=pulse(PULSE), rate=121),
            "nan": dict(blob=pulse(PULSE), rate="nan"),
            "inf": dict(blob=pulse(PULSE), rate="inf"),
        }
        engine, rows, cls.log = probe(list(cls.cases.values()))
        cls.engine = engine
        cls.rows = dict(zip(cls.cases, rows, strict=True))

    def track(self, case, part="glb"):
        row = self.rows[case]
        self.assertTrue(row["read"], case)
        return row[part], position_track(row[part], "pulse60")

    def test_default_call_loses_middle_pose(self):
        """The old call (no rate): the duration is right, the pose at 1/60 s is gone."""
        if not self.engine.startswith("4.7."):
            self.skipTest("the 30 Hz default loss is recorded for Godot 4.7, not " + self.engine)
        record, track = self.track("default")
        self.assertAlmostEqual(record["animations"]["pulse60"]["length"], 2/60, delta=TOLERANCE)
        bad = mismatches(PULSE, self.cases["default"]["times"], track["samples"])
        lost = [row for row in bad if row[0] in source_keys(PULSE)]
        self.assertEqual(len(lost), 1, bad)
        self.assertEqual(lost[0][:2], (1/60, 1.0))
        self.assertAlmostEqual(lost[0][2], 0.0, delta=TOLERANCE)

    def test_60hz_keeps_every_pose(self):
        times = self.cases["60"]["times"]
        for part in ("glb", "scn"):
            record, track = self.track("60", part)
            self.assertAlmostEqual(record["animations"]["pulse60"]["length"], 2/60, delta=TOLERANCE)
            self.assertEqual((track["path"], track["keys"]), ("pulse", 3))
            self.assertEqual(mismatches(PULSE, times, track["samples"]), [], part)

    def test_flattened_middle_key_fails(self):
        """Same duration and key count as the pulse: only the comparison against the source keys can catch it."""
        record, track = self.track("flat60")
        good_record, good = self.track("60")
        self.assertEqual(record["animations"]["pulse60"]["length"], good_record["animations"]["pulse60"]["length"])
        self.assertEqual(track["keys"], good["keys"])
        bad = mismatches(PULSE, self.cases["flat60"]["times"], track["samples"])
        self.assertEqual([row[:2] for row in bad if row[0] in source_keys(PULSE)], [(1/60, 1.0)])
        self.assertEqual(mismatches(FLAT, self.cases["flat60"]["times"], track["samples"]), [])

    def test_static_marker_unchanged(self):
        for case in ("still0", "still60"):
            row = self.rows[case]
            self.assertTrue(row["read"], case)
            self.assertEqual(row["glb"], {"players": 0, "animations": {}, "nodes": {"marker": [3.0, 0.0, 0.0]}})
        self.assertEqual(self.rows["still60"]["scn"], self.rows["still0"]["glb"])

    def test_rates_refused(self):
        for case in ("negative", "above", "nan", "inf"):
            self.assertEqual(self.rows[case], {"read": False}, case)
        self.assertIn("Animation bake rate outside", self.log)


class Plans(unittest.TestCase):
    """The planner's choices for these fixtures, without Godot."""

    def test_choices(self):
        self.assertEqual(anim_plan.plan(pulse(PULSE), "4.7.2")["bake_hz"], 60)
        self.assertEqual(anim_plan.plan(pulse(PULSE25, "pulse25", 25), "4.7.2")["bake_hz"], 25)
        self.assertEqual(anim_plan.plan(marker(), "4.7.2")["bake_hz"], 0)
        mixed = pulse(PULSE, more=[(PULSE25, "pulse25", 25)])
        reason = ("no bake rate up to 120 Hz .* 'pulse25', pulse translation, first key off the 120 Hz grid at "
                  "t=0.04 s")
        with self.assertRaisesRegex(ValueError, reason):
            anim_plan.plan(mixed, "4.7.2", "strict")
        fallback = anim_plan.plan(mixed, "4.7.2")
        self.assertEqual((fallback["policy"], fallback["bake_hz"]), ("engine-default", 0))
        self.assertRegex(fallback["reasons"][0], reason)


@unittest.skipUnless(GODOT, "needs godot on PATH")
class Planned(unittest.TestCase):
    """Rates chosen by anim_plan.py and accepted by the viewer's plan_rate, in one Godot run."""

    @classmethod
    def setUpClass(cls):
        ENGINE[0] = engine_version()
        good, slow, still = pulse(PULSE), pulse(PULSE25, "pulse25", 25), marker()
        mixed = pulse(PULSE, more=[(PULSE25, "pulse25", 25)])
        cls.cases = {
            "pulse": dict(blob=good, plan=plan_bytes(good), times=sample_times(PULSE), scn=True),
            "slow": dict(blob=slow, plan=plan_bytes(slow), times=sample_times(PULSE25), scn=True),
            "still": dict(blob=still, plan=plan_bytes(still), scn=True),
            "mixed60": dict(blob=mixed, rate=60, times=sample_times(PULSE25)),
            "mixed default": dict(blob=mixed, plan=plan_bytes(mixed), times=sample_times(PULSE)),
            "mixed old call": dict(blob=mixed, rate=0, times=sample_times(PULSE)),
            "other bytes": dict(blob=good, plan=plan_bytes(pulse(FLAT))),
            "other engine": dict(blob=good, plan=plan_bytes(good, engine="4.6.0")),
            "next patch": dict(blob=good, plan=plan_bytes(good, engine="%d.%d.%d" % next_patch())),
            "no patch": dict(blob=good, plan=plan_bytes(good, engine="%d.%d" % next_patch()[:2])),
            "malformed engine": dict(blob=good, plan=plan_bytes(good, engine=ENGINE[0] + ".stable")),
            "fallback with a rate": dict(blob=good, plan=plan_bytes(good, policy="engine-default")),
            "fallback other engine": dict(blob=mixed, plan=plan_bytes(mixed, engine="4.6.0"),
                                          times=sample_times(PULSE)),
            "fallback malformed engine": dict(blob=mixed, plan=plan_bytes(mixed, engine="4.6.0.stable")),
            "schema": dict(blob=good, plan=plan_bytes(good, schema="loom.animation-plan/2")),
            "policy": dict(blob=good, plan=plan_bytes(good, policy="linear-grid-v0")),
            "trim": dict(blob=good, plan=plan_bytes(good, trim=True)),
            "immutable": dict(blob=good, plan=plan_bytes(good, remove_immutable_tracks=False)),
            "rate above": dict(blob=good, plan=plan_bytes(good, bake_hz=121)),
            "rate not planned": dict(blob=good, plan=plan_bytes(good, bake_hz=45)),
            "hint not recorded": dict(blob=good, plan=plan_bytes(good, bake_hz=25)),
            "no base rates": dict(blob=good, plan=plan_bytes(good, candidates=[60])),
            "other tolerance": dict(blob=good, plan=plan_bytes(good, time_tolerance_s=1e-4)),
            "other ulps": dict(blob=good, plan=plan_bytes(good, time_tolerance_ulps=3)),
            "no ulps": dict(blob=good, plan=plan_bytes(good, time_tolerance_ulps=None)),
            "recorded hint": dict(blob=good, plan=plan_bytes(good, bake_hz=45, candidates=[30, 45, 60, 120])),
            "fraction": dict(blob=good, plan=plan_bytes(good, bake_hz=59.94)),
            "rate text": dict(blob=good, plan=plan_bytes(good, bake_hz="60")),
            "not a plan": dict(blob=good, plan=b"[60]"),
        }
        _, rows, cls.log = probe(list(cls.cases.values()))
        cls.rows = dict(zip(cls.cases, rows, strict=True))

    def test_pulse_60(self):
        row = self.rows["pulse"]
        self.assertEqual(row["plan_rate"], 60)
        for part in ("glb", "scn"):
            track = position_track(row[part], "pulse60")
            self.assertEqual(track["keys"], 3)
            self.assertEqual(mismatches(PULSE, self.cases["pulse"]["times"], track["samples"]), [], part)

    def test_pulse_25(self):
        row = self.rows["slow"]
        self.assertEqual(row["plan_rate"], 25)
        for part in ("glb", "scn"):
            track = position_track(row[part], "pulse25")
            self.assertEqual(mismatches(PULSE25, self.cases["slow"]["times"], track["samples"]), [], part)

    def test_static_unchanged(self):
        row = self.rows["still"]
        self.assertEqual(row["plan_rate"], 0)
        want = {"players": 0, "animations": {}, "nodes": {"marker": [3.0, 0.0, 0.0]}}
        self.assertEqual((row["glb"], row["scn"]), (want, want))

    def test_mixed_at_60_loses_the_25_peak(self):
        """Why the mixed file is refused rather than baked at 60 Hz: its 25 Hz peak does not survive."""
        track = position_track(self.rows["mixed60"]["glb"], "pulse25")
        bad = mismatches(PULSE25, self.cases["mixed60"]["times"], track["samples"])
        self.assertIn(0.04, [row[0] for row in bad])

    def test_fallback_is_the_old_call(self):
        """An engine-default plan reads the GLB exactly as the engine's own call does."""
        row = self.rows["mixed default"]
        self.assertEqual(row["plan_rate"], 0)
        self.assertEqual(row["glb"], self.rows["mixed old call"]["glb"])

    def test_recorded_hint(self):
        """A rate among the plan's candidates beside the base rates is a hint the planner recorded: accepted."""
        self.assertEqual(self.rows["recorded hint"]["plan_rate"], 45)

    def test_fallback_on_any_engine(self):
        """The engine's own call needs no particular engine: an engine-default plan made on another version loads
        the GLB as the old call does. A malformed version is still refused."""
        row = self.rows["fallback other engine"]
        self.assertEqual(row["plan_rate"], 0)
        self.assertEqual(row["glb"], self.rows["mixed old call"]["glb"])

    def test_plans_refused(self):
        for case in ("other bytes", "other engine", "next patch", "malformed engine", "schema", "policy", "trim",
                     "immutable", "rate above", "fraction", "rate text", "not a plan", "fallback with a rate",
                     "fallback malformed engine", "rate not planned", "hint not recorded", "no base rates",
                     "other tolerance", "other ulps", "no ulps"):
            self.assertEqual(self.rows[case], {"read": False, "plan_rate": -1}, case)
        # A version without its patch reads as patch 0: it matches only an x.y.0 engine.
        self.assertEqual(self.rows["no patch"]["plan_rate"], 60 if next_patch()[2] == 1 else -1)
        self.assertIn("Animation plan: malformed engine version " + ENGINE[0] + ".stable", self.log)


if __name__ == "__main__":
    unittest.main()
