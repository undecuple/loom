"""Tests for repro.py on synthetic build folders and a fake build command (no game data). The differing file, the path
leak, the extra file and the nondeterministic build are planted faults."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import repro  # noqa: E402

CHUNK = "#include \"ppu_recomp.h\"\nvoid func_00010000(ppu_context* ctx) {\n    ctx->gpr[3] = 1;\n}\n" \
        "void func_00010010(ppu_context* ctx) {\n    ctx->gpr[3] = 2;\n}\n"

# A fake build: writes a lift chunk, a "library" and a cache; LEAK writes the work folder into the library, and
# STAMP a different value per run (a nondeterministic build).
BUILD = r'''
import os, sys
work = sys.argv[1]
os.makedirs(os.path.join(work, "derived", "lift"))
os.makedirs(os.path.join(work, "project", "bin"))
open(os.path.join(work, "derived", "lift", "ppu_recomp_000.cpp"), "w").write(%r)
lib = b"\x7fELF library bytes"
if os.environ.get("LEAK"):
    lib += os.path.abspath(work).encode()
if os.environ.get("STAMP"):
    lib += str(os.getpid()).encode()
if not os.environ.get("NOLIB"):
    open(os.path.join(work, "project", "bin", "libport.so"), "wb").write(lib)
open(os.path.join(work, "derived", ".cache.json"), "w").write(os.path.abspath(work))
''' % CHUNK

# A build that makes only its folder.
EMPTY_BUILD = "import os, sys\nos.makedirs(sys.argv[1])\n"


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = repro.main(list(argv))
    return rc, out.getvalue()


class Repro(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="repro-test.")
        self.build = os.path.join(self.dir, "fake_build.py")
        with open(self.build, "w") as f:
            f.write(BUILD)
        self.env = dict(os.environ)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def twice(self, *extra, **env):
        a, b = os.path.join(self.dir, "a"), os.path.join(self.dir, "second", "build-b")
        old = dict(os.environ)
        os.environ.update(env)
        try:
            return run("twice", "--a", a, "--b", b, "--ignore", "derived/.cache.json", *extra, "--",
                       sys.executable, "-I", self.build, "{work}")
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_deterministic_build(self):
        rc, out = self.twice()
        self.assertEqual(rc, 0, out)
        self.assertIn("REPRO SAME 2 files", out)
        self.assertNotIn(self.dir, out)

    def test_cache_counts_unless_ignored(self):
        a, b = os.path.join(self.dir, "a"), os.path.join(self.dir, "bb")
        rc, out = run("twice", "--a", a, "--b", b, "--", sys.executable, "-I", self.build, "{work}")
        self.assertEqual(rc, 1, out)
        self.assertIn("differs   derived/.cache.json", out)

    def test_path_leak_is_named(self):
        rc, out = self.twice(LEAK="1")                         # planted: the work folder inside the library
        self.assertEqual(rc, 1, out)
        self.assertIn("differs   project/bin/libport.so", out)
        self.assertIn("holds its own build folder's path (A and B): a path leak", out)
        self.assertIn("REPRO DIFFERS 1 of 2", out)
        self.assertNotIn(self.dir, out)

    def test_nondeterministic_build(self):
        rc, out = self.twice(STAMP="1")                        # planted: a value that changes per run
        self.assertEqual(rc, 1, out)
        at = re.search(r"first difference at byte (\d+)", out)
        self.assertTrue(at and int(at.group(1)) >= 18, out)     # inside the stamp after the 18 fixed bytes
        self.assertNotIn("path leak", out)

    def test_lift_functions_and_extra_files(self):
        rc, _ = self.twice()
        a, b = os.path.join(self.dir, "a"), os.path.join(self.dir, "second", "build-b")
        chunk = os.path.join(b, "derived", "lift", "ppu_recomp_000.cpp")
        with open(chunk, "w") as f:
            f.write(CHUNK.replace("= 2;", "= 3;"))             # planted: one function lifted differently
        with open(os.path.join(b, "project", "bin", "extra.txt"), "w") as f:
            f.write("x")
        rc, out = run("compare", a, b, "--ignore", "derived/.cache.json")
        self.assertEqual(rc, 1, out)
        self.assertIn("ppu_recomp_000.cpp: functions differ: func_00010010", out)
        self.assertIn("only in B project/bin/extra.txt", out)
        rc, out = run("compare", a, b, "--include", "derived/lift/**")
        self.assertIn("REPRO DIFFERS 1 of 1", out)

    def test_fingerprint_round_trip(self):
        self.twice()
        a = os.path.join(self.dir, "a")
        fp = os.path.join(self.dir, "known-good.json")
        rc, out = run("fingerprint", a, "--ignore", "derived/.cache.json", "--out", fp)
        self.assertEqual(rc, 0, out)
        with open(fp) as f:
            doc = json.load(f)
        self.assertEqual((doc["schema"], len(doc["files"])), ("loom.repro-fingerprint/1", 2))
        b = os.path.join(self.dir, "second", "build-b")
        rc, out = run("compare", fp, b, "--ignore", "derived/.cache.json")
        self.assertEqual(rc, 0, out)
        with open(os.path.join(b, "project", "bin", "libport.so"), "ab") as f:
            f.write(b"!")                                      # planted: a different library
        rc, out = run("compare", fp, b, "--ignore", "derived/.cache.json")
        self.assertEqual(rc, 1, out)
        self.assertIn("differs   project/bin/libport.so: sizes 18 and 19", out)

    def test_fingerprint_stays_out_of_git(self):
        repo = os.path.join(self.dir, "repo")
        os.makedirs(repo)
        subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
        rc, out = run("fingerprint", self.dir, "--out", os.path.join(repo, "fp.json"))
        self.assertEqual(rc, 2, out)
        self.assertIn("not ignored", out)

    def test_bad_usage(self):
        rc, out = run("twice", "--a", "x", "--b", "x", "--", "true", "{work}")
        self.assertEqual(rc, 2, out)
        rc, out = run("twice", "--a", "x", "--b", "y", "--", "true")
        self.assertEqual(rc, 2, out)
        os.makedirs(os.path.join(self.dir, "exists"))
        rc, out = run("twice", "--a", os.path.join(self.dir, "exists"), "--b", "y", "--", "true", "{work}")
        self.assertEqual(rc, 2, out)
        rc, out = run("compare", os.path.join(self.dir, "nope"), self.dir)
        self.assertEqual(rc, 2, out)

    def test_empty_folders_fail(self):
        a, b = os.path.join(self.dir, "ea"), os.path.join(self.dir, "eb")
        os.makedirs(a)
        os.makedirs(b)
        rc, out = run("compare", a, b)
        self.assertEqual(rc, 1, out)
        self.assertIn("REPRO EMPTY", out)
        rc, out = run("compare", a, b, "--allow-empty")        # an explicit opt-out still works
        self.assertEqual(rc, 0, out)
        self.assertIn("REPRO SAME 0 files", out)

    def test_twice_with_builds_that_make_nothing_fails(self):
        build = os.path.join(self.dir, "empty_build.py")
        with open(build, "w") as f:
            f.write(EMPTY_BUILD)
        rc, out = run("twice", "--a", os.path.join(self.dir, "a"), "--b", os.path.join(self.dir, "x", "b"), "--",
                      sys.executable, "-I", build, "{work}")
        self.assertEqual(rc, 1, out)
        self.assertIn("REPRO EMPTY", out)

    def test_mistyped_include_fails(self):
        self.twice()
        a, b = os.path.join(self.dir, "a"), os.path.join(self.dir, "second", "build-b")
        rc, out = run("compare", a, b, "--include", "**/*.so")
        self.assertEqual((rc, "REPRO SAME 1 files" in out), (0, True), out)
        rc, out = run("compare", a, b, "--include", "**/*.os")  # planted: a typo selects nothing
        self.assertEqual(rc, 1, out)
        self.assertIn("REPRO EMPTY", out)
        json_path = os.path.join(self.dir, "result.json")
        run("compare", a, b, "--include", "**/*.os", "--json", json_path)
        with open(json_path) as f:
            doc = json.load(f)
        self.assertEqual((doc["files"], doc["pass"]), (0, False))

    def test_several_includes_need_required_outputs(self):
        self.twice()
        a, b = os.path.join(self.dir, "a"), os.path.join(self.dir, "second", "build-b")
        rc, out = run("compare", a, b, "--include", "derived/lift/**", "--include", "project/**")
        self.assertEqual(rc, 2, out)
        self.assertIn("--require", out)
        rc, out = run("compare", a, b, "--include", "derived/lift/**", "--include", "project/**",
                      "--require", "project/bin/*.so", "--require", "derived/lift/*.cpp")
        self.assertEqual(rc, 0, out)
        self.assertIn("REPRO SAME 2 files", out)

    def test_missing_library_on_both_sides_fails(self):
        rc, out = self.twice("--include", "derived/lift/**", "--include", "project/**",
                             "--require", "project/bin/*.so", NOLIB="1")  # planted: the library is never built
        self.assertEqual(rc, 1, out)
        self.assertIn("missing   project/bin/*.so: no file in A or B", out)
        self.assertIn("REPRO MISSING 1 of 1 required outputs", out)

    def test_required_output_in_a_fingerprint(self):
        self.twice(NOLIB="1")
        a, b = os.path.join(self.dir, "a"), os.path.join(self.dir, "second", "build-b")
        fp = os.path.join(self.dir, "known-good.json")
        rc, out = run("fingerprint", a, "--ignore", "derived/.cache.json", "--require", "project/bin/*.so",
                      "--out", fp)
        self.assertEqual(rc, 1, out)
        self.assertFalse(os.path.exists(fp))
        rc, out = run("fingerprint", a, "--ignore", "derived/.cache.json", "--out", fp)
        self.assertEqual(rc, 0, out)
        rc, out = run("compare", fp, b, "--ignore", "derived/.cache.json", "--require", "project/bin/*.so")
        self.assertEqual(rc, 1, out)
        self.assertIn("REPRO MISSING", out)

    def test_empty_fingerprint_is_refused(self):
        empty = os.path.join(self.dir, "nothing")
        os.makedirs(empty)
        fp = os.path.join(self.dir, "empty.json")
        rc, out = run("fingerprint", empty, "--out", fp)
        self.assertEqual(rc, 1, out)
        self.assertIn("REPRO EMPTY", out)
        self.assertFalse(os.path.exists(fp))

    def test_globs(self):
        self.assertTrue(repro.glob_re("derived/**").match("derived/lift/a.cpp"))
        self.assertTrue(repro.glob_re("**/*.log").match("build/x/y.log"))
        self.assertTrue(repro.glob_re("**/*.log").match("y.log"))
        self.assertFalse(repro.glob_re("derived/*.json").match("derived/lift/a.json"))


if __name__ == "__main__":
    unittest.main()
