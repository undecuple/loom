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
        self.assertFalse(os.path.exists(os.path.join(self.work, ".lift.running")))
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


if __name__ == "__main__":
    unittest.main()
