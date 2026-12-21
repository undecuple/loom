"""verify_export.py on synthetic repositories made here: an exact parentless export passes, and each must-fail control
(one byte, a mode, a symlink target, a missing file, a parent, a shallow clone, unrelated roots) fails; with --parent, an
export whose one parent is the previous public head passes, and no parent, two parents, a wrong parent or a changed
tree fail."""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import verify_export  # noqa: E402

IDENTITY = {"GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


@unittest.skipUnless(shutil.which("git"), "needs git")
class VerifyExport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "dev")
        os.makedirs(self.repo)
        self.git("init", "-q")
        self.git("config", "core.filemode", "true")
        self.git("config", "core.symlinks", "true")
        self.write("README.md", "first\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        # The reviewed tree: a text file, an executable, a symlink and a nested file, with history before it.
        self.write("README.md", "Loom\n")
        self.write("run.sh", "#!/bin/sh\necho ok\n")
        os.chmod(self.path("run.sh"), 0o755)
        os.symlink("README.md", self.path("link"))
        self.write("sub/data.txt", "abc\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "reviewed")
        self.reviewed = self.git("rev-parse", "HEAD")

    def path(self, rel):
        return os.path.join(self.repo, *rel.split("/"))

    def write(self, rel, text):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "w") as f:
            f.write(text)

    def git(self, *args, repo=None):
        r = subprocess.run(["git", "-C", repo or self.repo, *args], capture_output=True, text=True, check=True,
                           env=dict(os.environ, **IDENTITY))
        return r.stdout.strip()

    def export(self, *parents, tree=None):
        """A commit of the work tree's current state (or of tree), with the given parents (none: a root)."""
        if tree is None:
            self.git("add", "-A")
            tree = self.git("write-tree")
        flags = [x for p in parents for x in ("-p", p)]
        return self.git("commit-tree", tree, *flags, "-m", "export")

    def check(self, reviewed, exported, repo=None, parent=None):
        out, err = io.StringIO(), io.StringIO()
        extra = ["--parent", parent] if parent is not None else []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = verify_export.main([reviewed, exported, "--repo", repo or self.repo, *extra])
        return rc, out.getvalue() + err.getvalue()

    def test_exact_root_export_passes(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        exported = self.export(tree=tree)
        rc, out = self.check(self.reviewed, exported)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.strip(), f"verified root {exported} tree {tree}")

    def test_one_byte_change_fails(self):
        self.write("sub/data.txt", "abd\n")
        rc, out = self.check(self.reviewed, self.export())
        self.assertEqual(rc, 1, out)
        self.assertIn("M\tsub/data.txt", out)
        self.assertIn("EXPORT FAIL tree", out)

    def test_mode_only_change_fails(self):
        os.chmod(self.path("run.sh"), 0o644)
        rc, out = self.check(self.reviewed, self.export())
        self.assertEqual(rc, 1, out)
        self.assertIn("run.sh", out)

    def test_symlink_target_change_fails(self):
        os.remove(self.path("link"))
        os.symlink("sub/data.txt", self.path("link"))
        rc, out = self.check(self.reviewed, self.export())
        self.assertEqual(rc, 1, out)
        self.assertIn("M\tlink", out)

    def test_missing_tracked_file_fails(self):
        os.remove(self.path("sub/data.txt"))
        rc, out = self.check(self.reviewed, self.export())
        self.assertEqual(rc, 1, out)
        self.assertIn("D\tsub/data.txt", out)

    def test_equal_tree_with_a_parent_fails(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        exported = self.export(self.reviewed, tree=tree)
        rc, out = self.check(self.reviewed, exported)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"has a parent ({self.reviewed})", out)

    def test_shallow_clone_does_not_hide_a_parent(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        exported = self.export(self.reviewed, tree=tree)
        self.git("branch", "with-parent", exported)
        shallow = os.path.join(self.tmp.name, "shallow")
        self.git("clone", "-q", "--depth", "1", "--branch", "with-parent", "--no-local", f"file://{self.repo}",
                 shallow, repo=self.tmp.name)
        # The shallow history shows the export as a root; its own header still names the parent.
        self.assertEqual(self.git("rev-list", "--parents", "-n", "1", exported, repo=shallow), exported)
        self.git("fetch", "-q", "--depth", "1", "origin", self.reviewed, repo=shallow)
        rc, out = self.check(self.reviewed, exported, repo=shallow)
        self.assertEqual(rc, 1, out)
        self.assertIn("has a parent", out)

    def test_unrelated_roots_with_different_trees_fail(self):
        other = os.path.join(self.tmp.name, "other")
        os.makedirs(other)
        self.git("init", "-q", repo=other)
        with open(os.path.join(other, "README.md"), "w") as f:
            f.write("something else\n")
        self.git("add", "-A", repo=other)
        self.git("commit", "-q", "-m", "unrelated", repo=other)
        self.git("fetch", "-q", other, "HEAD")
        unrelated = self.git("rev-parse", "FETCH_HEAD")
        rc, out = self.check(self.reviewed, unrelated)
        self.assertEqual(rc, 1, out)
        self.assertIn("D\trun.sh", out)                   # the two-endpoint diff needs no merge base
        self.assertIn("M\tREADME.md", out)

    def test_replacement_refs_are_ignored(self):
        # A replace ref that swaps the export for a parentless commit must not make a parented export pass.
        tree = self.git("rev-parse", "HEAD^{tree}")
        parented = self.export(self.reviewed, tree=tree)
        root = self.export(tree=tree)
        self.git("replace", parented, root)
        rc, out = self.check(self.reviewed, parented)
        self.assertEqual(rc, 1, out)
        self.assertIn("has a parent", out)

    def previous_public_head(self):
        """A parentless commit standing for the last public release: a different tree, unrelated to the history."""
        blob = subprocess.run(["git", "-C", self.repo, "hash-object", "-w", "--stdin"], input="old release\n",
                              capture_output=True, text=True, check=True, env=dict(os.environ, **IDENTITY)).stdout.strip()
        tree = subprocess.run(["git", "-C", self.repo, "mktree"], input=f"100644 blob {blob}\tREADME.md\n",
                              capture_output=True, text=True, check=True, env=dict(os.environ, **IDENTITY)).stdout.strip()
        return self.export(tree=tree)

    def test_export_on_previous_head_passes(self):
        prev = self.previous_public_head()
        tree = self.git("rev-parse", "HEAD^{tree}")
        exported = self.export(prev, tree=tree)
        rc, out = self.check(self.reviewed, exported, parent=prev)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.strip(), f"verified export {exported} tree {tree} parent {prev}")

    def test_parent_mode_root_export_fails(self):
        prev = self.previous_public_head()
        exported = self.export(tree=self.git("rev-parse", "HEAD^{tree}"))
        rc, out = self.check(self.reviewed, exported, parent=prev)
        self.assertEqual(rc, 1, out)
        self.assertIn("EXPORT FAIL", out)
        self.assertIn("has no parent", out)

    def test_parent_mode_two_parents_fail(self):
        prev = self.previous_public_head()
        exported = self.export(prev, self.reviewed, tree=self.git("rev-parse", "HEAD^{tree}"))
        rc, out = self.check(self.reviewed, exported, parent=prev)
        self.assertEqual(rc, 1, out)
        self.assertIn("EXPORT FAIL", out)
        self.assertIn("has 2 parents", out)

    def test_parent_mode_wrong_parent_fails(self):
        prev = self.previous_public_head()
        exported = self.export(self.reviewed, tree=self.git("rev-parse", "HEAD^{tree}"))
        rc, out = self.check(self.reviewed, exported, parent=prev)
        self.assertEqual(rc, 1, out)
        self.assertIn("EXPORT FAIL", out)
        self.assertIn(f"parent {self.reviewed} is not the previous head {prev}", out)

    def test_parent_mode_tree_mismatch_fails(self):
        prev = self.previous_public_head()
        self.write("sub/data.txt", "abd\n")
        rc, out = self.check(self.reviewed, self.export(prev), parent=prev)
        self.assertEqual(rc, 1, out)
        self.assertIn("M\tsub/data.txt", out)
        self.assertIn("EXPORT FAIL tree", out)

    def test_parent_mode_replacement_refs_are_ignored(self):
        # A replace ref that swaps a wrongly parented export for a correct one must not make it pass.
        prev = self.previous_public_head()
        tree = self.git("rev-parse", "HEAD^{tree}")
        wrong = self.export(self.reviewed, tree=tree)
        self.git("replace", wrong, self.export(prev, tree=tree))
        rc, out = self.check(self.reviewed, wrong, parent=prev)
        self.assertEqual(rc, 1, out)
        self.assertIn("is not the previous head", out)

    def test_parent_mode_unknown_parent_is_bad_usage(self):
        exported = self.export(self.reviewed, tree=self.git("rev-parse", "HEAD^{tree}"))
        rc, out = self.check(self.reviewed, exported, parent="0" * 40)
        self.assertEqual(rc, 2, out)

    def test_bad_usage(self):
        rc, out = self.check(self.reviewed, "0" * 40)
        self.assertEqual(rc, 2, out)
        rc, out = self.check(self.reviewed, self.reviewed, repo=os.path.join(self.tmp.name, "nope"))
        self.assertEqual(rc, 2, out)


if __name__ == "__main__":
    unittest.main()
