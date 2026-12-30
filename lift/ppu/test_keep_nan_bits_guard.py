"""--keep-nan-bits refuses a fast-math build (no game code or data).

The option's helpers tell a NaN from a number with `f != f`, which -ffast-math lets the compiler fold to false, so a
signaling NaN would take the C conversion again without a word. The header the option writes stops such a build with an
#error. Here a made-up program with one lfs and stfs is lifted with the option and compiled with clang++ (or $CXX), once
plainly and once with -ffast-math, which must fail naming the option.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import synth_elf  # noqa: E402
from synth_ppc import BASE, BLR, d_form  # noqa: E402
from synth_ppc import Program  # noqa: E402

LIFTER = os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py")
CXX = os.environ.get("CXX") or shutil.which("clang++")


@unittest.skipUnless(CXX, "no C++ compiler (set CXX or put clang++ on PATH)")
class FastMath(unittest.TestCase):
    def test_fast_math_is_refused(self):
        tmp = tempfile.mkdtemp(prefix="keep-nan-bits-guard-")
        self.addCleanup(shutil.rmtree, tmp)
        p = Program()
        p.function("singles", lambda q: q.emit(d_form(48, 1, 3, 0), d_form(52, 1, 4, 0), BLR))
        text, funcs = p.assemble()
        elf = os.path.join(tmp, "t.elf")
        synth_elf.make_elf(elf, [(BASE, text, synth_elf.PF_R | synth_elf.PF_X)])
        with open(os.path.join(tmp, "f.json"), "w") as f:
            json.dump(funcs, f)
        out = os.path.join(tmp, "lift")
        r = subprocess.run([sys.executable, "-I", "-B", LIFTER, elf, "-o", out, "--jobs", "1", "--functions",
                            os.path.join(tmp, "f.json"), "--code-end", hex(BASE + len(text)), "--keep-nan-bits", "all"],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cmd = [CXX, "-std=gnu++17", "-O1", "-Wno-macro-redefined", "-fsyntax-only", "-I", out, "-I",
               os.path.join(HERE, "ps3recomp", "runtime", "ppu"), os.path.join(out, "ppu_recomp_000.cpp")]
        plain = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        fast = subprocess.run(cmd + ["-ffast-math"], capture_output=True, text=True)
        self.assertNotEqual(fast.returncode, 0)
        self.assertIn("--keep-nan-bits: the NaN test", fast.stderr)


if __name__ == "__main__":
    unittest.main()
