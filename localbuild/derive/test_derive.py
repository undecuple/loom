"""derive.py: steps run in order on the player's files, rerun only on change, fail cleanly, and never ship."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import derive  # noqa: E402

# A synthetic "title tool": copies its input upper-cased into an output, counting its runs in a log.
TOOL = """import os, sys
src, dst = sys.argv[1], sys.argv[2]
def read(path):
    with open(path) as stream:
        return stream.read()
def write(path, text):
    with open(path, "w") as stream:
        stream.write(text)
with open(os.path.join(os.environ["PORT_DERIVE_OUT"], "..", "..", "runs.log"), "a") as log:
    log.write(os.environ["PORT_DERIVE_STEP"] + "\\n")
if os.environ.get("FAIL_STEP") == os.environ["PORT_DERIVE_STEP"]:
    write(dst, "partial")
    sys.exit(3)
data = read(src) if os.path.isfile(src) else "".join(sorted(os.listdir(src)))
os.makedirs(os.path.dirname(dst), exist_ok=True)
write(dst, data.upper())
"""


class Derive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="derive-test-")
        self.repo, self.inputs, self.work = (os.path.join(self.tmp, d) for d in ("repo", "inputs", "work/derived"))
        os.makedirs(os.path.join(self.repo, "tools"))
        os.makedirs(os.path.join(self.inputs, "USRDIR", "levels"))
        self.write(self.repo, "tools/conv.py", TOOL)
        self.write(self.inputs, "USRDIR/EBOOT.ELF", "eboot bytes")
        self.write(self.inputs, "USRDIR/levels/a.lvl", "level a")
        self.steps = {"schema": "port-derive/1", "steps": [
            {"id": "rtti", "version": "1", "cmd": ["python3", "tools/conv.py", "{in:eboot}", "{out}/rtti.json"],
             "tool_files": ["tools/conv.py"], "inputs": {"eboot": "input:USRDIR/EBOOT.ELF"}, "outputs": ["rtti.json"]},
            {"id": "lift", "version": "1", "cmd": ["python3", "tools/conv.py", "{in:eboot}", "{out}/lift/ppu.cpp"],
             "inputs": {"eboot": "input:USRDIR/EBOOT.ELF"}, "outputs": ["lift"]},
            {"id": "levels", "version": "1", "cmd": ["python3", "tools/conv.py", "{in:rtti}", "{out}/scenes/a.json"],
             "inputs": {"rtti": "step:rtti/rtti.json", "levels": "input:USRDIR/levels"}, "outputs": ["scenes"]}]}
        self.save()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, root, rel, text):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as stream:
            stream.write(text)

    def save(self):
        self.write(self.repo, "steps.json", json.dumps(self.steps))

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = derive.main(list(args))
        return rc, out.getvalue() + err.getvalue()

    def do(self, action, *extra):
        return self.cli(action, "--steps", os.path.join(self.repo, "steps.json"), "--inputs", self.inputs,
                        "--work", self.work, *extra)

    def runs(self):
        path = os.path.join(self.tmp, "work", "runs.log")
        if not os.path.exists(path):
            return []
        with open(path) as stream:
            return stream.read().split()

    def states(self, text):
        return {line.split()[1]: line.split()[0] for line in text.splitlines() if line.split()[:1] in
                (["ok"], ["run"], ["blocked"])}

    def test_plan_runs_nothing_then_run_builds_in_order(self):
        rc, text = self.do("plan")
        self.assertEqual(rc, 0)
        self.assertEqual(self.states(text), {"rtti": "run", "lift": "run", "levels": "run"})
        self.assertEqual(self.runs(), [])
        self.assertFalse(os.path.exists(os.path.join(self.work, "rtti")))
        rc, text = self.do("run")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.runs(), ["rtti", "lift", "levels"])
        with open(os.path.join(self.work, "levels", "scenes", "a.json")) as stream:
            self.assertEqual(stream.read(), "EBOOT BYTES")
        with open(os.path.join(self.work, "rtti", derive.RECORD)) as stream:
            record = json.load(stream)
        self.assertEqual(set(record["inputs"]), {"eboot"})
        self.assertIn("tools/conv.py", record["tool_files"])
        self.assertIn("rtti.json", record["outputs"])
        self.assertTrue(os.path.isfile(os.path.join(self.work, "lift", derive.MARK)))

    def test_rebuilds_only_what_changed(self):
        self.do("run")
        rc, text = self.do("plan")
        self.assertEqual(self.states(text), {"rtti": "ok", "lift": "ok", "levels": "ok"})
        self.do("run")
        self.assertEqual(self.runs(), ["rtti", "lift", "levels"])          # nothing reran
        self.write(self.inputs, "USRDIR/levels/b.lvl", "level b")           # only levels uses the folder
        rc, text = self.do("plan")
        self.assertEqual(self.states(text), {"rtti": "ok", "lift": "ok", "levels": "run"})
        self.assertIn("input levels changed", text)
        self.do("run")
        self.assertEqual(self.runs()[3:], ["levels"])
        self.write(self.repo, "tools/conv.py", TOOL + "\n# changed\n")      # rtti lists the tool file
        rc, text = self.do("plan")
        self.assertEqual(self.states(text), {"rtti": "run", "lift": "ok", "levels": "run"})
        self.steps["steps"][1]["version"] = "2"                              # lift's version
        self.save()
        rc, text = self.do("run")
        self.assertEqual(self.runs()[4:], ["rtti", "lift", "levels"])
        self.write(self.inputs, "USRDIR/EBOOT.ELF", "a new eboot")
        self.assertEqual(self.states(self.do("plan")[1]), {"rtti": "run", "lift": "run", "levels": "run"})

    def test_edited_output_is_rebuilt(self):
        self.do("run")
        self.write(self.work, "rtti/rtti.json", "tampered")
        self.assertIn("outputs changed", self.do("plan")[1])

    def test_failure_keeps_nothing_and_stops(self):
        os.environ["FAIL_STEP"] = "lift"
        try:
            rc, text = self.do("run")
        finally:
            del os.environ["FAIL_STEP"]
        self.assertEqual(rc, 2)
        self.assertIn("step lift failed", text)
        self.assertFalse(os.path.exists(os.path.join(self.work, "lift")))
        self.assertEqual([n for n in os.listdir(self.work) if n.startswith(".lift.")], [])   # no staging left
        self.assertNotIn("levels", self.runs())
        self.assertEqual(self.states(self.do("plan")[1])["rtti"], "ok")

    def test_missing_output_fails(self):
        self.steps["steps"][0]["outputs"] = ["rtti.json", "types.json"]
        self.save()
        rc, text = self.do("run")
        self.assertEqual(rc, 2)
        self.assertIn("left no types.json", text)
        self.assertFalse(os.path.exists(os.path.join(self.work, "rtti")))

    def test_missing_input_blocks_everything(self):
        os.remove(os.path.join(self.inputs, "USRDIR", "EBOOT.ELF"))
        rc, text = self.do("run")
        self.assertEqual(rc, 2)
        self.assertIn("missing input eboot", text)
        self.assertEqual(self.runs(), [])

    def test_only_selects_a_step_and_what_it_needs(self):
        rc, text = self.do("run", "--only", "levels")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.runs(), ["rtti", "levels"])

    def test_bad_declarations_are_refused(self):
        cases = [
            ({"inputs": {"x": "step:levels/a"}}, "names no earlier step"),
            ({"inputs": {"x": "input:../secret"}}, ".. part"),
            ({"inputs": {"x": "input:/etc/passwd"}}, "relative path"),
            ({"inputs": {"x": "http://example.invalid"}}, "expected input:PATH"),
            ({"cmd": "python3 tools/conv.py"}, "argv"),
            ({"cmd": ["sh", "-c", "{in:missing}"]}, "names no input"),
            ({"cmd": ["echo", "{shell}"]}, "unknown placeholder"),
            ({"outputs": ["../escape"]}, ".. part"),
            ({"outputs": []}, "at least one output"),
            ({"id": "Bad Id"}, "lowercase id"),
            ({"shell": True}, "unknown keys"),
            ({"cmd": ["{tool:blender}"]}, "names no tool"),
            ({"tools": "blender"}, "distinct tool names"),
            ({"tools": ["a", "a"]}, "distinct tool names"),
        ]
        for change, message in cases:
            step = dict(self.steps["steps"][0], **change)
            self.write(self.repo, "steps.json", json.dumps({"schema": "port-derive/1", "steps": [step]}))
            rc, text = self.do("plan")
            self.assertEqual(rc, 2, change)
            self.assertIn(message, text, change)

    def test_adopt_takes_existing_outputs_without_running(self):
        made = os.path.join(self.tmp, "earlier-lift")
        self.write(made, "lift/ppu.cpp", "EBOOT BYTES")
        rc, text = self.do("adopt", "--step", "lift", "--from", made)
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.runs(), [])
        self.assertTrue(os.path.isfile(os.path.join(made, "lift", "ppu.cpp")))        # copied, not moved
        with open(os.path.join(self.work, "lift", derive.RECORD)) as stream:
            self.assertEqual(json.load(stream)["adopted"]["from"], made)
        self.assertEqual(self.states(self.do("plan")[1])["lift"], "ok")
        self.do("run")
        self.assertNotIn("lift", self.runs())
        self.write(self.inputs, "USRDIR/EBOOT.ELF", "a new eboot")                     # then it reruns as usual
        self.assertEqual(self.states(self.do("plan")[1])["lift"], "run")
        rc, text = self.do("adopt", "--step", "lift", "--from", os.path.join(self.tmp, "nowhere"))
        self.assertEqual(rc, 2)
        os.makedirs(os.path.join(self.tmp, "empty"))
        rc, text = self.do("adopt", "--step", "lift", "--from", os.path.join(self.tmp, "empty"))
        self.assertIn("lacks lift", text)
        rc, text = self.do("adopt", "--step", "nope", "--from", made)
        self.assertIn("no step", text)

    def test_unmarked_destination_survives_run_and_adopt(self):
        # An engineering review's case: WORK/lift held someone's notes, and a run that "never ran" lift deleted them.
        notes = os.path.join(self.work, "lift", "notes.txt")
        self.write(self.work, "lift/notes.txt", "keep")
        made = os.path.join(self.tmp, "earlier-lift")
        self.write(made, "lift/ppu.cpp", "EBOOT BYTES")
        for planted in (None, (derive.MARK, "x"), (derive.RECORD, '{"step": "rtti"}'), (derive.RECORD, "not json")):
            if planted:                                      # a marker alone, another step's record, a broken record
                for name in (derive.MARK, derive.RECORD):
                    if os.path.exists(os.path.join(self.work, "lift", name)):
                        os.remove(os.path.join(self.work, "lift", name))
                self.write(self.work, "lift/" + planted[0], planted[1])
            rc, text = self.do("run")
            self.assertEqual(rc, 2, (planted, text))
            self.assertIn("not a folder this runner wrote", text)
            self.assertEqual(self.runs(), [], planted)       # refused before any converter ran
            rc, text = self.do("adopt", "--step", "lift", "--from", made)
            self.assertEqual(rc, 2, (planted, text))
            self.assertIn("not a folder this runner wrote", text)
            rc, text = self.do("adopt", "--step", "lift", "--from", made, "--move")
            self.assertEqual(rc, 2, (planted, text))
            with open(notes) as stream:
                self.assertEqual(stream.read(), "keep", planted)
            self.assertTrue(os.path.isfile(os.path.join(made, "lift", "ppu.cpp")))
        with open(os.path.join(self.work, "lift", derive.MARK), "w") as stream:   # a whole, matching record is Loom's
            stream.write("x")
        with open(os.path.join(self.work, "lift", derive.RECORD), "w") as stream:
            json.dump({"step": "lift"}, stream)
        rc, text = self.do("run")
        self.assertEqual(rc, 0, text)
        self.assertFalse(os.path.exists(notes))
        shutil.rmtree(os.path.join(self.work, "rtti"))
        self.write(self.work, "rtti", "a file where a step folder goes")
        rc, text = self.do("run")
        self.assertEqual(rc, 2, text)
        self.assertTrue(os.path.isfile(os.path.join(self.work, "rtti")))

    def test_staging_folders_are_never_reused(self):
        # The old runner cleared WORK/.ID.running and WORK/.ID.adopting without asking whose they were.
        for name in (".lift.running", ".lift.adopting", ".lift.previous.x"):
            self.write(self.work, name + "/keep.txt", "keep")
        rc, text = self.do("run")
        self.assertEqual(rc, 0, text)
        made = os.path.join(self.tmp, "earlier-lift")
        self.write(made, "lift/ppu.cpp", "EBOOT BYTES")
        rc, text = self.do("adopt", "--step", "lift", "--from", made)
        self.assertEqual(rc, 0, text)
        os.environ["FAIL_STEP"] = "lift"
        try:
            rc, text = self.do("run", "--force")
        finally:
            del os.environ["FAIL_STEP"]
        self.assertEqual(rc, 2, text)
        for name in (".lift.running", ".lift.adopting", ".lift.previous.x"):
            with open(os.path.join(self.work, name, "keep.txt")) as stream:
                self.assertEqual(stream.read(), "keep", name)
        left = sorted(n for n in os.listdir(self.work) if n.startswith(".lift."))
        self.assertEqual(left, [".lift.adopting", ".lift.previous.x", ".lift.running"])

    def test_work_overlapping_sources_is_refused(self):
        self.do("run")
        cases = [("--inputs", self.inputs, "--work", os.path.join(self.inputs, "derived")),     # work in the inputs
                 ("--inputs", os.path.join(self.work, "rtti"), "--work", self.work),            # inputs in the work
                 ("--input", f"USRDIR={os.path.join(self.work, 'lift')}", "--work", self.work),  # a role in it
                 ("--inputs", self.inputs, "--work", self.work, "--repo", os.path.join(self.work, "lift"))]
        for args in cases:
            for action in ("run", "adopt"):
                extra = ("--step", "lift", "--from", os.path.join(self.tmp, "nowhere")) if action == "adopt" else ()
                rc, text = self.cli(action, "--steps", os.path.join(self.repo, "steps.json"), *args, *extra)
                self.assertEqual(rc, 2, (action, args, text))
                self.assertIn("overlaps", text, args)
        self.assertEqual(self.runs(), ["rtti", "lift", "levels"])
        self.assertTrue(os.path.isfile(os.path.join(self.work, "lift", "lift", "ppu.cpp")))
        for source in (os.path.join(self.work, "lift"), self.work, os.path.join(self.work, "lift", "lift")):
            for move in ((), ("--move",)):
                rc, text = self.do("adopt", "--step", "lift", "--from", source, *move)
                self.assertEqual(rc, 2, (source, move, text))
                self.assertIn("overlaps", text)
                self.assertTrue(os.path.isfile(os.path.join(self.work, "lift", "lift", "ppu.cpp")), (source, move))

    def faults(self, nth, after, crash):
        """os.rename fails at its nth call, before or after doing its work. A crash also stops every later rename and
        removal, as if the process had died there; otherwise only that one call fails."""
        real_rename, real_rmtree, real_remove = os.rename, shutil.rmtree, os.remove
        state = {"calls": 0, "dead": False}

        def rename(src, dst):
            if state["dead"]:
                raise OSError("crashed")
            state["calls"] += 1
            if state["calls"] == nth:
                if after:
                    real_rename(src, dst)
                state["dead"] = crash
                raise OSError(f"injected at rename {nth}")
            return real_rename(src, dst)

        def gone(real):
            def call(*args, **kwargs):
                if state["dead"]:
                    raise OSError("crashed")
                return real(*args, **kwargs)
            return call
        return mock.patch.multiple(os, rename=rename, remove=gone(real_remove)), \
            mock.patch.object(shutil, "rmtree", gone(real_rmtree)), state

    def read(self, *parts):
        with open(os.path.join(*parts)) as stream:
            return stream.read()

    def test_failed_publish_keeps_the_last_good_result(self):
        # An engineering review's case: an OSError at the final rename lost WORK/ID and kept only the staged copy.
        self.do("run", "--only", "rtti")
        rtti = os.path.join(self.work, "rtti", "rtti.json")
        version = 0
        for nth in (1, 2):                     # 1: WORK/ID aside; 2: the staged folder into WORK/ID
            for after in (False, True):
                for crash in (False, True):
                    case = (nth, after, crash)
                    version += 1
                    old, new = self.read(rtti), f"EBOOT {version}"
                    self.write(self.inputs, "USRDIR/EBOOT.ELF", new.lower())
                    patch_os, patch_rmtree, state = self.faults(nth, after, crash)
                    with patch_os, patch_rmtree:
                        rc, text = self.do("run", "--only", "rtti")
                    self.assertEqual(state["calls"] >= nth, True, case)
                    self.assertEqual(rc, 2, (case, text))
                    backup = os.path.join(self.work, ".rtti.previous", "rtti.json")
                    kept = [self.read(p) for p in (rtti, backup) if os.path.isfile(p)]
                    self.assertTrue(set(kept) & {old, new}, (case, kept))     # never neither
                    if not crash:                                             # a plain failure puts it back at once
                        self.assertIn(self.read(rtti) if os.path.isfile(rtti) else None, (old, new), case)
                    rc, text = self.do("plan", "--only", "rtti")                 # a restart recovers first
                    self.assertEqual(rc, 0, (case, text))
                    self.assertFalse(os.path.exists(os.path.join(self.work, ".rtti.previous")), case)
                    self.assertIn(self.read(rtti), (old, new), case)
                    self.assertEqual(self.states(text)["rtti"], "ok" if self.read(rtti) == new else "run",
                                     (case, text))
                    self.assertNotIn("outputs changed", text, case)
                    rc, text = self.do("run", "--only", "rtti")
                    self.assertEqual(rc, 0, (case, text))
                    self.assertEqual(self.read(rtti), new, case)
                    self.assertEqual(self.states(self.do("plan", "--only", "rtti")[1])["rtti"], "ok", case)

    def test_recovery_refuses_a_backup_it_did_not_write(self):
        self.do("run", "--only", "rtti")
        self.write(self.work, ".rtti.previous/notes.txt", "keep")
        rc, text = self.do("run", "--only", "rtti", "--force")
        self.assertEqual(rc, 2, text)
        self.assertIn("not a folder this runner wrote", text)
        self.assertEqual(self.read(self.work, ".rtti.previous", "notes.txt"), "keep")

    def test_adopt_move_keeps_the_original_until_published(self):
        made = os.path.join(self.tmp, "earlier-lift")
        lift = os.path.join(self.work, "lift", "lift", "ppu.cpp")
        for existing in (False, True):                        # with no earlier result, then over one
            for nth in ((1,) if not existing else (1, 2)):
                for after in (False, True):
                    for crash in (False, True):
                        case = (existing, nth, after, crash)
                        if existing:
                            self.assertEqual(self.do("run", "--only", "lift")[0], 0, case)
                        before = self.read(lift) if os.path.isfile(lift) else None
                        self.write(made, "lift/ppu.cpp", "ADOPTED")
                        patch_os, patch_rmtree, state = self.faults(nth, after, crash)
                        with patch_os, patch_rmtree:
                            rc, text = self.do("adopt", "--step", "lift", "--from", made, "--move")
                        published = os.path.isfile(lift) and self.read(lift) == "ADOPTED"
                        if rc != 0 and not published:                  # not published: the original is intact
                            self.assertEqual(self.read(made, "lift", "ppu.cpp"), "ADOPTED", (case, text))
                        self.do("plan")                                  # a restart recovers
                        self.assertFalse(os.path.exists(os.path.join(self.work, ".lift.previous")), case)
                        now = self.read(lift) if os.path.isfile(lift) else None
                        self.assertIn(now, (before, "ADOPTED"), case)
                        if now != "ADOPTED":
                            self.assertEqual(self.read(made, "lift", "ppu.cpp"), "ADOPTED", case)
                        if os.path.isdir(os.path.join(made, "lift")):
                            rc, text = self.do("adopt", "--step", "lift", "--from", made, "--move")
                            self.assertEqual(rc, 0, (case, text))
                        self.assertEqual(self.read(lift), "ADOPTED", case)
                        self.assertFalse(os.path.exists(os.path.join(made, "lift")), case)   # moved once published
                        shutil.rmtree(os.path.join(self.work, "lift"))

    WRITER = "from pathlib import Path; import sys; p = Path(sys.argv[1]); p.parent.mkdir(parents=True, " \
             "exist_ok=True); p.write_text('ok')"

    def pair(self, compile_inputs, **compile_extra):
        """An engineering review's fixture: lift writes lift.c; compile writes lib and ignores its other inputs."""
        def step(sid, output, inputs, **extra):
            return dict(id=sid, version="1", inputs=inputs, outputs=[output],
                        cmd=[sys.executable, "-c", self.WRITER, "{out}/" + output] + extra.pop("args", []), **extra)
        self.steps["steps"] = [step("lift", "lift.c", {}), step("compile", "lib", compile_inputs, **compile_extra)]
        self.save()

    def built(self):
        return sorted(n for n in ("lift", "compile") if os.path.exists(os.path.join(self.work, n)))

    def test_missing_input_stops_cold_and_warm_builds(self):
        self.pair({"up": "step:lift/lift.c", "other": "input:missing.bin"})
        for attempt in ("cold", "warm"):
            rc, text = self.do("run")
            self.assertEqual(rc, 2, (attempt, text))
            self.assertIn("missing input other", text, attempt)
            self.assertEqual(self.built(), [], attempt)                  # nothing ran, nothing recorded
        self.do("run", "--only", "lift")                                 # warm: lift is up to date
        rc, text = self.do("run")
        self.assertEqual(rc, 2, text)
        self.assertIn("missing input other", text)
        self.assertEqual(self.built(), ["lift"])

    def test_missing_tool_file_or_tool_stops_before_the_producer(self):
        cases = [({"tool_files": ["tools/absent.py"]}, "missing tool file tools/absent.py"),
                 ({"tools": ["kit"], "args": ["{tool:kit}"]}, "missing tool kit (give --tool kit=PATH)")]
        for extra, message in cases:
            self.pair({"up": "step:lift/lift.c"}, **extra)
            rc, text = self.do("run")                                    # no KeyError, no first-run pass
            self.assertEqual(rc, 2, (extra, text))
            self.assertIn(message, text, extra)
            self.assertEqual(self.built(), [], extra)

    def test_upstream_name_typo_is_refused(self):
        self.pair({"up": "step:lift/lfit.c"})                            # a name lift never declares
        rc, text = self.do("run")
        self.assertEqual(rc, 2, text)
        self.assertIn("names no output of lift", text)
        self.assertEqual(self.built(), [])
        folder = "from pathlib import Path; import sys; p = Path(sys.argv[1]); p.mkdir(parents=True); " \
                 "(p / 'a.c').write_text('ok')"
        self.steps["steps"][0].update(outputs=["src"], cmd=[sys.executable, "-c", folder, "{out}/src"])
        self.steps["steps"][1]["inputs"] = {"up": "step:lift/src/b.c"}  # inside a declared folder, never written
        self.save()
        rc, text = self.do("run")
        self.assertEqual(rc, 2, text)
        self.assertIn("compile not run: missing input up (step:lift/src/b.c)", text)
        self.assertEqual(self.built(), ["lift"])                         # rechecked after lift, before compile
        rc, text = self.do("run")                                        # warm: blocked at the plan
        self.assertEqual(rc, 2, text)
        self.assertIn("missing input up", text)
        self.assertEqual(self.built(), ["lift"])

    def named_scene(self):
        """A converter that, like a level reader, names its scene after the file it is given."""
        namer = ("import os, sys, pathlib; "
                 "pathlib.Path(sys.argv[2]).write_text(os.path.basename(sys.argv[1]).split('.')[0])")
        self.write(self.inputs, "USRDIR/level.core", "same bytes")
        self.write(self.inputs, "USRDIR/other.core", "same bytes")              # a copy under a new stem
        self.steps["steps"] = [{"id": "scene", "version": "1", "cmd": [sys.executable, "-c", namer, "{in:core}",
                                                                       "{out}/scene.txt"],
                                "inputs": {"core": "input:USRDIR/level.core"}, "outputs": ["scene.txt"]}]
        self.save()

    def scene(self, work=None):
        with open(os.path.join(work or self.work, "scene", "scene.txt")) as stream:
            return stream.read()

    def test_renamed_input_reruns_the_step(self):
        self.named_scene()
        self.assertEqual(self.do("run")[0], 0)
        self.assertEqual(self.scene(), "level")
        self.steps["steps"][0]["inputs"] = {"core": "input:USRDIR/other.core"}    # same hash, new name
        self.save()
        rc, text = self.do("plan", "--rehash")
        self.assertEqual(self.states(text), {"scene": "run"}, text)
        self.assertIn("input name core changed", text)
        self.assertEqual(self.do("run", "--rehash")[0], 0)
        self.assertEqual(self.scene(), "other")
        clean = os.path.join(self.tmp, "clean", "derived")                       # what a fresh conversion makes
        self.assertEqual(self.cli("run", "--steps", os.path.join(self.repo, "steps.json"), "--inputs",
                                  self.inputs, "--work", clean)[0], 0)
        self.assertEqual(self.scene(clean), self.scene())
        self.assertEqual(self.states(self.do("plan")[1]), {"scene": "ok"})

    def test_role_pointing_at_a_renamed_file_reruns_the_step(self):
        self.named_scene()
        self.steps["steps"][0]["inputs"] = {"core": "input:core"}                # the reference itself stays
        self.save()
        args = ("--steps", os.path.join(self.repo, "steps.json"), "--work", self.work)
        level, other = (os.path.join(self.inputs, "USRDIR", n) for n in ("level.core", "other.core"))
        self.assertEqual(self.cli("run", *args, "--input", f"core={level}")[0], 0)
        rc, text = self.cli("plan", *args, "--input", f"core={other}")
        self.assertEqual(self.states(text), {"scene": "run"}, text)
        self.assertIn("input name core changed", text)
        self.assertEqual(self.cli("run", *args, "--input", f"core={other}")[0], 0)
        self.assertEqual(self.scene(), "other")
        moved = os.path.join(self.tmp, "moved")                                  # the same name elsewhere: no rerun
        os.makedirs(moved)
        shutil.copy2(other, os.path.join(moved, "other.core"))
        rc, text = self.cli("plan", *args, "--input", f"core={os.path.join(moved, 'other.core')}")
        self.assertEqual(self.states(text), {"scene": "ok"}, text)

    def test_record_without_input_names_reruns_once(self):
        self.named_scene()
        self.do("run")
        path = os.path.join(self.work, "scene", derive.RECORD)
        with open(path) as stream:
            record = json.load(stream)
        self.assertEqual(record.get("input_names"), {"core": {"ref": "input:USRDIR/level.core",
                                                              "file": "level.core"}})
        del record["input_names"]                                                # as an older derive wrote it
        with open(path, "w") as stream:
            json.dump(record, stream)
        rc, text = self.do("plan")
        self.assertEqual(self.states(text), {"scene": "run"}, text)
        self.assertIn("input name core changed", text)
        self.assertEqual(self.do("run")[0], 0)
        self.assertEqual(self.states(self.do("plan")[1]), {"scene": "ok"})       # once

    def test_adopted_record_without_input_names_keeps_its_output(self):
        self.named_scene()
        made = os.path.join(self.tmp, "earlier-scene")
        self.write(made, "scene.txt", "made earlier")                            # the step would write "level"
        self.assertEqual(self.do("adopt", "--step", "scene", "--from", made)[0], 0)
        path = os.path.join(self.work, "scene", derive.RECORD)
        with open(path) as stream:
            record = json.load(stream)
        names = record.pop("input_names", None)
        self.assertEqual(names, {"core": {"ref": "input:USRDIR/level.core", "file": "level.core"}})
        with open(path, "w") as stream:                                          # as an older derive adopted it
            json.dump(record, stream)
        rc, text = self.do("plan")
        self.assertEqual(self.states(text), {"scene": "ok"}, text)
        self.assertIn("adopted before input names were recorded", text)
        with open(path) as stream:
            self.assertNotIn("input_names", json.load(stream))                   # plan writes nothing
        rc, text = self.do("run")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.scene(), "made earlier")                           # kept, not rerun
        self.assertIn("named    scene            input names recorded for the adopted step; not rerun", text)
        with open(path) as stream:
            record = json.load(stream)
        self.assertEqual((record.get("input_names"), record["adopted"]["from"]), (names, made))
        rc, text = self.do("plan")
        self.assertEqual(self.states(text), {"scene": "ok"}, text)
        self.assertIn("up to date", text)
        self.assertNotIn("adopted before", text)
        self.assertFalse(os.path.exists(os.path.join(self.work, ".derive-names.tmp")))
        self.write(self.inputs, "USRDIR/level.core", "new bytes")                # then it reruns as usual
        self.assertEqual(self.do("run")[0], 0)
        self.assertEqual(self.scene(), "level")

    def test_hash_cache_skips_unchanged_files(self):
        derive.RACY_NS = 0
        try:
            self.do("run")
            reads = []
            real_open = open

            def counting(path, mode="r", *args, **kwargs):
                if "b" in mode:
                    reads.append(os.path.basename(path))
                return real_open(path, mode, *args, **kwargs)
            with mock.patch.object(derive, "open", counting, create=True):
                rc, text = self.do("plan")
                self.assertEqual(self.states(text), {"rtti": "ok", "lift": "ok", "levels": "ok"})
                self.assertEqual(reads, [])                                   # nothing read again
                with open(os.path.join(self.inputs, "USRDIR", "EBOOT.ELF"), "a") as stream:
                    stream.write("!")
                rc, text = self.do("plan")
                self.assertEqual(reads, ["EBOOT.ELF"])                        # only the changed file
                self.assertEqual(self.states(text)["rtti"], "run")
                reads.clear()
                self.do("plan", "--rehash")
                self.assertIn("conv.py", reads)                                # everything again
                self.assertIn("a.lvl", reads)
        finally:
            derive.RACY_NS = 2_000_000_000

    def test_input_roles_replace_the_inputs_folder(self):
        disc = os.path.join(self.tmp, "elsewhere", "disc")
        os.makedirs(disc)
        self.write(disc, "levels/a.lvl", "level a")
        link = os.path.join(self.tmp, "disc-link")
        os.symlink(disc, link)                                                 # a role may be a link
        game = os.path.join(self.tmp, "game")
        os.makedirs(game)
        self.write(game, "USRDIR/EBOOT.ELF", "eboot bytes")
        self.steps["steps"][0]["inputs"] = {"eboot": "input:game/USRDIR/EBOOT.ELF"}
        self.steps["steps"][1]["inputs"] = {"eboot": "input:game/USRDIR/EBOOT.ELF"}
        self.steps["steps"][2]["inputs"] = {"rtti": "step:rtti/rtti.json", "levels": "input:disc"}
        self.save()
        args = ("--steps", os.path.join(self.repo, "steps.json"), "--work", self.work)
        rc, text = self.cli("run", *args, "--input", f"disc={link}", "--input", f"game={game}")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.runs(), ["rtti", "lift", "levels"])
        rolemap = os.path.join(self.tmp, "roles.json")
        with open(rolemap, "w") as stream:
            json.dump({"disc": disc, "game": game}, stream)
        rc, text = self.cli("plan", *args, "--input-map", rolemap)
        self.assertEqual(self.states(text), {"rtti": "ok", "lift": "ok", "levels": "ok"}, text)
        rc, text = self.cli("plan", *args, "--input", f"game={game}")
        self.assertEqual(self.states(text)["levels"], "blocked")
        self.assertIn("missing input levels", text)
        rc, text = self.cli("plan", *args)
        self.assertEqual(rc, 2)
        self.assertIn("give --inputs", text)
        for bad in ("=x", "disc", "a/b=x"):
            rc, text = self.cli("plan", *args, "--input", bad)
            self.assertEqual(rc, 2, bad)
        rc, text = self.cli("plan", *args, "--input", f"game={game}", "--input", f"game={disc}")
        self.assertIn("given twice", text)

    def linked(self, kind):
        """levels/textures inside the levels input folder: a link to a file or a folder outside it."""
        target = os.path.join(self.tmp, "elsewhere", "textures")
        if kind == "folder":
            self.write(target, "colour.txt", "red")
        else:
            self.write(os.path.dirname(target), "textures", "red")
        os.symlink(target, os.path.join(self.inputs, "USRDIR", "levels", "textures"))
        return target

    def test_linked_subfolder_in_an_input_folder_is_refused(self):
        self.assertEqual(self.do("run")[0], 0)
        self.linked("folder")
        for action in ("plan", "run"):                                        # never "up to date" through it
            rc, text = self.do(action, "--rehash")
            self.assertEqual(rc, 2, (action, text))
            self.assertIn("textures is a linked folder inside an input folder; derive never follows it: link the "
                          "folder itself as a top-level input instead", text, action)
            self.assertNotIn("up to date", text, action)
        self.assertEqual(self.runs(), ["rtti", "lift", "levels"])            # nothing reran on a partial view

    def test_linked_file_in_an_input_folder_is_refused(self):
        self.linked("file")
        rc, text = self.do("plan")
        self.assertEqual(rc, 2, text)
        self.assertIn("textures is a link", text)

    def test_linked_subfolder_in_a_tool_is_refused(self):
        kit = os.path.join(self.tmp, "kit")
        self.write(kit, "bin/conv.py", TOOL)
        self.write(self.tmp, "elsewhere/lib/helper.py", "x = 1")
        os.symlink(os.path.join(self.tmp, "elsewhere", "lib"), os.path.join(kit, "lib"))
        self.steps["steps"] = [{"id": "rtti", "version": "1", "tools": ["kit"],
                                "cmd": ["python3", "{tool:kit}/bin/conv.py", "{in:eboot}", "{out}/rtti.json"],
                                "inputs": {"eboot": "input:USRDIR/EBOOT.ELF"}, "outputs": ["rtti.json"]}]
        self.save()
        rc, text = self.do("plan", "--tool", f"kit={kit}")
        self.assertEqual(rc, 2, text)
        self.assertIn("lib is a linked folder inside a tool folder; derive never follows it: copy its files into the "
                      "tool folder, or declare it as an input of the step instead", text)
        self.assertNotIn("top-level input", text)

    def test_linked_folder_in_an_output_needs_force(self):
        # An earlier derive skipped linked folders, so a step folder may hold one: plan and run say what to do, and
        # run --force replaces the step's outputs, removing the link itself and never what it points to.
        self.steps["steps"].append({"id": "pack", "version": "1", "inputs": {"lift": "step:lift/lift"},
                                    "cmd": ["python3", "tools/conv.py", "{in:lift}", "{out}/pack.txt"],
                                    "outputs": ["pack.txt"]})
        self.save()
        self.assertEqual(self.do("run")[0], 0)
        sentinel = os.path.join(self.tmp, "elsewhere", "kept")
        self.write(sentinel, "keep.txt", "keep")
        link = os.path.join(self.work, "lift", "lift", "extra")
        os.symlink(sentinel, link)
        advice = (f"{link} is a linked folder in step lift's outputs; derive never follows it: run --force to rerun "
                  f"the step (the link itself is removed, never what it points to)")
        rc, text = self.do("plan")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.states(text), {"rtti": "ok", "lift": "blocked", "levels": "ok", "pack": "blocked"}, text)
        self.assertIn(advice, text)
        self.assertIn("missing input lift (step lift's outputs hold a link)", text)
        self.assertNotIn("top-level input", text)
        rc, text = self.do("run")
        self.assertEqual(rc, 2, text)
        self.assertIn(advice, text)
        self.assertEqual(self.runs(), ["rtti", "lift", "levels", "pack"])          # nothing reran
        rc, text = self.do("run", "--force")
        self.assertEqual(rc, 0, text)
        self.assertIn(f"forced; {link} is removed as a link, never followed", text)
        self.assertEqual(self.runs()[4:], ["rtti", "lift", "levels", "pack"])
        self.assertTrue(os.path.isfile(os.path.join(sentinel, "keep.txt")))       # what it pointed to survives
        self.assertFalse(os.path.lexists(link))
        self.assertEqual(set(self.states(self.do("plan")[1]).values()), {"ok"})

    def test_link_a_step_writes_keeps_nothing(self):
        sentinel = os.path.join(self.tmp, "elsewhere", "kept")
        self.write(sentinel, "keep.txt", "keep")
        self.write(self.repo, "tools/linker.py", "import os, sys; os.makedirs(sys.argv[2]); "
                   "os.symlink(sys.argv[1], os.path.join(sys.argv[2], 'extra'))")
        self.steps["steps"] = [{"id": "lift", "version": "1", "outputs": ["lift"],
                                "cmd": ["python3", "tools/linker.py", sentinel, "{out}/lift"]}]
        self.save()
        rc, text = self.do("run")
        self.assertEqual(rc, 2, text)
        self.assertIn("extra is a linked folder among the files for step lift; nothing kept", text)
        self.assertEqual([n for n in os.listdir(self.work) if n.startswith(".lift.")], [])   # staging removed
        self.assertTrue(os.path.isfile(os.path.join(sentinel, "keep.txt")))

    def test_input_that_is_itself_a_link_is_followed(self):
        real = os.path.join(self.tmp, "elsewhere", "levels")
        self.write(real, "a.lvl", "level a")
        shutil.rmtree(os.path.join(self.inputs, "USRDIR", "levels"))
        os.symlink(real, os.path.join(self.inputs, "USRDIR", "levels"))     # the player's choice: allowed
        rc, text = self.do("run")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.states(self.do("plan")[1])["levels"], "ok")
        self.write(real, "sub/b.lvl", "level b")                              # a change behind the link
        rc, text = self.do("plan", "--rehash")
        self.assertEqual(self.states(text)["levels"], "run", text)
        self.assertIn("input levels changed", text)

    def test_named_tools_are_passed_and_recorded(self):
        kit = os.path.join(self.tmp, "kit")
        self.write(kit, "bin/conv.py", TOOL)
        self.write(kit, ".git/HEAD", "ref")
        self.steps["steps"] = [{"id": "rtti", "version": "1", "tools": ["kit"],
                                "cmd": ["python3", "{tool:kit}/bin/conv.py", "{in:eboot}", "{out}/rtti.json"],
                                "inputs": {"eboot": "input:USRDIR/EBOOT.ELF"}, "outputs": ["rtti.json"]}]
        self.save()
        rc, text = self.do("plan")
        self.assertEqual(self.states(text)["rtti"], "blocked")
        self.assertIn("--tool kit=PATH", text)
        rc, text = self.do("run", "--tool", f"kit={kit}")
        self.assertEqual(rc, 0, text)
        with open(os.path.join(self.work, "rtti", derive.RECORD)) as stream:
            record = json.load(stream)
        self.assertTrue(record["tools"]["kit"].startswith("dir:"))
        self.assertEqual(record["tool_paths"]["kit"], os.path.realpath(kit))
        self.write(kit, ".git/HEAD", "other")                                  # .git is not the tool
        self.assertEqual(self.states(self.do("plan", "--tool", f"kit={kit}")[1])["rtti"], "ok")
        toolmap = os.path.join(self.tmp, "tools.json")
        with open(toolmap, "w") as stream:
            json.dump({"kit": kit}, stream)
        self.assertEqual(self.states(self.do("plan", "--tool-map", toolmap)[1])["rtti"], "ok")
        self.write(kit, "bin/conv.py", TOOL + "\n# a new pin\n")
        rc, text = self.do("plan", "--tool", f"kit={kit}")
        self.assertIn("tool kit changed", text)
        env_tool = TOOL + "\nwrite(os.path.join(os.environ['PORT_DERIVE_OUT'], 'kit.txt'), os.environ['PORT_TOOL_KIT'])\n"
        self.write(kit, "bin/conv.py", env_tool)
        self.steps["steps"][0]["outputs"] = ["rtti.json", "kit.txt"]
        self.save()
        rc, text = self.do("run", "--tool", f"kit={kit}")
        self.assertEqual(rc, 0, text)
        with open(os.path.join(self.work, "rtti", "kit.txt")) as stream:
            self.assertEqual(stream.read(), os.path.realpath(kit))

    def test_unchanged_outputs_keep_their_times(self):
        chunker = "import os, sys\nout = sys.argv[2]\nos.makedirs(out)\n" \
                  "for name, text in (('c0.cpp', 'zero'), ('c1.cpp', open(sys.argv[1]).read()), ('c2.cpp', 'two')):\n" \
                  "    open(os.path.join(out, name), 'w').write(text)\n"
        self.write(self.repo, "tools/chunk.py", chunker)
        self.steps["steps"].append({"id": "chunks", "version": "1", "cmd": ["python3", "tools/chunk.py", "{in:eboot}",
                                    "{out}/lift"], "inputs": {"eboot": "input:USRDIR/EBOOT.ELF"}, "outputs": ["lift"]})
        self.save()
        rc, text = self.do("run", "--only", "chunks")
        self.assertEqual(rc, 0, text)
        self.assertIn("3 files (0 unchanged)", text)
        lift = os.path.join(self.work, "chunks", "lift")
        old = 1_000_000_000 * 10**9                         # as if built long ago, so a kept time is unmistakable
        for name in ("c0.cpp", "c1.cpp", "c2.cpp"):
            os.utime(os.path.join(lift, name), ns=(old, old))
        self.write(self.inputs, "USRDIR/EBOOT.ELF", "a changed eboot")     # changes c1 only
        rc, text = self.do("run", "--only", "chunks")
        self.assertEqual(rc, 0, text)
        self.assertIn("3 files (2 unchanged)", text)
        times = {n: os.stat(os.path.join(lift, n)).st_mtime_ns for n in ("c0.cpp", "c1.cpp", "c2.cpp")}
        self.assertEqual((times["c0.cpp"], times["c2.cpp"]), (old, old))
        self.assertGreater(times["c1.cpp"], old)
        with open(os.path.join(lift, "c1.cpp")) as stream:
            self.assertEqual(stream.read(), "a changed eboot")
        with open(os.path.join(lift, "c2.cpp"), "w") as stream:         # planted: a hand edit to an old output
            stream.write("edited")
        os.utime(os.path.join(lift, "c2.cpp"), ns=(old, old))
        rc, text = self.do("run", "--only", "chunks")
        self.assertEqual(rc, 0, text)
        self.assertIn("3 files (2 unchanged)", text)                    # c0 and c1; the edited c2 keeps nothing
        self.assertGreater(os.stat(os.path.join(lift, "c2.cpp")).st_mtime_ns, old)
        with open(os.path.join(self.work, "chunks", derive.RECORD)) as stream:
            self.assertEqual(json.load(stream)["unchanged"], 2)

    def test_guard_finds_derived_files(self):
        self.do("run")
        bundle = os.path.join(self.tmp, "bundle")
        os.makedirs(os.path.join(bundle, "data"))
        self.write(bundle, "README.txt", "fine")
        rc, text = self.cli("guard", "--work", self.work, bundle)
        self.assertEqual(rc, 0, text)
        shutil.copyfile(os.path.join(self.work, "rtti", "rtti.json"), os.path.join(bundle, "data", "renamed.bin"))
        rc, text = self.cli("guard", "--work", self.work, bundle)
        self.assertEqual(rc, 1)
        self.assertIn("identical to a derived output", text)
        os.remove(os.path.join(bundle, "data", "renamed.bin"))
        shutil.copytree(os.path.join(self.work, "lift"), os.path.join(bundle, "lift"))
        rc, text = self.cli("guard", "--work", self.work, bundle)
        self.assertEqual(rc, 1)
        self.assertIn(derive.MARK, text)

    def test_leaks_finds_private_paths(self):
        project = os.path.join(self.tmp, "project")
        game = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(project, "bin"))
        os.makedirs(game)
        os.makedirs(self.work)                                          # leaks refuses a --work that does not exist
        self.write(project, "project.godot", "config/name=\"x\"\n")
        self.write(project, ".derive.json", self.work)                 # derive's own record names it on purpose
        rc, text = self.cli("leaks", "--work", self.work, "--path", game, project)
        self.assertEqual(rc, 0, text)
        self.assertIn("derive leaks: PASS (0 of 1 files", text)    # the record is skipped
        lib = os.path.join(project, "bin", "libport.so")
        planted = [(b"\x7fELF" + os.path.join(self.work, "lift", "a.cpp").encode(), "the work folder"),
                   (b"\0" + game.encode("utf-16-le") + b"\0", "a --path folder"),
                   (b"x" + self.work.replace("/", "\\").encode() + b"\\b", "the work folder")]
        for data, label in planted:                                     # planted: one path each, three forms
            with open(lib, "wb") as stream:
                stream.write(data)
            rc, text = self.cli("leaks", "--work", self.work, "--path", game, project)
            self.assertEqual(rc, 1, text)
            self.assertIn(f"LEAK project/bin/libport.so: holds {label}'s path", text)
            self.assertNotIn(self.tmp, text)

    def test_leaks_home_and_block_edges(self):
        home = os.path.join(self.tmp, "home", "player")
        project = os.path.join(self.tmp, "project")
        os.makedirs(project)
        os.makedirs(self.work)
        old_home, old_block = os.environ.get("HOME"), derive.LEAK_BLOCK
        os.environ["HOME"] = home
        derive.LEAK_BLOCK = 7                                           # the path straddles many blocks
        try:
            self.write(project, "crash.txt", "frame 3 in " + os.path.join(home, "x.cpp"))
            rc, text = self.cli("leaks", "--work", self.work, project)
            self.assertEqual(rc, 1, text)
            self.assertIn("LEAK project/crash.txt: holds the home folder's path", text)
        finally:
            derive.LEAK_BLOCK = old_block
            if old_home is None:
                del os.environ["HOME"]
            else:
                os.environ["HOME"] = old_home

    def release(self):
        """A release folder holding a renamed derived output and a log naming the work folder."""
        self.assertEqual(self.do("run")[0], 0)
        release = os.path.join(self.tmp, "release")
        os.makedirs(release)
        copy, log = os.path.join(release, "copy.bin"), os.path.join(release, "build.log")
        shutil.copyfile(os.path.join(self.work, "rtti", "rtti.json"), copy)
        self.write(release, "build.log", "wrote " + os.path.join(self.work, "rtti", "rtti.json") + "\n")
        return release, copy, log

    def test_scans_read_what_they_are_given(self):
        # An engineering review's table: the folder fails both scans, and so must each offending file alone and a
        # folder that does not exist (both used to pass with nothing read).
        release, copy, log = self.release()
        missing = os.path.join(self.tmp, "relaese")
        rc, text = self.cli("guard", "--work", self.work, release)
        self.assertEqual(rc, 1, text)
        self.assertIn(f"DERIVED {copy}: identical to a derived output", text)
        rc, text = self.cli("leaks", "--work", self.work, release)
        self.assertEqual(rc, 1, text)
        self.assertIn("LEAK release/build.log: holds the work folder's path", text)
        rc, text = self.cli("guard", "--work", self.work, copy)
        self.assertEqual(rc, 1, text)
        self.assertIn(f"DERIVED {copy}: identical to a derived output", text)
        self.assertIn("(1 derived files; 1 files checked against 3 outputs from 3 step records)", text)
        rc, text = self.cli("leaks", "--work", self.work, log)
        self.assertEqual(rc, 1, text)
        self.assertIn("LEAK build.log: holds the work folder's path", text)
        self.assertIn("(1 of 1 files hold a private path)", text)
        for action in ("guard", "leaks"):
            rc, text = self.cli(action, "--work", self.work, release, missing)
            self.assertEqual(rc, 2, text)
            self.assertIn(f"derive: refused: {missing}: no such file or folder", text)
            self.assertNotIn("PASS", text)

    def test_guard_needs_a_record_inventory(self):
        release, copy, _ = self.release()
        for work in (os.path.join(self.tmp, "work", "derivd"), copy):     # misspelled, and not a folder
            rc, text = self.cli("guard", "--work", work, release)
            self.assertEqual(rc, 2, text)
            self.assertIn(f"derive: refused: --work {work}: not a folder", text)
        empty = os.path.join(self.tmp, "empty-work")
        os.makedirs(empty)
        rc, text = self.cli("guard", "--work", empty, release)
        self.assertEqual(rc, 2, text)
        self.assertIn("no step records with outputs", text)
        self.assertIn("--marker-only", text)
        rc, text = self.cli("guard", "--work", empty, "--marker-only", release)     # asked for: markers only
        self.assertEqual(rc, 0, text)
        self.assertIn("derive guard: PASS (0 derived files; 2 files checked for .port-derived folders only, "
                      "--marker-only)", text)
        shutil.copytree(os.path.join(self.work, "lift"), os.path.join(release, "lift"))
        rc, text = self.cli("guard", "--work", empty, "--marker-only", release)
        self.assertEqual(rc, 1, text)
        self.assertIn(derive.MARK, text)

    def test_scans_refuse_to_pass_on_nothing(self):
        release, _, _ = self.release()
        bare = os.path.join(self.tmp, "bare")
        os.makedirs(os.path.join(bare, "empty"))
        rc, text = self.cli("guard", "--work", self.work, bare)
        self.assertEqual(rc, 2, text)
        self.assertIn("derive: refused: no files to check", text)
        rc, text = self.cli("leaks", "--work", self.work, bare)
        self.assertEqual(rc, 2, text)
        self.assertIn("derive: refused: no files to scan", text)
        for flag, path in (("--work", os.path.join(self.tmp, "nowork")), ("--path", os.path.join(self.tmp, "nogame"))):
            args = ["--work", self.work] if flag == "--path" else []
            rc, text = self.cli("leaks", *args, flag, path, release)
            self.assertEqual(rc, 2, text)
            self.assertIn(f"derive: refused: {flag} {path}: no such file or folder", text)

    @unittest.skipIf(os.geteuid() == 0, "root reads an unreadable folder")
    def test_scans_stop_on_an_unreadable_folder(self):
        _, copy, _ = self.release()
        release = os.path.join(self.tmp, "release2")
        locked = os.path.join(release, "locked")
        os.makedirs(locked)
        self.write(release, "README.txt", "fine")
        self.write(locked, "build.log", self.work)                       # both would fail, if read
        shutil.copyfile(copy, os.path.join(locked, "copy.bin"))
        os.chmod(locked, 0)
        try:
            for action in ("guard", "leaks"):
                rc, text = self.cli(action, "--work", self.work, release)
                self.assertEqual(rc, 2, text)
                self.assertIn("derive: refused:", text)
                self.assertIn("Permission denied", text)
        finally:
            os.chmod(locked, 0o755)


if __name__ == "__main__":
    unittest.main()
