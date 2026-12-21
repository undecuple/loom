"""The carried lifter: its pin record, a lift of the synthetic program, and determinism (no game code or data)."""
import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PPU = HERE
sys.path.insert(0, PPU)
sys.path.insert(0, os.path.join(PPU, "..", "diff"))
import lift_diff  # noqa: E402
import pinned  # noqa: E402
import synth_ppc  # noqa: E402

TOOLS = os.path.join(PPU, "ps3recomp", "tools")


def quiet(fn, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = fn(*args, **kw)
    return rc, out.getvalue()


class Pinned(unittest.TestCase):
    def test_carried_files_match_the_record(self):
        rc, out = quiet(pinned.main, [])
        self.assertEqual(rc, 0, out)
        self.assertIn("PINNED OK (25 entries)", out)  # 16 patches, 8 files and the licence

    def test_a_changed_file_or_patch_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "ppu")
            shutil.copytree(PPU, root, ignore=shutil.ignore_patterns("test_*.py", "__pycache__"))
            with open(os.path.join(root, "ps3recomp", "tools", "ppu_lifter.py"), "a") as f:
                f.write("# planted\n")
            rc, out = quiet(pinned.main, [], root=root)
            self.assertEqual(rc, 1)
            self.assertIn("file tools/ppu_lifter.py", out)
            first = sorted(os.listdir(os.path.join(root, "patches")))[0]
            with open(os.path.join(root, "patches", first), "a") as f:
                f.write("\n")
            rc, out = quiet(pinned.main, [], root=root)
            self.assertIn(f"patch {first}", out)

    def test_only_lifter_hunks_are_carried(self):
        allowed = set(pinned.read_list(os.path.join(PPU, "files.txt")))
        for name in os.listdir(os.path.join(PPU, "patches")):
            with open(os.path.join(PPU, "patches", name), encoding="utf-8") as f:
                touched = set(re.findall(r"^\+\+\+ b/(\S+)", f.read(), re.M))
            with self.subTest(patch=name):
                self.assertTrue(touched, "a patch with no hunks")
                self.assertLessEqual(touched, allowed)


class Lift(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="lifter-test-")
        with contextlib.redirect_stdout(io.StringIO()):
            assert synth_ppc.main([os.path.join(cls.tmp, "in")]) == 0
        cls.out = [cls.lift(os.path.join(cls.tmp, f"out{i}")) for i in (1, 2)]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    @classmethod
    def lift(cls, out):
        src = os.path.join(cls.tmp, "in")
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(TOOLS, "ppu_lifter.py"),
                            os.path.join(src, "synth.bin"), "--raw", "--base", hex(synth_ppc.BASE), "--jobs", "1",
                            "--functions", os.path.join(src, "synth.functions.json"), "-o", out],
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stdout + r.stderr
        return out

    def text(self):
        parts = []
        for name in sorted(os.listdir(self.out[0])):
            with open(os.path.join(self.out[0], name), encoding="utf-8") as f:
                parts.append(f.read())
        return "\n".join(parts)

    def test_every_function_is_lifted(self):
        text = self.text()
        _, funcs = synth_ppc.build()
        for fn in funcs:
            with self.subTest(fn=fn["name"]):
                self.assertRegex(text, r"\nvoid func_%08X\(ppu_context\* ctx\) \{" % int(fn["start"], 16))

    def test_the_odd_instructions_reach_their_runtime_calls(self):
        text = self.text()
        for needle in ("ppu_stwcx32(", "lv2_syscall(ctx)", "ppu_fmadd_core(", "vmx_vmaddfp(", "ctx->ctr ="):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertNotRegex(text, r"(?i)unhandled|unimplemented opcode")

    def test_two_lifts_are_identical(self):
        rc, out = quiet(lift_diff.main, [self.out[0], self.out[1], "--expect-same", "--show", "0"])
        self.assertEqual(rc, 0, out)
        self.assertIn("functions_old=8 functions_new=8 changed=0", out)


if __name__ == "__main__":
    unittest.main()
