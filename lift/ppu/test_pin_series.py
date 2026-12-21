#!/usr/bin/env python3
"""Tests for pin_series.py with a synthetic toolkit repository and patches (no game data, no network).
The failing-series and differing-compare cases are planted faults."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pin_series  # noqa: E402

LIFTER = "".join(f"line {i}\n" for i in range(1, 21))


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", "-C", cwd] + list(args), check=True, stdout=subprocess.PIPE, env=env,
                          text=True).stdout.strip()


def hunk(path, old, new, at, before, after):
    """A one-line change at line `at` with one context line on each side."""
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -{at - 1},3 +{at - 1},3 @@\n"
            f" {before}\n-{old}\n+{new}\n {after}\n")


def lifter_hunk(old, new, at):
    return hunk("tools/ppu_lifter.py", old, new, at, f"line {at - 1}", f"line {at + 1}")


def rt_hunk(old, new):
    return hunk("runtime/rt.c", old, new, 2, "rt 0", "rt 9")


class PinSeriesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="lift-pin-test.")
        self.repo = os.path.join(self.dir, "toolkit")
        os.makedirs(os.path.join(self.repo, "tools"))
        os.makedirs(os.path.join(self.repo, "runtime"))
        with open(os.path.join(self.repo, "tools", "ppu_lifter.py"), "w") as f:
            f.write(LIFTER)
        with open(os.path.join(self.repo, "runtime", "rt.c"), "w") as f:
            f.write("rt 0\nrt 1\nrt 9\n")
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.pdir = os.path.join(self.dir, "patches")
        os.makedirs(self.pdir)
        # 0001 touches the lifter and the runtime: only the lifter hunk may be applied.
        self.add("0001-a.patch", lifter_hunk("line 3", "line 3 A", 3) + rt_hunk("rt 1", "rt 2"))
        self.add("0002-b.patch", lifter_hunk("line 10", "line 10 B", 10))
        self.add("0003-runtime-only.patch", rt_hunk("rt 1", "rt 3"))
        self.add("0004-needs-a.patch", lifter_hunk("line 3 A", "line 3 AA", 3))
        self.add("0009-conflicts.patch", lifter_hunk("line 3 X", "line 3 Y", 3))
        self.files = self.write("files.txt", "# lifter files\ntools/ppu_lifter.py\n")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def add(self, name, text):
        with open(os.path.join(self.pdir, name), "w") as f:
            f.write(text)

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def run_tool(self, series, *extra):
        s = self.write("series.txt", "".join(f"t {x}\n" for x in series))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = pin_series.main(["--toolkit", self.repo, "--commit", self.commit, "--files", self.files, "--series",
                                  s, "--dir", f"t={self.pdir}"] + list(extra))
        return rc, buf.getvalue()

    def test_series_applies_lifter_hunks_only(self):
        out_tree = os.path.join(self.dir, "out")
        rc, out = self.run_tool(["0001-a.patch", "0002-b.patch", "0003-runtime-only.patch"], "--out", out_tree)
        self.assertEqual(rc, 0, out)
        self.assertIn("t:0003-runtime-only.patch\tno lifter file", out)
        self.assertIn("PIN-SERIES OK 2 patches", out)
        with open(os.path.join(out_tree, "tools", "ppu_lifter.py")) as f:
            text = f.read()
        self.assertIn("line 3 A\n", text)
        self.assertIn("line 10 B\n", text)
        self.assertFalse(os.path.exists(os.path.join(out_tree, "runtime")))

    def test_failing_series(self):
        rc, out = self.run_tool(["0004-needs-a.patch"])
        self.assertEqual(rc, 1, out)
        self.assertIn("PIN-SERIES FAIL t:0004-needs-a.patch", out)

    def test_probes(self):
        probe = self.write("probe.txt", "t 0001-a.patch\nt 0004-needs-a.patch\nt 0009-conflicts.patch\n")
        rc, out = self.run_tool(["0001-a.patch"], "--probe", probe)
        self.assertEqual(rc, 0, out)
        self.assertIn("probe t:0001-a.patch\talready-in", out)
        self.assertIn("probe t:0004-needs-a.patch\tapplies", out)
        self.assertIn("probe t:0009-conflicts.patch\tconflicts", out)

    def test_compare(self):
        ref = os.path.join(self.dir, "ref")
        os.makedirs(os.path.join(ref, "tools"))
        with open(os.path.join(ref, "tools", "ppu_lifter.py"), "w") as f:
            f.write(LIFTER.replace("line 3\n", "line 3 A\n"))
        rc, out = self.run_tool(["0001-a.patch"], "--compare", ref)
        self.assertEqual(rc, 0, out)
        self.assertIn("tools/ppu_lifter.py\tsame", out)
        rc, out = self.run_tool(["0001-a.patch", "0002-b.patch"], "--compare", ref)      # planted: one more patch
        self.assertEqual(rc, 1, out)
        self.assertIn("DIFFERS", out)

    def test_a_listed_file_a_patch_creates(self):
        # ppu_setjmp.h is not in the pinned commit: patch 1116 creates it. Without such a patch it is a usage error.
        self.add("0005-new.patch", "diff --git a/tools/new.h b/tools/new.h\nnew file mode 100644\n--- /dev/null\n"
                 "+++ b/tools/new.h\n@@ -0,0 +1,2 @@\n+new 1\n+new 2\n")
        self.files = self.write("files.txt", "tools/ppu_lifter.py\ntools/new.h\n")
        out_tree = os.path.join(self.dir, "out")
        rc, out = self.run_tool(["0001-a.patch", "0005-new.patch"], "--out", out_tree)
        self.assertEqual(rc, 0, out)
        with open(os.path.join(out_tree, "tools", "new.h")) as f:
            self.assertEqual(f.read(), "new 1\nnew 2\n")
        err = io.StringIO()
        with redirect_stderr(err):
            rc, out = self.run_tool(["0001-a.patch"])
        self.assertEqual(rc, 2, out)
        self.assertIn("no patch of the series creates it", err.getvalue())

    def test_unknown_tag_is_a_usage_error(self):
        s = self.write("series.txt", "zz 0001-a.patch\n")
        rc = pin_series.main(["--toolkit", self.repo, "--commit", self.commit, "--files", self.files, "--series", s,
                              "--dir", f"t={self.pdir}"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
