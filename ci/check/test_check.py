"""ci/check without Nix: its list of checks matches nix/flake.nix, and the runner copies, isolates and reports."""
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
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import check  # noqa: E402

FLAKE = os.path.join(ROOT, "nix", "flake.nix")


def flake_checks(text):
    """{name: [command lines]} for the flake's `tests` runCommand and every godotCheck, with ${root} as
    "$LOOM_SOURCE" (check.py's untouched copy)."""
    out = {}
    body = re.search(r"tests = pkgs\.runCommand.*?''(.*?)'';", text, re.S).group(1)
    lines = [ln.strip() for ln in body.splitlines()]
    out["tests"] = [ln.replace("${root}", '"$LOOM_SOURCE"') for ln in lines if ln.startswith("python3")]
    for m in re.finditer(r'^\s*(\w+) = godotCheck "(\w+)" (?:"([^"]*)"|\'\'(.*?)\'\');', text, re.S | re.M):
        attr, name, one, many = m.groups()
        assert attr == name, f"godotCheck {name} is bound to {attr}"
        script = one if one is not None else many
        out[name] = [ln.strip() for ln in script.splitlines() if ln.strip()]
    return out


class Drift(unittest.TestCase):
    def test_checks_match_the_flake(self):
        with open(FLAKE) as f:
            want = flake_checks(f.read())
        have = {c["name"]: c["run"] for c in check.load()["checks"]}
        self.assertIn("tests", want)
        self.assertGreater(len(want), 5)
        self.assertEqual(sorted(have), sorted(want), "checks.json and nix/flake.nix name different checks")
        for name in want:
            self.assertEqual(have[name], want[name], f"check {name}: checks.json runs other commands than the flake")

    def test_drift_is_caught(self):
        with open(FLAKE) as f:
            text = f.read()
        planted = text.replace('lzma = godotCheck "lzma"', 'lzma2 = godotCheck "lzma2"')
        self.assertNotEqual(sorted(flake_checks(planted)), sorted(c["name"] for c in check.load()["checks"]))
        planted = text.replace("discover -s lift/spu", "discover -s lift")
        self.assertNotEqual(flake_checks(planted)["tests"], check.load()["checks"][0]["run"])

    def test_every_check_names_its_tools(self):
        data = check.load()
        for c in data["checks"]:
            self.assertTrue(c["about"], c["name"])
            joined = " ".join(c["run"])
            if "run_test.sh" in joined or "godot" in joined:
                self.assertTrue(c.get("tools") or c["name"] == "tests", c["name"])


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-check-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_copy_takes_tracked_and_new_files_but_not_ignored_ones(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "a"))
        git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", repo], check=True)
        for name, data in (("a/kept.txt", "k"), (".gitignore", "local/\n"), ("new.txt", "n"), ("local/big", "x")):
            os.makedirs(os.path.dirname(os.path.join(repo, name)), exist_ok=True)
            with open(os.path.join(repo, name), "w") as f:
                f.write(data)
        subprocess.run(git + ["add", "a/kept.txt", ".gitignore"], check=True)
        subprocess.run(git + ["commit", "-qm", "t"], check=True)
        dest = os.path.join(self.tmp, "copy")
        os.makedirs(dest)
        check.tracked_copy(dest, repo)
        got = sorted(os.path.relpath(os.path.join(d, n), dest) for d, _, ns in os.walk(dest) for n in ns)
        self.assertEqual(got, [".gitignore", "a/kept.txt", "new.txt"])

    def test_copy_without_git(self):
        # A tree that isn't a git checkout (an unpacked archive, the Nix build sandbox) is copied whole, but .git.
        src = os.path.join(self.tmp, "plain")
        os.makedirs(os.path.join(src, "a"))
        with open(os.path.join(src, "a", "f.txt"), "w") as f:
            f.write("x")
        dest = os.path.join(self.tmp, "copy")
        os.makedirs(dest)
        check.tracked_copy(dest, src)
        self.assertTrue(os.path.isfile(os.path.join(dest, "a", "f.txt")))
        # The work folder inside the tree (TMPDIR inside it, as in the Nix build sandbox) is not copied into itself.
        work = os.path.join(src, "tmp", "loom-check-x")
        os.makedirs(os.path.join(work, "src"))
        check.tracked_copy(os.path.join(work, "src"), src)
        self.assertTrue(os.path.isfile(os.path.join(work, "src", "a", "f.txt")))
        self.assertFalse(os.path.exists(os.path.join(work, "src", "tmp", "loom-check-x")))

    def test_verdicts_and_isolation(self):
        tools = {"base": ["bash"]}
        ok = {"name": "ok", "run": ['test "$HOME" != "$0"', 'case "$HOME" in */loom-check-ok-*/home) ;; *) exit 1;; esac',
                                    "test -f ci/check/check.py", 'test "$PYTHONDONTWRITEBYTECODE" = 1',
                                    'test -f "$LOOM_SOURCE/ci/check/check.py"', 'test "$LOOM_SOURCE" != "$PWD"']}
        self.assertEqual(check.run_check(ok, tools)[0], "PASS")
        self.assertEqual(check.run_check({"name": "skip", "run": ["exit 77"]}, tools)[0], "SKIP")
        verdict, _, log = check.run_check({"name": "bad", "run": ["echo boom", "false", "echo never"]}, tools)
        self.assertEqual(verdict, "FAIL")
        with open(log) as f:
            self.assertEqual(f.read(), "boom\n")
        shutil.rmtree(os.path.dirname(log))

    def test_missing_helpers_fail_before_running(self):
        c = {"name": "needs", "tools": ["loom-no-such-tool"], "env": ["LOOM_NO_SUCH_VAR"], "run": ["touch /never"]}
        os.environ.pop("LOOM_NO_SUCH_VAR", None)
        verdict, secs, why = check.run_check(c, {"base": []})
        self.assertEqual((verdict, secs), ("FAIL", 0.0))
        self.assertIn("loom-no-such-tool", why)
        self.assertIn("$LOOM_NO_SUCH_VAR", why)

    def test_cli(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(check.main(["--list"]), 0)
        self.assertIn("sample", buf.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(check.main(["no-such-check"]), 2)


if __name__ == "__main__":
    unittest.main()
