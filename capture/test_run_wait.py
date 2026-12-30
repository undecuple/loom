"""run.sh's wait for Xvfb, with a stand-in Xvfb: a slow start passes, a hang and an early exit fail by name.
Run: python3 -m unittest discover -s capture"""
import contextlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

RUN = Path(__file__).resolve().parent/"run.sh"
BASH = shutil.which("bash")
# The stand-in writes its PID, then after DELAY seconds the display number to fd 3, as -displayfd does, and stays alive
# until it is stopped. DELAY "never" writes nothing; "exit" ends at once without a display.
FAKE = """#!%s
echo $$ > "$FAKE_XVFB_PID"
case $FAKE_XVFB_DELAY in
  exit) exit 1 ;;
  never) ;;
  *) sleep "$FAKE_XVFB_DELAY"; echo 99 >&3 ;;
esac
exec sleep 600
"""


@unittest.skipUnless(BASH, "needs bash")
class XvfbWait(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        fake = self.folder/"Xvfb"
        fake.write_text(FAKE % BASH)
        fake.chmod(0o755)
        self.pid_file = self.folder/"xvfb.pid"

    def run_sh(self, delay, *options, limit=60):
        env = dict(os.environ, PATH="%s:%s" % (self.folder, os.environ.get("PATH", "")),
                   FAKE_XVFB_DELAY=delay, FAKE_XVFB_PID=str(self.pid_file))
        start = time.monotonic()
        try:
            result = subprocess.run([BASH, str(RUN), "--gpu", *options, "--", BASH, "-c", 'echo "display=$DISPLAY"'],
                                    env=env, text=True, capture_output=True, timeout=limit)
        except subprocess.TimeoutExpired:
            # run.sh was killed without its cleanup: stop the stand-in it started, by the PID that stand-in wrote.
            with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError):
                os.kill(int(self.pid_file.read_text()), 9)
            self.fail("capture/run.sh was still waiting for Xvfb after %d s; it must give up by itself" % limit)
        return result, time.monotonic() - start

    def assert_stopped(self):
        """The stand-in Xvfb run.sh started is gone after it returns."""
        pid = int(self.pid_file.read_text())
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(pid, 9)
        self.fail("run.sh left its Xvfb (PID %d) running" % pid)

    def test_slow_start_waits_while_xvfb_lives(self):
        # 11 s is past the old fixed 10 s wait: a busy machine's slow Xvfb is waited for, and the wait is reported.
        result, _ = self.run_sh("11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("display=:99", result.stdout)
        self.assertRegex(result.stderr, r"capture/run\.sh: Xvfb opened display :99 after \d+\.\d s")
        self.assert_stopped()

    def test_hung_xvfb_fails_by_name(self):
        result, took = self.run_sh("never", "--xvfb-wait", "2", limit=30)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("capture/run.sh: Xvfb is running but opened no display within 2 s", result.stderr)
        self.assertNotIn("display=", result.stdout)
        self.assertLess(took, 30)
        self.assert_stopped()

    def test_xvfb_that_exits_fails_at_once_by_name(self):
        result, took = self.run_sh("exit")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("capture/run.sh: Xvfb exited before it opened a display", result.stderr)
        self.assertLess(took, 30)

    def test_bad_wait_is_refused(self):
        result, _ = self.run_sh("1", "--xvfb-wait", "soon")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--xvfb-wait must be a whole number of seconds", result.stderr)


if __name__ == "__main__":
    unittest.main()
