#!/usr/bin/env python3
"""Tests for exec_spu_fesd.py's runner, without a compiler: synthetic program output (made from the golden table) is
parsed and judged, and malformed output, a SKIP on x86 or from only some builds, a compiler that hangs and a $CC with
arguments are each handled with "SPUFESD FAIL" and exit 1, never an exception. A KeyboardInterrupt while waiting, a
SIGTERM or SIGHUP to the runner, and a process that outlives SIGKILL each stop or report the command's process group
without leaving a process running or waiting without a limit. The real build and run is the flake's spu_fesd_daz
check."""
import io
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import exec_spu_fesd as m  # noqa: E402

OFF, ON = 0x1F80, 0x1FC0


def output(daz=True, lanes=lambda x0, x2: (x0, x2), start=OFF, drop=None, extra=()):
    """The program's output as the golden table says it should be. daz=False: the DAZ-on run left DAZ clear.
    lanes: which inputs the two doublewords really came from (a helper fault reads the wrong words)."""
    n = len(m.INPUTS)
    lines = [f"start {start:08x}"]
    for k, x0 in enumerate(m.INPUTS):
        x2 = m.INPUTS[(k + 1) % n]
        a, b = lanes(x0, x2)
        on = (lambda x: m.GOLDEN[x][1]) if daz else (lambda x: m.GOLDEN[x][0])
        lines.append(f"row {x0:08x} {x2:08x} {m.GOLDEN[a][0]:016x} {m.GOLDEN[b][0]:016x} {on(a):016x} {on(b):016x} "
                     f"{OFF:08x} {ON:08x} {OFF:08x} {(ON if daz else OFF):08x}")
    if drop is not None:
        del lines[drop]
    return "\n".join(list(lines) + list(extra)) + "\n"


def good_set(**over):
    outs = {"real": output(), "daz": output(daz=False), "word0": output(lanes=lambda a, b: (a, a)),
            "swap": output(lanes=lambda a, b: (b, a))}
    outs.update(over)
    return outs


class Evaluate(unittest.TestCase):
    def judge(self, outputs, machine="x86_64", table=False):
        lines, rc = m.evaluate(outputs, machine, table)
        return lines, rc

    def test_the_golden_output_passes(self):
        lines, rc = self.judge(good_set())
        self.assertEqual(rc, 0, lines)
        self.assertTrue(lines[-1].startswith("SPUFESD PASS"), lines)

    def test_each_doubleword_is_checked_against_its_own_input(self):
        for name, lanes in (("word 0 for both", lambda a, b: (a, a)), ("swapped", lambda a, b: (b, a)),
                            ("word 2 for both", lambda a, b: (b, b))):
            lines, rc = self.judge(good_set(real=output(lanes=lanes)))
            self.assertEqual(rc, 1, name)
            self.assertTrue(any(ln.startswith("SPUFESD FAIL") for ln in lines), name)

    def test_helper_plants_must_be_caught(self):
        # A plant run that matches the golden table means the plant did not take: the check fails.
        for plant in ("word0", "swap", "daz"):
            lines, rc = self.judge(good_set(**{plant: output()}))
            self.assertEqual(rc, 1, plant)
        # A planted build that did not run fails the check, and the real build is still judged.
        outs = good_set()
        del outs["word0"]
        lines, rc = m.evaluate(outs, "x86_64", False, ["the planted build word0 did not run: test"])
        self.assertEqual(rc, 1)
        self.assertIn("SPUFESD FAIL the planted build word0 did not run: test", lines)
        outs["real"] = output(lanes=lambda a, b: (a, a))
        lines, rc = m.evaluate(outs, "x86_64", False, ["the planted build word0 did not run: test"])
        self.assertTrue(any("in word 2" in ln for ln in lines), lines)

    def test_malformed_output_fails_cleanly(self):
        cases = {
            "empty line": output(extra=[""]),
            "field count": output().replace("row ", "row 0 ", 1),
            "non-hex field": output().replace("start 00001f80", "start 00001g80"),
            "short hex field": output().replace("start 00001f80", "start 1f80"),
            "unknown line": output(extra=["note hello"]),
            "no start line": output(drop=0),
            "two start lines": output(extra=["start 00001f80"]),
            "a missing row": output(drop=3),
            "no output": "",
        }
        for name, text in cases.items():
            for table in (False, True):
                lines, rc = self.judge(good_set(real=text), table=table)
                self.assertEqual(rc, 1, name)
                self.assertTrue(lines[-1].startswith("SPUFESD FAIL"), (name, lines))

    def test_skip_needs_a_machine_that_is_not_x86_and_every_build(self):
        skip = "SKIP MXCSR's DAZ and FTZ bits are x86 only\n"
        all_skip = {name: skip for name in m.BUILDS}
        lines, rc = self.judge(all_skip, machine="aarch64")
        self.assertEqual((rc, lines[-1].split()[:2]), (0, ["SPUFESD", "SKIP"]))
        lines, rc = self.judge(all_skip, machine="x86_64")
        self.assertEqual(rc, 1)
        lines, rc = self.judge(good_set(daz=skip), machine="aarch64")
        self.assertEqual(rc, 1)  # SKIP from one build only
        lines, rc = self.judge(good_set(), machine="aarch64")
        self.assertEqual(rc, 1)  # rows on a machine where the program should have skipped


class Runner(unittest.TestCase):
    def test_cc_may_carry_a_launcher(self):
        self.assertEqual(m.compiler({"CC": "ccache clang"}), ["ccache", "clang"])
        self.assertEqual(m.compiler({}), ["clang"])
        self.assertEqual(m.compiler({"CC": ""}), ["clang"])

    def test_an_unbalanced_quote_in_cc_fails_cleanly(self):
        with self.assertRaises(m.Bad) as cm:
            m.compiler({"CC": 'clang "x'})
        self.assertTrue(str(cm.exception).startswith("bad CC: "), str(cm.exception))
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"CC": 'clang "x'}), redirect_stdout(buf):
            rc = m.main([])
        self.assertEqual(rc, 1)
        self.assertIn("SPUFESD FAIL bad CC: ", buf.getvalue())

    @unittest.skipIf(os.name == "nt", "process groups: POSIX only (Windows kills the launcher alone)")
    def test_a_launcher_that_hangs_is_stopped_with_its_children(self):
        # A fake compiler launcher: --version answers; a compile starts a long-sleeping child, records both PIDs and
        # never returns. The check must fail within its time limit and leave neither process running.
        with tempfile.TemporaryDirectory(prefix="loom-spufesd-test.") as tmp:
            launcher, pids = os.path.join(tmp, "launcher.py"), os.path.join(tmp, "pids")
            with open(launcher, "w", encoding="utf-8") as f:
                f.write(LAUNCHER)
            cc = " ".join(shlex.quote(a) for a in (sys.executable, "-I", "-B", launcher, pids))
            buf = io.StringIO()
            started = time.monotonic()
            try:
                # 10 s against a 300 s hang: room for the --version call and the launcher's start on a loaded machine.
                with mock.patch.dict(os.environ, {"CC": cc}), mock.patch.object(m, "BUILD_TIMEOUT", 10), \
                        redirect_stdout(buf):
                    rc = m.main([])
                took = time.monotonic() - started
                self.assertEqual(rc, 1, buf.getvalue())
                self.assertIn("SPUFESD CC fake cc 1.0", buf.getvalue())
                self.assertIn("SPUFESD FAIL", buf.getvalue())
                self.assertLess(took, 60, buf.getvalue())
                recorded = read_pids(pids)
                self.assertEqual(len(recorded), 2, "the launcher did not record its PIDs within the build limit")
                for pid in recorded:
                    self.assertTrue(gone(pid), f"process {pid} still runs")
            finally:
                kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_an_interrupt_stops_the_running_group(self):
        # KeyboardInterrupt raised while run_bounded waits: the command and its child must be stopped, not left
        # running in their own session (where the terminal's SIGINT and SIGHUP no longer reach them).
        with tempfile.TemporaryDirectory(prefix="loom-spufesd-test.") as tmp:
            launcher, pids = os.path.join(tmp, "launcher.py"), os.path.join(tmp, "pids")
            with open(launcher, "w", encoding="utf-8") as f:
                f.write(LAUNCHER)

            def interrupt(signum, frame):
                if len(read_pids(pids)) == 2:
                    raise KeyboardInterrupt
                signal.setitimer(signal.ITIMER_REAL, 0.2)  # not started yet: look again shortly

            old = signal.signal(signal.SIGALRM, interrupt)
            try:
                signal.setitimer(signal.ITIMER_REAL, 0.5)
                with self.assertRaises(KeyboardInterrupt):
                    m.run_bounded([sys.executable, "-I", "-B", launcher, pids], 120, "test")
                signal.setitimer(signal.ITIMER_REAL, 0)
                recorded = read_pids(pids)
                self.assertEqual(len(recorded), 2)
                for pid in recorded:
                    self.assertTrue(gone(pid), f"process {pid} still runs")
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, old)
                kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_sigterm_or_sighup_to_the_runner_stops_the_build(self):
        # The runner as its own process, its compile hanging in a fake launcher: SIGTERM or SIGHUP to the runner
        # must stop the launcher's group, print SPUFESD FAIL and exit non-zero.
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name), tempfile.TemporaryDirectory(prefix="loom-spufesd-test.") as tmp:
                launcher, pids = os.path.join(tmp, "launcher.py"), os.path.join(tmp, "pids")
                with open(launcher, "w", encoding="utf-8") as f:
                    f.write(LAUNCHER)
                cc = " ".join(shlex.quote(a) for a in (sys.executable, "-I", "-B", launcher, pids))
                env = dict(os.environ, CC=cc)
                runner = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(HERE, "exec_spu_fesd.py")],
                                          env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                try:
                    end = time.monotonic() + 60
                    while len(read_pids(pids)) != 2 and time.monotonic() < end and runner.poll() is None:
                        time.sleep(0.1)
                    self.assertEqual(len(read_pids(pids)), 2, "the fake launcher did not start")
                    runner.send_signal(sig)
                    out, _ = runner.communicate(timeout=30)
                    self.assertNotEqual(runner.returncode, 0, out)
                    self.assertIn("SPUFESD FAIL", out)
                    for pid in read_pids(pids):
                        self.assertTrue(gone(pid), f"process {pid} still runs after {sig.name}")
                finally:
                    if runner.poll() is None:
                        runner.kill()  # by its own PID
                        runner.wait(timeout=10)
                    if runner.stdout:
                        runner.stdout.close()
                    kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_second_sigterm_during_the_stop_still_ends_a_stubborn_build(self):
        # The fake launcher ignores SIGTERM (it only notes it), so the runner is waiting to send KILL when the second
        # SIGTERM comes.
        with tempfile.TemporaryDirectory(prefix="loom-spufesd-test.") as tmp:
            launcher, pids = os.path.join(tmp, "launcher.py"), os.path.join(tmp, "pids")
            with open(launcher, "w", encoding="utf-8") as f:
                f.write("import signal\nsignal.signal(signal.SIGTERM, lambda *a: open(sys.argv[1] + '.term', 'w')"
                        ".close())\n" + LAUNCHER)
            cc = " ".join(shlex.quote(a) for a in (sys.executable, "-I", "-B", launcher, pids))
            runner = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(HERE, "exec_spu_fesd.py")],
                                      env=dict(os.environ, CC=cc), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True)
            try:
                for path in (pids, pids + ".term"):
                    end = time.monotonic() + 60
                    while not os.path.exists(path) and time.monotonic() < end and runner.poll() is None:
                        time.sleep(0.02)
                    self.assertTrue(os.path.exists(path), path)
                    runner.send_signal(signal.SIGTERM)
                out, _ = runner.communicate(timeout=30)
                self.assertEqual(runner.returncode, 1, out)
                self.assertIn("SPUFESD FAIL stopped by SIGTERM", out)
                self.assertEqual(len(read_pids(pids)), 2)
                for pid in read_pids(pids):
                    self.assertTrue(gone(pid), f"process {pid} still runs after the second SIGTERM")
            finally:
                if runner.poll() is None:
                    runner.kill()  # by its own PID
                    runner.wait(timeout=10)
                if runner.stdout:
                    runner.stdout.close()
                kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_signal_right_after_the_start_stops_the_child(self):
        # The signal comes the moment the child exists, before anything has been waited for.
        real = subprocess.Popen
        for sig, handler, raised in ((signal.SIGINT, signal.default_int_handler, KeyboardInterrupt),
                                     (signal.SIGTERM, m.on_signal, m.Stopped),
                                     (signal.SIGHUP, m.on_signal, m.Stopped)):
            started = []

            def start(*args, **kw):
                started.append(real(*args, **kw))
                os.kill(os.getpid(), sig)
                return started[-1]

            old = signal.signal(sig, handler)
            try:
                with self.subTest(sig=sig.name):
                    with mock.patch.object(subprocess, "Popen", start), self.assertRaises(raised):
                        m.run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(300)"], 120, "test")
                    self.assertTrue(gone(started[0].pid), "the child still runs")
                    self.assertIs(signal.getsignal(sig), handler)
            finally:
                signal.signal(sig, old)
                for p in started:
                    if p.poll() is None:
                        p.kill()  # by its own PID
                        p.wait(timeout=10)
                    m.close_pipes(p)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_child_that_survives_sigkill_is_named_also_after_a_second_signal(self):
        # As the next test, with a SIGTERM during each of the two waits of the stop: the error still names the child.
        procs, real_wait = [], subprocess.Popen.wait

        def never_exits(self, timeout=None):
            procs.append(self)
            os.kill(os.getpid(), signal.SIGTERM)
            raise subprocess.TimeoutExpired(self.args, timeout)

        old = signal.signal(signal.SIGTERM, m.on_signal)
        try:
            with mock.patch.object(subprocess.Popen, "wait", never_exits):
                with self.assertRaises(m.Bad) as cm:
                    m.run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(300)"], 1, "test")
            self.assertEqual(str(cm.exception), f"child {procs[0].pid} did not exit after SIGKILL")
            self.assertEqual(len(procs), 2)
        finally:
            signal.signal(signal.SIGTERM, old)
            for p in {id(p): p for p in procs}.values():
                if p.returncode is None:
                    p.kill()  # by its own PID; already dead after the group's SIGKILL
                    real_wait(p, timeout=10)

    def test_no_further_build_after_a_child_that_survives_sigkill(self):
        built = []

        def build(tmp, name, cc, machine):
            built.append(name)
            if name != "real":
                raise getattr(m, "Stuck", m.Bad)("child 1 did not exit after SIGKILL")
            return name

        out = io.StringIO()
        with mock.patch.object(m, "cc_version", return_value="test"), mock.patch.object(m, "build", build), \
                mock.patch.object(m, "run", return_value=""), redirect_stdout(out):
            self.assertEqual(m.main([]), 1)
        self.assertEqual(built, ["real", "daz"])
        self.assertEqual(out.getvalue().splitlines()[1:], ["SPUFESD FAIL child 1 did not exit after SIGKILL"])

    @unittest.skipIf(os.name == "nt", "process groups: POSIX only")
    def test_a_leader_that_survives_sigkill_is_reported_without_an_unbounded_wait(self):
        # Stands in for a process stuck in uninterruptible sleep: every bounded wait times out. run_bounded must
        # report it and return, never wait without a limit. The real process does die; the test reaps it after.
        procs, real_wait = [], subprocess.Popen.wait

        def never_exits(self, timeout=None):
            procs.append(self)
            if timeout is None:
                raise AssertionError("an unbounded wait")
            raise subprocess.TimeoutExpired(self.args, timeout)

        started = time.monotonic()
        try:
            with mock.patch.object(subprocess.Popen, "wait", never_exits):
                with self.assertRaises(m.Bad) as cm:
                    m.run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(300)"], 1, "test")
            self.assertLess(time.monotonic() - started, 30)
            pid = procs[0].pid
            self.assertEqual(str(cm.exception), f"child {pid} did not exit after SIGKILL")
        finally:
            for p in {id(p): p for p in procs}.values():
                if p.returncode is None:
                    p.kill()  # by its own PID; already dead after the group's SIGKILL
                    real_wait(p, timeout=10)


LAUNCHER = """import os, subprocess, sys, time
if "--version" in sys.argv:
    print("fake cc 1.0")
    sys.exit(0)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
with open(sys.argv[1] + ".part", "w") as f:
    f.write(f"{os.getpid()} {child.pid}\\n")
os.replace(sys.argv[1] + ".part", sys.argv[1])
time.sleep(300)
"""


def read_pids(path):
    """The PIDs the fake launcher recorded (written whole, by rename), or [] before it has."""
    try:
        with open(path, encoding="utf-8") as f:
            return [int(x) for x in f.read().split()]
    except FileNotFoundError:
        return []


def kill_left(path):
    """Stops, by its own PID, whatever the fake launcher recorded and is still running (only processes the test
    started)."""
    for pid in read_pids(path):
        if not gone(pid, wait=0):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def gone(pid, wait=5.0):
    """True once no process PID exists, or only as a zombie its new parent will reap (seen in /proc where it exists)."""
    end = time.monotonic() + wait
    while True:
        if os.path.isdir("/proc"):
            try:
                with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
                    if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                        return True
            except FileNotFoundError:
                return True
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
