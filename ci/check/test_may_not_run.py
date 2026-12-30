"""may_not_run.sh: only a check that says it cannot run becomes "NOT RUN"; every failure stays a failure."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


class MayNotRun(unittest.TestCase):
    def run_it(self, script, name="box"):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out")
            p = subprocess.run(["bash", os.path.join(HERE, "may_not_run.sh"), out, name, script], cwd=d,
                               capture_output=True, text=True)
            said = None
            if os.path.exists(out):
                with open(out) as f:
                    said = f.read()
            return p.returncode, said, p.stdout

    def test_pass_and_not_run(self):
        self.assertEqual(self.run_it("echo fine\ntrue"), (0, None, "fine\n"))
        rc, said, log = self.run_it('echo "box: no namespaces here; skipped"; exit 77')
        self.assertEqual((rc, said), (0, "NOT RUN: no namespaces here\n"))
        self.assertIn("skipped", log)                              # the log still shows it

    def test_failures_stay_failures(self):
        said = 'echo "box: no namespaces here; skipped"; '
        for why, script in {
            "exit 1 that prints the line": said + "exit 1",
            "a status near 77": said + "exit 78",
            "77 without a reason": "exit 77",
            "77 with another line": "echo box: tool crashed; exit 77",
            "77 with an empty reason": 'echo "box: ; skipped"; exit 77',
            "77 under another check's name": 'echo "other: no namespaces; skipped"; exit 77',
            "77 after a check has failed": "echo FAIL first check; " + said + "exit 77",
            "77 after its own other output": "echo box: 3 checks, 1 failure; " + said + "exit 77",
            "a tool's own 77 half way": "echo ok 1\nbash -c 'exit 77'\necho ok 2",
            "killed": "kill -9 $$",
        }.items():
            with self.subTest(why):
                rc, out, _ = self.run_it(script)
                self.assertNotEqual(rc, 0)
                self.assertIsNone(out, "a failure must not leave an output")

    def test_the_script_stops_at_its_first_error(self):
        for script in ("echo one\nfalse\necho two", "echo one\nfalse | cat\necho two", "echo one\necho $unset\necho two"):
            with self.subTest(script):
                rc, out, log = self.run_it(script)
                self.assertNotEqual(rc, 0)
                self.assertEqual((out, log.splitlines()[0]), (None, "one"))
                self.assertNotIn("two", log)

    def test_the_sandbox_check_skips_only_when_the_kernel_says_no(self):
        script = os.path.join(ROOT, "sandbox", "test", "run_test.sh")
        no_box = '[ "$1" = --version ]'                              # starts, but makes no sandbox
        for why, bwrap, python, want in (
            ("the kernel says no", no_box, "echo no", 77),
            ("bwrap is missing", None, "echo no", 1),
            ("bwrap does not start", "exit 127", "echo no", 1),
            ("namespaces work, bwrap does not", no_box, "echo yes", 1),
            ("the question fails", no_box, "exit 1", 1),
            ("no answer", no_box, "true", 1),
        ):
            with self.subTest(why), tempfile.TemporaryDirectory() as d:
                for tool in ("bash", "dirname", "mktemp", "mkdir", "chmod"):
                    os.symlink(shutil.which(tool), os.path.join(d, tool))
                for name, text in (("bwrap", bwrap), ("python3", python), ("rm", "true")):
                    if text is not None:
                        with open(os.path.join(d, name), "w") as f:
                            f.write(f"#!{shutil.which('bash')}\n{text}\n")
                        os.chmod(os.path.join(d, name), 0o755)
                p = subprocess.run([shutil.which("bash"), script], env={"PATH": d, "TMPDIR": d}, capture_output=True,
                                   text=True)
                self.assertEqual(p.returncode, want, p.stderr)
                self.assertEqual(p.stdout == "sandbox: user namespaces unavailable here; skipped\n", want == 77, p.stdout)
                self.assertEqual("FAIL" in p.stderr, want == 1)

    def test_the_flake_lets_only_sandbox_not_run(self):
        with open(os.path.join(ROOT, "nix", "flake.nix")) as f:
            flake = f.read()
        self.assertEqual(re.findall(r"mayNotRun = \[(.*?)\];", flake), [' "sandbox" '])
        with open(os.path.join(ROOT, "ci", "runner", "result.py")) as f:
            self.assertIn('MAY_NOT_RUN = {"sandbox"}', f.read())


if __name__ == "__main__":
    unittest.main()
