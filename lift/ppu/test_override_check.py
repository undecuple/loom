"""Tests for override_check.py on synth_ppc.py lifted by the carried lifter with two overrides (no game data). The
changed-code, changed-lift, missing-pin, stale-pin and not-a-start cases are planted faults, and so are the row pins:
a row at an older, newer or unknown lifter pin, a malformed one, one for the other lifter, and a row without one
(a warning, an error when the table requires pins)."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import override_check  # noqa: E402
import synth_ppc  # noqa: E402
from synth_elf import PF_R, PF_X, make_elf  # noqa: E402

TOOLS = os.path.join(HERE, "ps3recomp", "tools")
CUR = override_check.lifter_pins.lifter_pin(os.path.join(HERE, "PINNED.txt"))


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = override_check.main(list(argv))
    return rc, out.getvalue() + err.getvalue()


class OverrideCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="override-check-test.")
        with contextlib.redirect_stdout(io.StringIO()):
            assert synth_ppc.main([cls.dir]) == 0
        with open(os.path.join(cls.dir, "synth.bin"), "rb") as f:
            cls.code = f.read()
        _, funcs = synth_ppc.build()
        cls.addr = {fn["name"]: int(fn["start"], 16) for fn in funcs}
        cls.funcs = os.path.join(cls.dir, "synth.functions.json")
        cls.elf = cls.make_elf("synth.elf", cls.code)
        cls.table = cls.write("overrides.txt", f"{cls.addr['leaf_sum']:08X}  # ppu-pin={CUR} host body\n"
                                               f"{cls.addr['float_mix']:08X}  # ppu-pin={CUR} host body\n")
        cls.lift = os.path.join(cls.dir, "lift")
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(TOOLS, "ppu_lifter.py"),
                            os.path.join(cls.dir, "synth.bin"), "--raw", "--base", hex(synth_ppc.BASE), "--jobs", "1",
                            "--functions", cls.funcs, "--overrides", cls.table, "-o", cls.lift],
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stdout + r.stderr

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    @classmethod
    def write(cls, name, text):
        path = os.path.join(cls.dir, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    @classmethod
    def make_elf(cls, name, code):
        path = os.path.join(cls.dir, name)
        make_elf(path, [(synth_ppc.BASE, code, PF_R | PF_X)])
        return path

    def record(self, pins="pins.txt", table=None, lift=True):
        path = os.path.join(self.dir, pins)
        args = ["record", "--table", table or self.table, "--elf", self.elf, "--functions", self.funcs, "--pins", path]
        rc, out = run(*args + (["--lift", self.lift] if lift else []))
        self.assertEqual(rc, 0, out)
        return path

    def check(self, pins, elf=None, lift=None, table=None, extra=()):
        args = ["check", "--table", table or self.table, "--elf", elf or self.elf, "--functions", self.funcs,
                "--pins", pins]
        if lift is not False:
            args += ["--lift", lift or self.lift]
        return run(*args + list(extra))

    def test_record_then_check(self):
        pins = self.record()
        with open(pins) as f:
            text = f.read()
        self.assertTrue(text.startswith("# loom.override-pins/1\n"))
        self.assertEqual(text.count(" override code="), 2)
        self.assertIn(" lift=", text)
        result = os.path.join(self.dir, "result.json")
        rc, out = self.check(pins, extra=["--json", result])
        self.assertEqual(rc, 0, out)
        self.assertIn("OVERRIDES OK 2", out)
        self.assertNotIn("warning:", out)
        with open(result) as f:
            doc = json.load(f)
        self.assertEqual((doc["problems"], doc["warnings"], doc["lifter_pin"]), ([], [], CUR))

    def test_changed_code_fails(self):
        pins = self.record()
        code = bytearray(self.code)
        at = self.addr["float_mix"] - synth_ppc.BASE
        code[at + 3] ^= 0x01                                   # planted: another dump's function
        rc, out = self.check(pins, elf=self.make_elf("changed.elf", bytes(code)), lift=False)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"0x{self.addr['float_mix']:08X} override: CODE CHANGED", out)
        self.assertNotIn(f"0x{self.addr['leaf_sum']:08X}", out)
        self.assertIn("lift hashes were not checked", out)

    def copy_lift(self, name, edit):
        dst = os.path.join(self.dir, name)
        shutil.copytree(self.lift, dst)
        for f in os.listdir(dst):
            if f.startswith("ppu_recomp_") and f.endswith(".cpp"):
                p = os.path.join(dst, f)
                with open(p) as fh:
                    text = fh.read()
                with open(p, "w") as fh:
                    fh.write(edit(text))
        return dst

    def test_changed_lift_fails_and_comments_do_not(self):
        pins = self.record()
        head = "void func_%08X__lifted(ppu_context* ctx) {" % self.addr["leaf_sum"]
        commented = self.copy_lift("lift-comment", lambda t: t.replace(head, head + " /* a new comment */"))
        rc, out = self.check(pins, lift=commented)
        self.assertEqual(rc, 0, out)
        changed = self.copy_lift("lift-changed", lambda t: t.replace(head, head + "\n    ctx->gpr[3] = 0;"))
        rc, out = self.check(pins, lift=changed)                # planted: the lifter emits other code
        self.assertEqual(rc, 1, out)
        self.assertIn(f"0x{self.addr['leaf_sum']:08X} override: LIFT CHANGED", out)

    def test_missing_and_stale_pins(self):
        pins = self.record()
        table = self.write("more.txt", f"{self.addr['leaf_sum']:08X}\n{self.addr['vector_mix']:08X}\n")
        rc, out = self.check(pins, table=table, lift=False)    # planted: one row added, one removed
        self.assertEqual(rc, 1, out)
        self.assertIn(f"0x{self.addr['vector_mix']:08X} override: no pin", out)
        self.assertIn(f"0x{self.addr['float_mix']:08X} override: pinned but not in the table", out)

    def test_not_a_function_start(self):
        table = self.write("mid.txt", f"{self.addr['leaf_sum'] + 4:08X}\n")
        rc, out = run("record", "--table", table, "--elf", self.elf, "--functions", self.funcs, "--pins",
                      os.path.join(self.dir, "mid-pins.txt"))
        self.assertEqual(rc, 1, out)
        self.assertIn("not the start of a listed function", out)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "mid-pins.txt")))

    def test_override_without_a_lifted_body(self):
        table = self.write("unlifted.txt", f"{self.addr['entry']:08X}\n")     # lifted without this row
        rc, out = run("record", "--table", table, "--elf", self.elf, "--functions", self.funcs, "--lift", self.lift,
                      "--pins", os.path.join(self.dir, "unlifted-pins.txt"))
        self.assertEqual(rc, 1, out)
        self.assertIn("__lifted in the lift", out)

    def test_setjmp_rows_are_pinned(self):
        table = self.write("sj.txt", f"setjmp {self.addr['atomic_inc']:08X} status=0x10\n"
                                     f"longjmp {self.addr['loop_count']:08X}\n")
        pins = self.record("sj-pins.txt", table=table, lift=False)
        with open(pins) as f:
            text = f.read()
        self.assertIn(f"{self.addr['atomic_inc']:08X} setjmp code=", text)
        self.assertIn(f"{self.addr['loop_count']:08X} longjmp code=", text)
        rc, out = self.check(pins, table=table, lift=False)
        self.assertEqual(rc, 0, out)

    def test_pins_must_stay_untracked(self):
        repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(repo, "local"))
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@example.invalid")

        def git(*args):
            subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True, env=env)
        git("init", "-q")
        with open(os.path.join(repo, ".gitignore"), "w") as f:
            f.write("local/\n")
        args = ["--table", self.table, "--elf", self.elf, "--functions", self.funcs, "--lift", self.lift]
        cwd = os.getcwd()
        os.chdir(repo)
        try:
            rc, out = run("record", *args)                     # the default: local/override-pins.txt, ignored
            self.assertEqual(rc, 0, out)
            self.assertTrue(os.path.isfile(os.path.join(repo, "local", "override-pins.txt")))
            rc, out = run("check", *args)
            self.assertEqual(rc, 0, out)
            rc, out = run("record", *args, "--pins", "pins.txt")   # planted: not ignored
            self.assertEqual(rc, 2, out)
            self.assertIn("not ignored", out)
            shutil.copy(os.path.join(repo, "local", "override-pins.txt"), os.path.join(repo, "pins.txt"))
            git("add", "pins.txt")                             # planted: a tracked pins file
            rc, out = run("check", *args, "--pins", "pins.txt")
            self.assertEqual(rc, 2, out)
            self.assertIn("git tracks this file", out)
        finally:
            os.chdir(cwd)

    # ---- row pins ----

    def pin_table(self, name, pins, header=""):
        """A table of leaf_sum and float_mix with the given comments' first words."""
        return self.write(name, header + f"{self.addr['leaf_sum']:08X}  # {pins[0]} host body\n"
                                         f"{self.addr['float_mix']:08X}  # {pins[1]} host body\n")

    def pinned_history(self, *texts):
        """A PINNED.txt in a git repository whose commits hold each text in turn; the working file is the real one."""
        repo = os.path.join(self.dir, "loom-history")
        shutil.rmtree(repo, ignore_errors=True)
        os.makedirs(repo)
        path = os.path.join(repo, "PINNED.txt")
        with open(os.path.join(HERE, "PINNED.txt")) as f:
            real = f.read()

        def git(*args):
            subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args),
                           check=True, capture_output=True)
        git("init", "-q")
        for i, text in enumerate(texts):
            with open(path, "w") as f:
                f.write(text)
            git("add", "PINNED.txt")
            git("commit", "-q", "-m", f"pin {i}")
        with open(path, "w") as f:
            f.write(real)
        return path, real

    def test_row_pin_older_newer_unknown(self):
        pins = self.record()
        with open(os.path.join(HERE, "PINNED.txt")) as f:
            real = f.read()
        old = real.replace("file tools/ppu_lifter.py sha256=", "file tools/ppu_lifter.py sha256=0")
        new = real.replace("file tools/ppu_disasm.py sha256=", "file tools/ppu_disasm.py sha256=1")
        old_id, new_id = (override_check.lifter_pins.pin_id(t) for t in (old, new))
        loom, _ = self.pinned_history(old, real, new)
        self.assertEqual(override_check.lifter_pins.lifter_pin(loom), CUR)
        table = self.pin_table("aged.txt", [f"ppu-pin={old_id}", f"ppu-pin={new_id}"])     # planted: older, newer
        rc, out = self.check(pins, table=table, lift=False, extra=["--loom-pinned", loom])
        self.assertEqual(rc, 1, out)
        self.assertIn(f"0x{self.addr['leaf_sum']:08X} override: was reviewed against lifter pin {old_id} (older), "
                      f"the lifter is now {CUR}: compare the lifts (lift/diff), review the override, then set "
                      f"ppu-pin={CUR}", out)
        self.assertIn(f"0x{self.addr['float_mix']:08X} override: was reviewed against lifter pin {new_id} (newer than "
                      f"this lifter)", out)
        self.assertIn("OVERRIDES FAIL 2 problems", out)
        table = self.pin_table("unknown.txt", ["ppu-pin=0123456789ab", f"ppu-pin={CUR}"])  # planted: unknown
        rc, out = self.check(pins, table=table, lift=False, extra=["--loom-pinned", loom])
        self.assertEqual(rc, 1, out)
        self.assertIn("lifter pin 0123456789ab (unknown: not in this lifter's history)", out)
        table = self.pin_table("fixed.txt", [f"ppu-pin={CUR}", f"ppu-pin={CUR}"])          # fixed
        rc, out = self.check(pins, table=table, lift=False, extra=["--loom-pinned", loom])
        self.assertEqual(rc, 0, out)

    def test_row_pin_missing_warns_unless_required(self):
        pins = self.record()
        table = self.pin_table("unpinned.txt", ["", f"ppu-pin={CUR}"])                     # planted: no pin
        rc, out = self.check(pins, table=table, lift=False)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"warning: 0x{self.addr['leaf_sum']:08X} override: has no ppu-pin=", out)
        rc, out = self.check(pins, table=table, lift=False, extra=["--require-pinned"])
        self.assertEqual(rc, 1, out)
        self.assertIn(f"0x{self.addr['leaf_sum']:08X} override: has no ppu-pin=", out)
        self.assertNotIn("warning:", out)
        table = self.pin_table("required.txt", ["", f"ppu-pin={CUR}"], header="# require-pinned\n")
        rc, out = self.check(pins, table=table, lift=False)
        self.assertEqual(rc, 1, out)
        table = self.pin_table("required-fixed.txt", [f"ppu-pin={CUR}"] * 2, header="# require-pinned\n")
        rc, out = self.check(pins, table=table, lift=False)                                 # fixed
        self.assertEqual(rc, 0, out)

    def test_row_pin_malformed_or_other_lifter(self):
        pins = self.record()
        table = self.pin_table("bad-row-pins.txt", ["ppu-pin=XYZ", f"spu-pin={CUR}"])        # planted
        rc, out = self.check(pins, table=table, lift=False)
        self.assertEqual(rc, 1, out)
        self.assertIn("ppu-pin='XYZ' is not a lifter pin id", out)
        self.assertIn("has spu-pin=, but the table is checked against lift/ppu", out)
        pinned_later = self.pin_table("later-word.txt", [f"host body ppu-pin={CUR}", f"ppu-pin={CUR}"])
        rc, out = self.check(pins, table=pinned_later, lift=False)                           # not the first word
        self.assertEqual(rc, 0, out)
        self.assertIn(f"warning: 0x{self.addr['leaf_sum']:08X} override: has no ppu-pin=", out)

    def test_bad_inputs_exit_2(self):
        bad = self.write("bad-pins.txt", "not pins\n")
        rc, out = self.check(bad)
        self.assertEqual(rc, 2, out)
        self.assertIn("not a loom.override-pins/1 file", out)
        twice = self.write("twice.txt", f"{self.addr['leaf_sum']:08X}\n{self.addr['leaf_sum']:08X}\n")
        rc, out = run("record", "--table", twice, "--elf", self.elf, "--functions", self.funcs, "--pins",
                      os.path.join(self.dir, "x.txt"))
        self.assertEqual(rc, 2, out)
        self.assertIn("listed twice", out)


if __name__ == "__main__":
    unittest.main()
