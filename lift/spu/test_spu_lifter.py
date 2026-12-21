"""The carried SPU lifter: its pin record, the series against the carried files, and a lift of the synthetic program
of exec_spu_lift.py, twice, with identical output (no game code or data; running the lifted code is that check's)."""
import contextlib
import filecmp
import io
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import exec_spu_lift  # noqa: E402
import pinned  # noqa: E402


def quiet(fn, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = fn(*args, **kw)
    return rc, out.getvalue()


def read_list(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return [ln.split("#", 1)[0].strip() for ln in f if ln.split("#", 1)[0].strip()]


class Pinned(unittest.TestCase):
    def test_carried_files_match_the_record(self):
        rc, out = quiet(pinned.main, [])
        self.assertEqual(rc, 0, out)
        self.assertIn("PINNED OK (48 entries)", out)  # 37 patches, 10 files and the licence

    def test_same_commit_as_the_ppu_lifter(self):
        self.assertEqual(pinned.COMMIT, "ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5")

    def copy(self, d):
        root = os.path.join(d, "spu")
        os.makedirs(root)
        for name in ("files.txt", "series.txt", "PINNED.txt"):
            shutil.copy(os.path.join(HERE, name), root)
        for name in ("ps3recomp", "patches"):
            shutil.copytree(os.path.join(HERE, name), os.path.join(root, name))
        return root

    def test_a_changed_file_or_patch_fails(self):
        for rel in (os.path.join("ps3recomp", "runtime", "spu", "spu_helpers.h"),
                    os.path.join("patches", read_list("series.txt")[0].split()[-1])):
            with self.subTest(rel=rel), tempfile.TemporaryDirectory() as d:
                root = self.copy(d)
                with open(os.path.join(root, rel), "a", encoding="utf-8") as f:
                    f.write("\n")
                rc, out = quiet(pinned.main, [], root=root)
                self.assertEqual(rc, 1, out)
                self.assertIn("PINNED differs", out)


class Series(unittest.TestCase):
    def test_every_patch_is_listed_present_and_cut_to_the_carried_files(self):
        files = set(read_list("files.txt"))
        names = [e.split()[-1] for e in read_list("series.txt")]
        self.assertEqual(len(names), 37)
        self.assertEqual(sorted(names), sorted(os.listdir(os.path.join(HERE, "patches"))))
        for name in names:
            with open(os.path.join(HERE, "patches", name), encoding="utf-8") as f:
                touched = set(re.findall(r"(?m)^\+\+\+ b/(\S+)", f.read()))
            self.assertTrue(touched, name)
            self.assertLessEqual(touched, files, name)

    def test_the_carried_files_are_the_listed_ones(self):
        have = set()
        for root, _, names in os.walk(os.path.join(HERE, "ps3recomp")):
            for n in names:
                have.add(os.path.relpath(os.path.join(root, n), os.path.join(HERE, "ps3recomp")).replace(os.sep, "/"))
        self.assertEqual(have, set(read_list("files.txt")) | {"LICENSE"})


class Lift(unittest.TestCase):
    def test_synthetic_program_lifts_the_same_twice(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a"), os.path.join(d, "b")
            log = exec_spu_lift.lift(a)
            exec_spu_lift.lift(b)
            self.assertIn("3 function(s) lifted", log)
            for name in ("spu_recomp.c", "spu_recomp.h"):
                self.assertTrue(filecmp.cmp(os.path.join(a, name), os.path.join(b, name), shallow=False), name)
            with open(os.path.join(a, "spu_recomp.c"), encoding="utf-8") as f:
                src = f.read()
            for want in ("SPU_ABI void spu_func_00004000(spu_context* ctx)", "spu_func_00004024(ctx);",
                         "spu_frsqest(ctx->gpr[6])", "spu_fi(ctx->gpr[6], ctx->gpr[9])", "spu_shufb1(",
                         "goto loc_0000400C;"):
                self.assertIn(want, src)
            self.assertNotIn("spu_unsupported", src)


if __name__ == "__main__":
    unittest.main()
