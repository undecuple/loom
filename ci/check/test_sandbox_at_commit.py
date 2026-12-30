"""sandbox_at_commit.sh in a synthetic repository, with a stand-in check.py that prints what the test says."""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHECK = """import os, sys
print(os.environ["SAYS"])
if os.environ.get("TOUCH"): open(os.environ["TOUCH"], "w").close()
sys.exit(int(os.environ.get("RC", "0")))
"""
PASS = "PASS sandbox        0.3s\ncheck: PASS (1 of 1 passed or skipped)"
SKIP = "SKIP sandbox        0.1s\ncheck: PASS (1 of 1 passed or skipped)"


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class SandboxAtCommit(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, "ci", "check"))
        shutil.copy(os.path.join(HERE, "sandbox_at_commit.sh"), os.path.join(self.root, "ci", "check"))
        self.write("ci/check/check.py", CHECK)
        self.write("file", "one\n")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "one")

    def write(self, name, text):
        with open(os.path.join(self.root, name), "w") as f:
            f.write(text)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def run_it(self, says=PASS, **env):
        p = subprocess.run(["bash", os.path.join(self.root, "ci", "check", "sandbox_at_commit.sh")], capture_output=True,
                           text=True, env=dict(os.environ, SAYS=says, PYTHONDONTWRITEBYTECODE="1", **env))
        return p.returncode, p.stdout, p.stderr

    def refused(self, why, *args, **env):
        rc, out, err = self.run_it(*args, **env)
        self.assertEqual(rc, 1, out)
        self.assertNotIn("SANDBOX PASS", out)
        self.assertIn(why, err)

    def test_pass_names_the_full_commit_and_tree(self):
        rc, out, err = self.run_it()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[-1],
                         f"SANDBOX PASS at {self.git('rev-parse', 'HEAD')}, tree {self.git('rev-parse', 'HEAD^{tree}')}")

    def test_a_check_that_did_not_pass(self):
        self.refused("could not run here either", SKIP)            # check.py's own verdict line says PASS, exit 0
        self.refused("the check failed", "FAIL sandbox        0.1s", RC="1")
        self.refused("the check failed", PASS, RC="1")
        self.refused("no result of the sandbox check", "")
        self.refused("no result of the sandbox check", "PASS repro        0.1s")

    def test_a_tree_that_is_not_clean(self):
        self.write("new", "")
        self.refused("not clean")
        self.git("config", "status.showUntrackedFiles", "no")      # the user's setting does not hide it
        self.refused("not clean")
        self.git("add", "new")
        self.refused("not clean")
        self.git("commit", "-q", "-m", "two")
        self.assertEqual(self.run_it()[0], 0)
        self.write("file", "two\n")
        self.refused("not clean")

    def test_files_that_change_while_it_runs(self):
        self.refused("changed while the check ran", PASS, TOUCH=os.path.join(self.root, "late"))

    def test_no_repository(self):
        shutil.rmtree(os.path.join(self.root, ".git"))
        self.refused("git cannot read", GIT_CEILING_DIRECTORIES=os.path.dirname(self.root))


if __name__ == "__main__":
    unittest.main()
