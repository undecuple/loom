"""repin.py on two synthetic "Loom" folders whose fake gate scripts print, write and exit differently."""
import contextlib
import ctypes
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import repin  # noqa: E402

LINUX = sys.platform.startswith("linux") and os.path.isdir("/proc/self/task")

# A fake gate: reads its behaviour from the Loom folder's gate.json, writes a result and exits.
GATE = """import json, os, signal, subprocess, sys, time
loom = os.environ["LOOM_ROOT"] if os.environ.get("GATE_FROM_ENV") else sys.argv[1]
with open(os.path.join(loom, "gate.json")) as f:
    cfg = json.load(f)
def note(path, pid):
    with open(path + ".tmp", "w") as f:
        f.write(str(pid))
    os.replace(path + ".tmp", path)
if cfg.get("pidfile"):
    note(cfg["pidfile"], os.getpid())
if cfg.get("fork"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    note(cfg["fork"], child.pid)
if cfg.get("escape"):        # a descendant in a session of its own, left running when the gate exits
    subprocess.Popen([sys.executable, "-c", "import os, sys, time; os.setsid(); p = sys.argv[1]; "
                      "open(p + '.tmp', 'w').write(str(os.getpid())); os.replace(p + '.tmp', p); time.sleep(120)",
                      cfg["escape"]])
    end = time.monotonic() + 20
    while not os.path.exists(cfg["escape"]) and time.monotonic() < end:
        time.sleep(0.02)
if cfg.get("trap_term"):     # a gate that cleans up on SIGTERM (and, unless told to exit, keeps running)
    def on_term(signum, frame):
        open(cfg["trap_term"]["marker"], "w").close()
        if cfg["trap_term"].get("exit"):
            sys.exit(0)
    signal.signal(signal.SIGTERM, on_term)
if cfg.get("kill_helper"):   # a gate that ends a helper of its own with SIGTERM, as `timeout` does
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    time.sleep(0.2)
    helper.terminate()
    helper.wait()
if cfg.get("sleep"):
    end = time.monotonic() + cfg["sleep"]
    while time.monotonic() < end:
        time.sleep(0.05)
if cfg.get("crash"):
    os.kill(os.getpid(), signal.SIGSEGV)
print("a line with a name the report must not carry: secret_function_name")
if cfg.get("say"):
    print(cfg["say"])
if cfg.get("say_err"):
    print(cfg["say_err"], file=sys.stderr)
if cfg.get("fifo"):
    os.mkfifo(sys.argv[2])
if "result" in cfg:
    old = os.stat(sys.argv[2]) if os.path.exists(sys.argv[2]) else None
    with open(sys.argv[2], "w") as f:
        json.dump(cfg["result"], f)
    if cfg.get("keep_time") and old:       # a filesystem with coarse timestamps: the time doesn't move
        os.utime(sys.argv[2], ns=(old.st_atime_ns, old.st_mtime_ns))
sys.exit(cfg.get("exit", 0))
"""

OK = {"schema": "x/1", "counts": {"gap fixup:direct": 0, "mid": 7}, "gate": {"failures": []}, "name": "secret"}


def gate_cfg(fixup=0, mid=7, rc=0, failures=(), **extra):
    result = json.loads(json.dumps(OK))
    result["counts"].update({"gap fixup:direct": fixup, "mid": mid})
    result["gate"]["failures"] = list(failures)
    return dict({"result": result, "exit": rc}, **extra)


class Repin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.port = os.path.join(self.root, "port")
        os.makedirs(os.path.join(self.port, "local"))
        self.config = os.path.join(self.port, "repin.json")
        self.write_config([{"name": "lift gate", "argv": [sys.executable, "-I", "{loom}/gate.py", "{loom}",
                                                          "local/lift.json"], "result": "local/lift.json",
                            "fields": ["counts.gap fixup:direct", "counts.mid", "gate.failures"]}])
        self.current = self.loom("loom-current", gate_cfg())
        self.candidate = self.loom("loom-next", gate_cfg())

    def write_config(self, gates):
        with open(self.config, "w") as f:
            json.dump({"schema": "loom.repin-config/1", "gates": gates}, f)

    def loom(self, name, cfg):
        d = os.path.join(self.root, name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "gate.py"), "w") as f:
            f.write(GATE)
        with open(os.path.join(d, "gate.json"), "w") as f:
            json.dump(cfg, f)
        return d

    def run_repin(self, *extra, candidates=None):
        argv = ["--config", self.config, "--current", self.current]
        for c in candidates or [self.candidate]:
            argv += ["--candidate", c]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = repin.main(argv + list(extra))
        return rc, out.getvalue()

    def test_unchanged_port(self):
        report = os.path.join(self.root, "report.json")
        rc, out = self.run_repin("--json", report)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.strip(), "REPIN NO CHANGES 1 gate runs")
        with open(report) as f:
            doc = json.load(f)
        self.assertEqual((doc["schema"], doc["changed"], doc["failed"]), ("loom.repin-report/1", 0, 0))
        self.assertEqual(doc["candidates"][0]["label"], "loom-next")

    def test_gate_flips_ok_to_fail(self):
        self.loom("loom-next", gate_cfg(fixup=25, rc=1, failures=["gap fixup:direct: 25 > max 0"]))
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: OK -> FAIL (counts.gap fixup:direct 0 -> 25, gate.failures 0 -> 1)", out)
        self.assertEqual(out.splitlines()[-1], "REPIN CHANGED 1 of 1 gate runs")

    def test_count_moves_with_the_same_verdict(self):
        self.loom("loom-next", gate_cfg(mid=9))
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: OK (counts.mid 7 -> 9)", out)

    def test_crashing_gate_is_reported(self):
        self.loom("loom-next", gate_cfg(crash=True))
        report = os.path.join(self.root, "report.json")
        rc, out = self.run_repin("--json", report)
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: OK -> CRASH (signal 11) FAILED (candidate: killed by signal 11)", out)
        self.assertEqual(out.splitlines()[-1], "REPIN FAILED 1 of 1 gate runs")
        with open(report) as f:
            self.assertEqual(json.load(f)["failed"], 1)

    def test_timeout_and_a_missing_result_are_failures(self):
        self.loom("loom-next", gate_cfg(sleep=5))
        rc, out = self.run_repin("--timeout", "0.5")
        self.assertEqual(rc, 1, out)
        self.assertIn("TIMEOUT FAILED (candidate: timed out after 0.5 s; its processes were stopped)", out)
        self.loom("loom-next", {"exit": 0})            # writes no result: the current run's file must not count
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("candidate: did not rewrite its result", out)
        with open(os.path.join(self.port, "local", "lift.json")) as f:        # the old result is put back
            self.assertEqual(json.load(f)["counts"]["mid"], 7)
        self.assertEqual(os.listdir(os.path.join(self.port, "local")), ["lift.json"])

    def test_strings_and_output_stay_out_of_the_report(self):
        self.loom("loom-next", gate_cfg(mid=9))
        report = os.path.join(self.root, "report.json")
        rc, out = self.run_repin("--json", report)
        with open(report) as f:
            text = f.read()
        for word in ("secret", self.root):
            self.assertNotIn(word, out + text)

    def test_several_candidates(self):
        other = self.loom("loom-other", gate_cfg(fixup=2))
        rc, out = self.run_repin(candidates=[self.candidate, other])
        self.assertEqual(rc, 1, out)
        self.assertIn("candidate 2 (loom-other) lift gate: OK (counts.gap fixup:direct 0 -> 2)", out)
        self.assertNotIn("candidate 1", out)
        self.assertEqual(out.splitlines()[-1], "REPIN CHANGED 1 of 2 gate runs")

    def test_missing_candidate_is_usage(self):
        rc, out = self.run_repin(candidates=[os.path.join(self.root, "nope")])
        self.assertEqual(rc, 2, out)
        self.assertIn("not a folder", out)

    def test_bad_configs_are_usage(self):
        for gates in ([], [{"name": "x", "argv": ["true"]}], [{"name": "x", "argv": "python3 {loom}/g.py"}],
                      [{"argv": ["{loom}"]}], [{"name": "x", "argv": ["{loom}"], "shell": True}]):
            self.write_config(gates)
            rc, out = self.run_repin()
            self.assertEqual(rc, 2, (gates, out))

    def survivor(self, path):
        """The pid a gate's forked child wrote, and a cleanup that stops it if a test finds it alive."""
        with open(path) as f:
            pid = int(f.read())

        def stop():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(stop)
        return pid

    def alive(self, pid):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except FileNotFoundError:
            return False

    def test_timed_out_gate_leaves_no_process(self):
        pidfile = os.path.join(self.root, "child.pid")
        self.loom("loom-next", gate_cfg(fork=pidfile, sleep=60))
        rc, out = self.run_repin("--timeout", "5")
        self.assertFalse(self.alive(self.survivor(pidfile)), "the gate's child outlived the timeout")
        self.assertEqual(rc, 1, out)
        self.assertIn("TIMEOUT FAILED (candidate: timed out after 5 s; its processes were stopped)", out)

    def test_gate_leaving_a_process_behind_fails(self):
        pidfile = os.path.join(self.root, "child.pid")
        self.loom("loom-next", gate_cfg(fork=pidfile))
        rc, out = self.run_repin()
        self.assertFalse(self.alive(self.survivor(pidfile)), "the gate's child outlived the gate")
        self.assertEqual(rc, 1, out)
        self.assertIn("candidate: left processes running after it exited; they were stopped", out)

    def test_key_names_stay_out_of_the_report(self):
        for side, n in (("loom-current", 2), ("loom-next", 3)):
            cfg = gate_cfg()
            cfg["result"]["counts"]["secret_function_name"] = n
            self.loom(side, cfg)
        report = os.path.join(self.root, "report.json")
        rc, out = self.run_repin("--json", report)
        self.assertEqual(rc, 1, out)
        with open(report) as f:
            text = f.read()
        self.assertNotIn("secret_function_name", out + text)
        self.assertRegex(out, r"lift gate: OK \(#[0-9a-f]{12} 2 -> 3\)")
        self.assertIn("counts.mid", text)                               # a field the config lists keeps its name

    def test_failing_on_both_is_not_no_changes(self):
        for side in ("loom-current", "loom-next"):
            self.loom(side, gate_cfg(rc=1, failures=["x"]))
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: FAIL (exit 1) on both, unchanged (failing on both)", out)
        self.assertEqual(out.splitlines()[-1], "REPIN FAILING ON BOTH 1 of 1 gate runs")
        self.loom("loom-next", gate_cfg(rc=1, mid=8, failures=["x"]))
        rc, out = self.run_repin()
        self.assertEqual(out.splitlines()[-1], "REPIN CHANGED 1 of 1 gate runs; failing on both: 1")

    def test_same_summary_still_shows_the_change(self):
        self.loom("loom-current", gate_cfg(rc=1))
        self.loom("loom-next", gate_cfg(rc=2))
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: FAIL (exit 1) -> FAIL (exit 2)", out)
        for before, after, shown in ((0.1, 0.10000001, "0.1 -> 0.10000001"), (1, True, "1 -> true")):
            self.loom("loom-current", gate_cfg(mid=before))
            self.loom("loom-next", gate_cfg(mid=after))
            rc, out = self.run_repin()
            self.assertEqual(rc, 1, (before, after, out))
            self.assertIn(f"lift gate: OK (counts.mid {shown})", out)

    def wait_for(self, path, seconds=30):
        end = time.monotonic() + seconds
        while not os.path.exists(path):
            self.assertLess(time.monotonic(), end, f"{path} never appeared")
            time.sleep(0.02)

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_interrupted_repin_stops_the_running_gate(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            pidfile = os.path.join(self.root, f"gate-{int(sig)}.pid")
            self.loom("loom-next", gate_cfg(pidfile=pidfile, sleep=60))
            proc = self.repin_process()
            self.wait_for(pidfile)
            gate = self.survivor(pidfile)
            proc.send_signal(sig)
            out, err = proc.communicate(timeout=60)
            self.assertFalse(self.alive(gate), f"the gate outlived repin's {sig.name}")
            self.assertEqual(proc.returncode, 128 + sig, (sig.name, out, err))
            self.assertIn(f"stopped by signal {int(sig)}; the running gate's processes were stopped", err)

    @unittest.skipUnless(LINUX, "the subreaper is Linux only")
    def test_descendant_in_its_own_session_fails_the_gate(self):
        pidfile = os.path.join(self.root, "escaped.pid")
        self.loom("loom-next", gate_cfg(escape=pidfile))
        rc, out = self.run_repin()
        self.assertFalse(self.alive(self.survivor(pidfile)), "the setsid descendant outlived the gate")
        self.assertEqual(rc, 1, out)
        self.assertIn("candidate: left processes running after it exited; they were stopped", out)

    @unittest.skipUnless(LINUX, "Linux keeps the gate unreaped while its group is stopped")
    def test_group_is_stopped_before_the_gate_is_reaped(self):
        pidfile = os.path.join(self.root, "child.pid")
        self.loom("loom-next", gate_cfg(fork=pidfile))
        seen = []
        real = repin.PosixGate.stop_group

        def stop_group(gate):
            st = repin.proc_stat(gate.pid)
            seen.append((st and st[0], gate.proc.returncode))
            return real(gate)
        with mock.patch.object(repin.PosixGate, "stop_group", stop_group):
            rc, out = self.run_repin()
        self.survivor(pidfile)
        self.assertEqual(seen, [("Z", None)] * 2, out)          # a zombie holds the group id; not yet reaped

    @unittest.skipUnless(LINUX, "the group scan reads /proc")
    def test_processes_outliving_sigkill_stop_repin(self):
        pidfile = os.path.join(self.root, "candidate.pid")
        self.loom("loom-next", gate_cfg(pidfile=pidfile))
        with mock.patch.object(repin, "group_members", return_value=[1]), \
                mock.patch.object(repin, "GRACE", 0.1), mock.patch.object(repin, "KILL_WAIT", 0.3):
            rc, out = self.run_repin()
        self.assertEqual(rc, 2, out)
        self.assertIn("repin: gate 'lift gate': processes in its group outlived SIGKILL; no further gate was "
                      "started", out)
        self.assertFalse(os.path.exists(pidfile), "a gate started after one that could not be stopped")

    def test_exported_loom_root_cannot_point_both_runs_at_one_loom(self):
        self.loom("loom-next", gate_cfg(mid=9))
        with mock.patch.dict(os.environ, {"GATE_FROM_ENV": "1", "LOOM_ROOT": self.current,
                                          "PORT_KIT": self.current}):
            rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: OK (counts.mid 7 -> 9)", out)
        for entry in (self.candidate, os.path.join(self.current, "lift")):
            with mock.patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(["/elsewhere", entry])}):
                rc, out = self.run_repin()
            self.assertEqual(rc, 2, out)
            self.assertIn("PYTHONPATH holds a folder inside the current or a candidate Loom", out)

    def test_argument_with_a_nul_byte_is_not_run(self):
        self.write_config([{"name": "lift gate", "argv": [sys.executable, "{loom}/gate.py", "a\0b"]}])
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: NOT RUN FAILED (current: could not start: embedded null byte", out)

    @contextlib.contextmanager
    def handling(self, how, *signals):
        """Set these signals here, and so in a process started meanwhile: a suite that was itself started in the
        background of a script, or under nohup, has SIGINT or SIGHUP ignored and would hand that on."""
        old = {sig: signal.signal(sig, how) for sig in signals}
        try:
            yield
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)

    def repin_process(self, *extra, ignored=()):
        """repin as its own process, with its stop signals at their default except the ignored ones."""
        with self.handling(signal.SIG_DFL, *repin.STOP_SIGNALS), self.handling(signal.SIG_IGN, *ignored):
            proc = subprocess.Popen([sys.executable, "-I", repin.__file__, "--config", self.config, "--current",
                                     self.current, "--candidate", self.candidate, *extra], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.stderr.close)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        return proc

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_gate_gets_sigterm_when_stopped(self):
        marker, pidfile = os.path.join(self.root, "term.marker"), os.path.join(self.root, "gate.pid")
        self.loom("loom-next", gate_cfg(pidfile=pidfile, trap_term={"marker": marker, "exit": True}, sleep=60))
        rc, out = self.run_repin("--timeout", "1")
        self.survivor(pidfile)
        self.assertTrue(os.path.exists(marker), "the gate never saw SIGTERM: it started with SIGTERM blocked")
        self.assertIn("TIMEOUT FAILED", out)

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_gate_can_stop_its_own_helper(self):
        self.loom("loom-next", gate_cfg(kill_helper=True))           # like `timeout 2 sleep 30` inside a gate
        with self.handling(signal.SIG_DFL, signal.SIGTERM):          # the helper gets it as the gate did
            rc, out = self.run_repin("--timeout", "10")
        self.assertEqual((rc, out.splitlines()[-1]), (0, "REPIN NO CHANGES 1 gate runs"), out)

    @unittest.skipUnless(os.name == "posix", "POSIX signals")
    def test_signal_during_the_stop_still_stops_the_gate(self):
        marker, pidfile = os.path.join(self.root, "term.marker"), os.path.join(self.root, "gate.pid")
        self.loom("loom-next", gate_cfg(pidfile=pidfile, trap_term={"marker": marker}, sleep=60))   # ignores TERM
        proc = self.repin_process("--timeout", "2")
        self.wait_for(pidfile)
        gate = self.survivor(pidfile)
        self.wait_for(marker)                                        # repin is in the 2 s grace after SIGTERM
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=60)
        self.assertFalse(self.alive(gate), "a signal during the stop left the gate running")
        self.assertEqual(proc.returncode, 128 + signal.SIGINT, err)

    @unittest.skipUnless(LINUX, "the group scan reads /proc")
    def test_stuck_during_an_interrupt_keeps_the_signal_exit(self):
        pidfile = os.path.join(self.root, "gate.pid")
        self.loom("loom-next", gate_cfg(pidfile=pidfile, sleep=60))
        real = repin.group_members

        def members(pgid):
            return [1] if repin.SIGNALS.pending else real(pgid)

        def interrupt():
            end = time.monotonic() + 30
            while not os.path.exists(pidfile) and time.monotonic() < end:
                time.sleep(0.02)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=interrupt, daemon=True).start()
        with self.handling(signal.SIG_DFL, signal.SIGTERM), mock.patch.object(repin, "group_members", members), \
                mock.patch.object(repin, "GRACE", 0.1), mock.patch.object(repin, "KILL_WAIT", 0.3):
            rc, out = self.run_repin()
        self.survivor(pidfile)
        self.assertEqual(rc, 128 + signal.SIGTERM, out)
        self.assertIn(f"repin: stopped by signal {int(signal.SIGTERM)}\n", out)
        self.assertIn("repin: gate 'lift gate': processes in its group outlived SIGKILL; no further gate", out)

    @unittest.skipUnless(LINUX, "the subreaper is Linux only")
    def test_callers_own_orphan_is_not_a_gate_leftover(self):
        pidfile = os.path.join(self.root, "caller-child.pid")
        middle = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; p = subprocess.Popen("
                                   "[sys.executable, '-c', 'import time; time.sleep(60)']); "
                                   "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); "
                                   "import os; os.replace(sys.argv[1] + '.tmp', sys.argv[1]); time.sleep(1)",
                                   pidfile])
        self.addCleanup(middle.wait)
        self.wait_for(pidfile)
        orphan = self.survivor(pidfile)
        self.addCleanup(lambda: os.waitpid(orphan, os.WNOHANG) if orphan in repin.own_children() else None)
        for side in ("loom-current", "loom-next"):
            self.loom(side, gate_cfg(sleep=2))                       # the caller's middle process exits meanwhile
        rc, out = self.run_repin()
        self.assertTrue(self.alive(orphan), "repin stopped a process the caller started before the gate")
        self.assertEqual((rc, out.splitlines()[-1]), (0, "REPIN NO CHANGES 1 gate runs"), out)

    @unittest.skipUnless(LINUX, "the subreaper is Linux only")
    def test_same_start_tick_as_the_gate(self):
        """A caller's orphan and a gate's leftover, all with the gate's start tick: only the leftover is stopped."""
        mine, left = os.path.join(self.root, "caller-child.pid"), os.path.join(self.root, "escaped.pid")
        middle = subprocess.Popen([sys.executable, "-c", "import os, subprocess, sys; p = subprocess.Popen("
                                   "[sys.executable, '-c', 'import time; time.sleep(60)']); "
                                   "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); "
                                   "os.replace(sys.argv[1] + '.tmp', sys.argv[1]); sys.stdin.read()", mine],
                                  stdin=subprocess.PIPE)
        self.addCleanup(middle.wait)
        self.addCleanup(middle.stdin.close)
        self.wait_for(mine)
        orphan = self.survivor(mine)
        self.addCleanup(lambda: os.waitpid(orphan, os.WNOHANG) if orphan in repin.own_children() else None)
        self.loom("loom-next", gate_cfg(escape=left))
        real_time, real_orphans, adopted = repin.start_time, repin.PosixGate.orphans, []

        def orphans(gate):                   # the caller's middle process ends while the first gate is there
            if not middle.stdin.closed:
                middle.stdin.close()
                middle.wait()
            adopted.append(orphan in repin.own_children())
            return real_orphans(gate)
        with mock.patch.object(repin, "start_time", lambda pid: None if real_time(pid) is None else 1000), \
                mock.patch.object(repin.PosixGate, "orphans", orphans):
            rc, out = self.run_repin()
        self.assertTrue(self.alive(orphan), "repin stopped a process the caller started before the gate")
        self.assertTrue(adopted and all(adopted), "the caller's process was never repin's to judge")
        self.assertFalse(self.alive(self.survivor(left)), "the gate's leftover outlived it")
        self.assertEqual(rc, 1, out)
        self.assertIn("candidate: left processes running after it exited; they were stopped", out)
        self.assertNotIn("current: left processes", out)

    @unittest.skipUnless(os.name == "posix", "POSIX")
    def test_missing_subreaper_is_said_once(self):
        with mock.patch.object(repin, "set_subreaper", return_value=False):
            rc, out = self.run_repin()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("repin: leftover detection unavailable here"), 1, out)

    def test_relative_pythonpath_is_read_from_the_gates_folder(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": os.path.join("..", "loom-next")}):
            rc, out = self.run_repin()
        self.assertEqual(rc, 2, out)
        self.assertIn("PYTHONPATH holds a folder inside the current or a candidate Loom", out)

    @unittest.skipUnless(hasattr(signal, "SIGCHLD"), "POSIX")
    def test_ignored_sigchld_in_the_caller(self):
        old = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGCHLD, old)
        rc, out = self.run_repin()
        self.assertEqual((rc, out.splitlines()[-1]), (0, "REPIN NO CHANGES 1 gate runs"), out)

    def test_identical_rewrite_within_one_timestamp_tick_counts(self):
        self.loom("loom-next", gate_cfg(keep_time=True))             # same content, size and time
        rc, out = self.run_repin()
        self.assertEqual((rc, out.splitlines()[-1]), (0, "REPIN NO CHANGES 1 gate runs"), out)

    def test_rewrite_within_one_timestamp_tick_is_seen(self):
        self.loom("loom-next", gate_cfg(mid=8, keep_time=True))     # same size, same time, new content
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: OK (counts.mid 7 -> 8)", out)

    # Windows: only the calls can be checked here (mocked kernel32 and subprocess).
    def windows(self, job=77, active=(0,), run=None):
        k = mock.Mock()
        k.CreateJobObjectW.return_value = job
        flags, counts = [], list(active)

        def set_info(handle, cls, ref, size):
            flags.append((cls, ref._obj.BasicLimitInformation.LimitFlags))
            return 1

        def query(handle, cls, ref, size, length):
            ref._obj.ActiveProcesses = counts.pop(0) if len(counts) > 1 else counts[0]
            return 1
        k.SetInformationJobObject.side_effect = set_info
        k.QueryInformationJobObject.side_effect = query
        proc = mock.Mock(pid=4321, _handle=99, returncode=0, stdout=io.BytesIO())
        proc.poll.return_value = None
        patches = [mock.patch.object(repin.os, "name", "nt"), mock.patch.object(repin, "kernel32", return_value=k),
                   mock.patch.object(repin.subprocess, "Popen", return_value=proc),
                   mock.patch.object(repin.subprocess, "run", **(run or {"return_value": mock.Mock(returncode=0)}))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return k, proc, flags

    def test_windows_gate_runs_in_a_job_that_ends_its_tree(self):
        k, proc, flags = self.windows(active=(2, 0))
        g = repin.start_gate(["gate"], cwd="x")
        kw = repin.subprocess.Popen.call_args.kwargs
        self.assertEqual((kw["creationflags"], kw["cwd"]), (0x200, "x"))
        self.assertNotIn("start_new_session", kw)
        self.assertEqual(flags, [(9, 0x2000)])                          # extended limits: kill on job close
        k.AssignProcessToJobObject.assert_called_once_with(77, 99)
        self.assertEqual((k.CreateJobObjectW.restype, k.TerminateJobObject.argtypes, k.CloseHandle.restype),
                         (ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint], ctypes.c_int))
        self.assertTrue(g.wait(5))
        self.assertTrue(g.stop(True))                                   # two processes outlived the gate
        k.TerminateJobObject.assert_called_once_with(77, 1)
        k.CloseHandle.assert_called_once_with(77)
        k2, _, _ = self.windows(active=(0,))
        self.assertFalse(repin.start_gate(["gate"]).stop(True))
        k2.TerminateJobObject.assert_not_called()

    def test_windows_without_a_job_falls_back_to_taskkill_then_kill(self):
        _, proc, _ = self.windows(job=0, run={"side_effect": FileNotFoundError("taskkill")})
        g = repin.start_gate(["gate"])
        self.assertTrue(g.stop(False))
        self.assertEqual(repin.subprocess.run.call_args.args[0], ["taskkill", "/F", "/T", "/PID", "4321"])
        proc.kill.assert_called_once_with()                    # taskkill missing and the gate still ran

    def test_windows_interrupt_ends_the_job(self):
        k, proc, _ = self.windows(active=(1, 0))
        proc.wait.side_effect = [KeyboardInterrupt(), 0]
        with self.assertRaises(KeyboardInterrupt):
            repin.run_gate({"name": "g", "argv": ["{loom}"]}, "loom", self.root, 5, b"k" * 16)
        k.TerminateJobObject.assert_called_once_with(77, 1)

    def ended(self, pid, seconds=5):
        end = time.monotonic() + seconds
        while self.alive(pid) and time.monotonic() < end:
            time.sleep(0.02)
        return not self.alive(pid)

    @unittest.skipUnless(LINUX, "reads /proc")
    def test_a_process_name_that_is_not_utf8(self):
        # Any process on the machine, not the gate's: repin reads every /proc/PID/stat.
        named = os.path.join(self.root, "named")
        other = subprocess.Popen([sys.executable, "-c", "import sys, time; open('/proc/self/comm', 'wb').write("
                                  "b'\\xff\\xfe)'); open(sys.argv[1], 'w').close(); time.sleep(120)", named])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.wait_for(named)
        with open(f"/proc/{other.pid}/stat", "rb") as f:
            self.assertIn(b"\xff\xfe", f.read())
        self.assertEqual(repin.proc_stat(other.pid)[1], os.getpid())
        self.assertIsNotNone(repin.start_time(other.pid))
        rc, out = self.run_repin()
        self.assertEqual((rc, out.splitlines()[-1]), (0, "REPIN NO CHANGES 1 gate runs"), out)

    @unittest.skipUnless(LINUX, "patches the /proc readers")
    def test_an_error_inside_the_stop_still_ends_the_gate(self):
        for reader in ("group_members", "proc_stat"):
            with self.subTest(reader=reader):
                pidfile, child = (os.path.join(self.root, f"{reader}.{n}") for n in ("pid", "child"))
                self.loom("loom-next", gate_cfg(pidfile=pidfile, fork=child, sleep=60))
                real = getattr(repin, reader)

                def broken(pid):
                    if os.path.exists(child):
                        raise RuntimeError("planted")
                    return real(pid)
                with mock.patch.object(repin, reader, broken), self.assertRaisesRegex(RuntimeError, "planted"):
                    self.run_repin("--timeout", "5")
                pids = [self.survivor(pidfile), self.survivor(child)]
                self.assertEqual([self.ended(p) for p in pids], [True, True], "the gate outlived repin's own error")
                self.assertEqual(os.listdir(os.path.join(self.port, "local")), ["lift.json"])

    @unittest.skipUnless(LINUX, "a leftover in the gate's group, found through /proc")
    def test_a_signal_at_any_line_leaves_nothing(self):
        # The candidate's gate exits and leaves a child. SIGTERM is sent at the first line repin runs around that
        # gate, then in a new run at the second, and so on, until a run ends without reaching the line.
        around = {"run_gate", "held_gate", "finish_gate", "set_aside", "put_back"}
        at, fired = 0, True
        while fired:
            at += 1
            pidfile = os.path.join(self.root, f"child-{at}.pid")
            self.loom("loom-next", gate_cfg(fork=pidfile))
            seen, fired = 0, False
            candidate = False

            def trace(frame, event, arg):
                nonlocal seen, fired, candidate
                if frame.f_code.co_filename != repin.__file__ or frame.f_code.co_name not in around:
                    return None
                if frame.f_code.co_name == "run_gate":
                    candidate = frame.f_locals["loom"] == self.candidate
                if event == "line" and candidate and not fired:
                    seen += 1
                    if seen == at:
                        fired = True
                        os.kill(os.getpid(), signal.SIGTERM)
                return trace
            old = sys.gettrace()
            with self.handling(signal.SIG_DFL, signal.SIGTERM):
                sys.settrace(trace)
                try:
                    rc, out = self.run_repin()
                finally:
                    sys.settrace(old)
            with self.subTest(line=at):
                if os.path.exists(pidfile):
                    self.assertTrue(self.ended(self.survivor(pidfile)), "a signal left the gate's child running")
                self.assertEqual(rc, 128 + signal.SIGTERM if fired else 1, out)
                self.assertEqual(os.listdir(os.path.join(self.port, "local")), ["lift.json"])
            self.assertLess(at, 200)
        self.assertGreater(at, 20)

    def gate_with(self, status=None, tests=(), **result):
        """A gate whose result has a status text, a list of tests with a text each, and more fields."""
        cfg = gate_cfg()
        cfg["result"].update(result, tests=[{"name": f"secret_{n}", "is": t} for n, t in enumerate(tests)])
        if status is not None:
            cfg["result"]["status"] = status
        return cfg

    def compare_texts(self, before, after, *extra):
        self.loom("loom-current", before)
        self.loom("loom-next", after)
        return self.run_repin(*extra)

    def test_state_words_with_their_numbers(self):
        for text, want in (("0 failed, 12 passed", {"FAIL": 0, "PASS": 12}), ("OK (skipped=3)", {"PASS": 1, "SKIP": 3}),
                           ("passed: 12 skipped: 0", {"PASS": 12, "SKIP": 0}), ("GATE PASS checks=18", {"PASS": 1}),
                           ("0 failed 12 passed", {"FAIL": 0, "PASS": 12}), ("FAIL 2/7", {"FAIL": 2}),
                           ("PASS: 0 failed", {"PASS": 1, "FAIL": 0}), ("ok 3.2 s, ok in 5 s, ok 40 ms", {"PASS": 3}),
                           ("not ok 4 - x", {"FAIL": 1}), ("not skipped", {}),
                           ("ok_button bypass 9" + "9" * 40 + " passed", {"PASS": 1})):
            seen = {}
            repin.state_words(text, seen)
            self.assertEqual(seen, want, text)

    def test_a_result_that_no_longer_says_pass_is_not_no_changes(self):
        self.write_config([{"name": "lift gate", "argv": [sys.executable, "-I", "{loom}/gate.py", "{loom}",
                                                          "local/lift.json"], "result": "local/lift.json",
                            "fields": ["status", "tests[].is"]}])
        report = os.path.join(self.root, "report.json")
        for before, after, says in (
                (self.gate_with("PASS"), self.gate_with("SKIPPED"), "status said PASS 1, now SKIP 1"),
                (self.gate_with("0 failed, 12 passed"), self.gate_with("0 failed, 12 skipped"),
                 "status said PASS 12, now SKIP 12"),
                (self.gate_with("12 passed, 0 failed"), self.gate_with("12 passed, 3 failed"),
                 "status said PASS 12, now PASS 12 FAIL 3"),
                (self.gate_with("GATE PASS checks=3"), self.gate_with("GATE FAIL 1/3"),
                 "status said PASS 1, now FAIL 1"),
                (self.gate_with("ok"), self.gate_with("not ok"), "status said PASS 1, now FAIL 1"),
                (self.gate_with("PASS"), self.gate_with("secret words"), "status said PASS 1, now no state"),
                (self.gate_with("PASS"), self.gate_with(), "status said PASS 1, now no state"),
                (self.gate_with("x", ("ok", "ok")), self.gate_with("x", ("ok", "skipped")),
                 "tests[].is said PASS 2, now PASS 1 SKIP 1")):
            with self.subTest(says=says):
                rc, out = self.compare_texts(before, after, "--json", report)
                self.assertEqual(rc, 1, out)
                self.assertIn(f"WARNING lift gate: {says}\n", out)
                self.assertEqual(out.splitlines()[-1], "REPIN CHANGED 1 of 1 gate runs; with a warning: 1")
                with open(report) as f:
                    text = f.read()
                self.assertNotIn("secret", out + text)
                self.assertEqual(json.loads(text)["warnings"], 1)
        rc, out = self.compare_texts(self.gate_with("12 skipped"), self.gate_with("12 passed"))
        self.assertEqual((rc, out.splitlines()), (1, ["lift gate: OK (status SKIP 12 -> PASS 12)",
                                                      "REPIN CHANGED 1 of 1 gate runs"]))

    def test_a_count_inside_a_list_is_compared(self):
        self.write_config([{"name": "lift gate", "argv": [sys.executable, "-I", "{loom}/gate.py", "{loom}",
                                                          "local/lift.json"], "result": "local/lift.json",
                            "fields": ["runs[].failures"]}])
        rc, out = self.compare_texts(self.gate_with(runs=[{"failures": 0}, {"failures": 1}]),
                                     self.gate_with(runs=[{"failures": 25}, {"failures": 1}]))
        self.assertEqual((rc, out.splitlines()), (1, ["lift gate: OK (runs[0].failures 0 -> 25)",
                                                      "REPIN CHANGED 1 of 1 gate runs"]))
        rc, out = self.compare_texts(self.gate_with(runs=[0] * 60), self.gate_with(runs=[1] * 60))
        self.assertEqual((rc, out.count(" 0 -> 1"), "and 20 more)" in out), (1, 40, True), out)

    def test_a_gate_without_a_result_is_read_by_its_output(self):
        self.write_config([{"name": "suite", "argv": [sys.executable, "-I", "{loom}/gate.py", "{loom}"]}])
        for before, after, rc_want, want in (
                ("GATE PASS checks=3", "GATE PASS checks=3", 0, ["REPIN NO CHANGES 1 gate runs"]),
                ("GATE PASS checks=3", "GATE SKIP no device", 1,
                 ["WARNING suite: (output) said PASS 1, now SKIP 1", "suite: OK ((output) PASS 1 -> SKIP 1)",
                  "REPIN CHANGED 1 of 1 gate runs; with a warning: 1"]),
                ("GATE SKIP no device", "GATE SKIP no device", 1,
                 ["SKIPPED suite: (output) says SKIP on both sides (current SKIP 1; candidate SKIP 1)",
                  "REPIN SKIPPED ON BOTH 1 of 1 gate runs"])):
            with self.subTest(before=before, after=after):
                rc, out = self.compare_texts({"say": before}, {"say": after})
                self.assertEqual((rc, out.splitlines()), (rc_want, want))
        rc, out = self.compare_texts({"say": "PASS", "say_err": "PASS"}, {"say": "PASS", "say_err": "SKIP"})
        self.assertIn("WARNING suite: (output) said PASS 2, now PASS 1 SKIP 1", out)

    def test_a_skip_in_the_result_on_both_sides(self):
        rc, out = self.compare_texts(self.gate_with("3 passed, 2 skipped"), self.gate_with("3 passed, 2 skipped"))
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"SKIPPED lift gate: #[0-9a-f]{12} says SKIP on both sides \(current PASS 3 SKIP 2; ")
        self.assertEqual(out.splitlines()[-1], "REPIN SKIPPED ON BOTH 1 of 1 gate runs")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes")
    def test_a_named_pipe_as_the_result_never_blocks(self):
        path = os.path.join(self.port, "local", "lift.json")
        self.loom("loom-next", {"fifo": True})                   # the gate writes a named pipe as its result
        proc = self.repin_process()
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            self.fail("repin waits on the named pipe")
        self.assertEqual(proc.returncode, 1, err)
        self.assertIn("FAILED (candidate: wrote a result that is not a regular file)", out)
        rc, out = self.run_repin()                               # and now an old one is in the way
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT RUN FAILED (current: its result path is not a regular file", out)
        self.assertTrue(stat.S_ISFIFO(os.lstat(path).st_mode))

    def test_a_folder_or_a_link_as_the_result_is_refused(self):
        local = os.path.join(self.port, "local")
        path, target = os.path.join(local, "lift.json"), os.path.join(self.root, "target.json")
        os.makedirs(os.path.join(path, "inner"))
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("lift gate: NOT RUN FAILED (current: its result path is a folder; candidate: its ", out)
        self.assertEqual((os.listdir(local), os.listdir(path)), (["lift.json"], ["inner"]))
        os.rmdir(os.path.join(path, "inner"))
        os.rmdir(path)
        with open(target, "w") as f:
            f.write("mine")
        os.symlink(target, path)
        rc, out = self.run_repin()
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT RUN FAILED (current: its result path is a symbolic link; name the file it points to", out)
        self.assertEqual((os.listdir(local), os.readlink(path)), (["lift.json"], target))
        with open(target) as f:
            self.assertEqual(f.read(), "mine")

    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "POSIX signals")
    def test_a_signal_ignored_at_the_start_stays_ignored(self):
        """SIGHUP as nohup starts a program, SIGINT as a script's "repin ... &" does, SIGTERM as `trap '' TERM`."""
        for sig in repin.STOP_SIGNALS:
            with self.subTest(sig=sig.name):
                pidfile = os.path.join(self.root, f"gate-{int(sig)}.pid")
                self.loom("loom-next", gate_cfg(pidfile=pidfile, sleep=1.5))
                proc = self.repin_process(ignored=[sig])
                self.wait_for(pidfile)
                self.survivor(pidfile)
                proc.send_signal(sig)
                out, err = proc.communicate(timeout=60)
                self.assertEqual((proc.returncode, out.strip()), (0, "REPIN NO CHANGES 1 gate runs"), err)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_tracked_report_path_is_refused(self):
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(["git", "init", "-q", self.port], check=True, env=env)
        tracked = os.path.join(self.port, "report.json")
        with open(tracked, "w") as f:
            f.write("{}\n")
        subprocess.run(["git", "-C", self.port, "add", "report.json"], check=True, env=env)
        rc, out = self.run_repin("--json", tracked)
        self.assertEqual(rc, 2, out)
        self.assertIn("git tracks this file", out)


if __name__ == "__main__":
    unittest.main()
