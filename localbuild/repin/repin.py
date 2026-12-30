#!/usr/bin/env python3
"""Re-pin report: run a port's own gates against its current Loom and against a candidate Loom, and say what changes.

    repin.py --config PORT/repin.json --current LOOM --candidate LOOM [--candidate LOOM ...]
             [--timeout SECONDS] [--json FILE]

Before a port moves to a newer Loom, this runs each of the port's gate commands twice, once with {loom} pointing at
the Loom the port uses now and once at the candidate (a worktree or folder; several candidates are compared in turn
against the current one), and prints each changed verdict and count, for example

    lift gate: OK -> FAIL (counts.gap fixup:direct 0 -> 25)

The port's config (schema loom.repin-config/1) lists its gates:

    {"schema": "loom.repin-config/1",
     "gates": [{"name": "lift gate",
                "argv": ["python3", "{loom}/lift/ppu/lift_coverage.py", "--elf", "local/game.elf", "...",
                         "--json", "local/repin/lift.json"],
                "result": "local/repin/lift.json",
                "fields": ["counts.gap fixup:direct", "gate.failures"]}]}

argv runs with no shell, in the config's folder, with stdin closed and under --timeout (default 1800 s); LOOM,
LOOM_ROOT and PORT_KIT are set to the Loom under test, so an exported one can't point both runs at the same Loom, and
a PYTHONPATH naming a folder inside either Loom (relative entries read from the config's folder) is refused (exit 2).
Every "{loom}" in argv is replaced, and at least one argument must hold it.
Nothing a gate starts outlives it, so nothing one run started can change the next. On POSIX the gate runs in a session
of its own; on Linux repin is also a child subreaper, so a descendant that moved to a session or group of its own
(setsid, setpgid) is reparented to repin and found. When the gate ends or times out, its group, and then any such
descendant, gets SIGTERM, then SIGKILL after 2 s; the gate's own process is reaped only once its group is empty, so
its group id can't pass to another process meanwhile. A gate that exits leaving anything running fails. If anything
outlives SIGKILL for 10 s, repin stops with exit 2, naming the gate, and starts no further gate. SIGINT, SIGTERM or
SIGHUP to repin stops the running gate the same way, then repin exits 128 + the signal; one that the caller ignores
(SIGHUP under nohup, SIGINT in a script's background) stays ignored. A signal is only noted from before a gate
starts until it is stopped, so none can leave a gate running, and an error of repin's own stops the gate before it
is raised. The gate starts with the caller's own signal mask, so it gets the SIGTERM. Subreaper leftovers are only
processes that weren't there when the gate started, so an in-process caller keeps its own orphans. Elsewhere on
POSIX (no /proc), or when the subreaper can't be set (repin says so once), only the gate's group is stopped, after its
own process is reaped. On Windows
the gate runs in a Job Object that ends every process in it when closed, and a gate that exits leaving any running
fails; a process started in the moment before the gate joins its job, or one allowed to break away, is outside it.
Without a job, taskkill /F /T ends the gate's tree (missing processes whose parent already exited), then a plain kill.
result, if given, is a JSON file the gate writes (relative to the config's folder), read right after each run and
compared field by field; an old result is renamed aside in its folder before each run and put back if the run
writes none, which is a failure, so an old file never stands in. A result path that is a folder, a symbolic link or
anything else but a regular file is refused by name (NOT RUN) and left as it is.
Counts are compared: numbers and true/false at their dotted key path, and lists by their length and entry by entry
("<list>[0].failures"). Of a string only its state words are kept, with their numbers: PASS (pass, passed, ok, success,
succeeded), SKIP (skip, skipped) and FAIL (fail, failed, failure, error, "not ok"), so "0 failed, 12 passed" is PASS 12;
the strings in a list share the path "<list>[]". For a gate without a result the state words of everything it prints
are counted instead, as "(output)". A difference in them is a change whatever the gate's exit code, and when there is
less PASS, or more SKIP or FAIL, it also prints "WARNING <gate>: <path> said PASS 12, now SKIP 12". A path that says
SKIP on both sides prints "SKIPPED <gate>: <path> says SKIP on both sides (...)" and is never "no changes". The strings
themselves never reach the report, because a gate's output can come from the game. Keys can too (a count per function
name), so a key path is shown by name only when the gate's fields lists it (counts.gap fixup:direct, or runs[].failures
for every entry of a list); every other path is shown as # and a keyed hash that changes on every run, so it can't be
looked up in a list of names. A gate's stdout and stderr are kept out of the report too.

A gate's verdict is OK (exit 0), FAIL (exit N), CRASH (killed by signal N), TIMEOUT or NOT RUN (the command could not
start, an argument holds a NUL byte, or its result path is refused). A gate that crashed, timed out, didn't start,
left processes behind, or whose result is missing or unreadable, on either side, is a failure of the comparison, never
a silent "same". A change shows the full verdicts when the short ones match (FAIL (exit 1) -> FAIL (exit 2)), floats
with all their digits, and true apart from 1. A gate that fails the same way on both sides is not "no changes": it
prints "... on both, unchanged (failing on both)". The last line is REPIN NO CHANGES <n> gate runs, REPIN CHANGED <k>
of <n> gate runs, REPIN FAILING ON BOTH <k> of <n> gate runs, REPIN SKIPPED ON BOTH <k> of <n> gate runs or REPIN
FAILED <k> of <n> gate runs (the worst wins; "; with a warning: N", "; failing on both: N" and "; skipped on both: N"
are added when there are such gates).

--json FILE writes the same as a report (schema loom.repin-report/1: counts, state words and verdicts only, candidates
named by their folder's name). Its counts can come from the game, so a path git tracks, or one inside a work tree that
git doesn't ignore, is refused.

The Loom folders are only read by this tool; it never checks them out or writes into them (a gate the port writes
may, and the port's config should send outputs to its own ignored folder). Exit 0 when nothing changed, 1 when a
verdict or count changed, a gate run failed or a gate fails or skips on both sides, 2 on bad usage (a missing folder or
config, a bad config, a refused report path or PYTHONPATH) or when a gate's processes could not be stopped, 128 + N
when stopped by signal N. Standard library only.
"""
import argparse
import ctypes
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "lift", "ppu"))
from override_check import untracked_problem  # noqa: E402

CONFIG_SCHEMA = "loom.repin-config/1"
REPORT_SCHEMA = "loom.repin-report/1"
PLACEHOLDER = "{loom}"
GRACE = 2.0          # seconds a gate's leftover processes get after SIGTERM, before SIGKILL
KILL_WAIT = 10.0     # seconds they get after SIGKILL before repin gives up and stops (exit 2)
SHOWN_CHANGES = 40   # changes printed for one gate; the report file holds them all
LINUX = sys.platform.startswith("linux") and os.path.isfile("/proc/self/stat")
PR_SET_CHILD_SUBREAPER = 36


class UsageError(Exception):
    pass


def read_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise UsageError(f"{path}: {e}")
    if not isinstance(doc, dict) or doc.get("schema") != CONFIG_SCHEMA:
        raise UsageError(f"{path}: not a {CONFIG_SCHEMA} file")
    gates = doc.get("gates")
    if not isinstance(gates, list) or not gates:
        raise UsageError(f"{path}: needs a non-empty gates list")
    names = set()
    for n, g in enumerate(gates):
        if not isinstance(g, dict) or not isinstance(g.get("name"), str) or not g["name"]:
            raise UsageError(f"{path}: gate {n} needs a name")
        if g["name"] in names:
            raise UsageError(f"{path}: gate {g['name']!r} is listed twice")
        names.add(g["name"])
        argv = g.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            raise UsageError(f"{path}: gate {g['name']!r} needs argv, a list of strings")
        if not any(PLACEHOLDER in x for x in argv):
            raise UsageError(f"{path}: gate {g['name']!r} never uses {PLACEHOLDER}, so both runs would be the same")
        if "result" in g and not (isinstance(g["result"], str) and g["result"]):
            raise UsageError(f"{path}: gate {g['name']!r}: result must be a path")
        fields = g.get("fields", [])
        if not isinstance(fields, list) or not all(isinstance(x, str) and x for x in fields):
            raise UsageError(f"{path}: gate {g['name']!r}: fields must be a list of dotted key paths")
        extra = set(g) - {"name", "argv", "result", "fields"}
        if extra:
            raise UsageError(f"{path}: gate {g['name']!r}: unknown fields {', '.join(sorted(extra))}")
    return gates


def flatten(value, prefix=""):
    """{dotted path: number or bool} for numbers and true/false, and {path: length} for lists, whose entries follow as
    "<path>[0]", "<path>[1]" and so on. Strings are dropped."""
    out = {}
    if isinstance(value, dict):
        for k, v in value.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(value, list):
        out[prefix or "(list)"] = len(value)
        for n, v in enumerate(value):
            out.update(flatten(v, f"{prefix}[{n}]"))
    elif isinstance(value, bool) or (isinstance(value, (int, float))):
        out[prefix or "(value)"] = value
    return out


def shown(path, fields, salt):
    """path, or a keyed hash of it when the gate's config doesn't list it in fields (an entry of a list is listed as
    "<path>[]"): a key can come from the game (a function's name) as easily as a value can. The key changes on every run
    of repin, so a hash can't be looked up in a list of names, yet the current and candidate runs of one report still
    line up."""
    if re.sub(r"\[\d+\]", "[]", path) in fields:
        return path
    return "#" + hashlib.blake2b(path.encode(), key=salt, digest_size=6).hexdigest()


def counts(doc, fields, salt):
    """flatten(doc) with its paths as shown() gives them."""
    return {shown(path, fields, salt): v for path, v in flatten(doc).items()}


STATE_OF = {**dict.fromkeys(("pass", "passed", "ok", "success", "succeeded"), "PASS"),
            **dict.fromkeys(("skip", "skipped"), "SKIP"),
            **dict.fromkeys(("fail", "failed", "failure", "error"), "FAIL")}
WORDS = "|".join(STATE_OF)
# A state word, with the number before it ("12 passed") or after it ("skipped=3", "FAIL 2/7"), unless that is a time, a
# test's own number ("ok 4 - name") or the number of the next state word ("PASS: 0 failed").
NUMBER_AFTER = (r"(\d{1,18})(?!\d|\.\d|\s*(?:ms|s|sec|seconds)\b|\s+-\s"
                rf"|\s+(?:not\s+)?(?:{WORDS})\b(?!\s*[=:]))")
STATE = re.compile(rf"(?:\b(\d{{1,18}})\s+)?\b(not\s+)?({WORDS})\b(?:(?:\s*[=:]\s*|\s+){NUMBER_AFTER})?", re.I)
STATES = ("PASS", "SKIP", "FAIL")


def state_words(text, seen):
    """Add every state word in text to seen, {PASS, SKIP or FAIL: how many}, a word without a number as one. "not ok" is
    FAIL. Nothing else of the text is kept."""
    for m in STATE.finditer(text):
        state = STATE_OF[m[3].lower()]
        if m[2]:
            if state != "PASS":
                continue
            state = "FAIL"
        seen[state] = seen.get(state, 0) + int(m[1] or m[4] or 1)


def states(value, prefix="", out=None):
    """{dotted path: {state: how many}} for the strings in value. A list's entries share the path "<list>[]"."""
    out = {} if out is None else out
    if isinstance(value, dict):
        for k, v in value.items():
            states(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(value, list):
        for v in value:
            states(v, f"{prefix}[]", out)
    elif isinstance(value, str):
        state_words(value, out.setdefault(prefix or "(value)", {}))
    return out


def state_changes(cur, cand):
    """[(path, states before, states after)] for each path whose state words differ."""
    pairs = [(path, cur["states"].get(path, {}), cand["states"].get(path, {}))
             for path in sorted(set(cur["states"]) | set(cand["states"]))]
    return [(path, was, now) for path, was, now in pairs if any(was.get(s, 0) != now.get(s, 0) for s in STATES)]


def is_worse(was, now):
    return now.get("PASS", 0) < was.get("PASS", 0) or any(now.get(s, 0) > was.get(s, 0) for s in ("SKIP", "FAIL"))


def skipped_on_both(cur, cand):
    return [path for path in sorted(set(cur["states"]) & set(cand["states"]))
            if cur["states"][path].get("SKIP") and cand["states"][path].get("SKIP")]


def say(seen):
    return " ".join(f"{s} {seen[s]}" for s in STATES if seen.get(s)) or "no state"


class Output(threading.Thread):
    """Reads what a gate without a result file prints, to its end, and keeps only its state words, so a gate that prints
    without end costs neither memory nor disk."""

    def __init__(self, stream):
        super().__init__(daemon=True)
        self.stream, self.words = stream, {}

    def run(self):
        try:
            for line in iter(lambda: self.stream.readline(1 << 16), b""):
                state_words(line.decode("utf-8", "replace"), self.words)
        except (OSError, ValueError):
            pass

    def finish(self):
        """The state words, once everything the gate started has ended (bounded: elsewhere than on Linux a process in a
        session of its own could still hold the pipe)."""
        self.join(KILL_WAIT)
        if not self.is_alive():
            self.stream.close()
        return dict(self.words)


def refused_result(path):
    """Why a gate with this result path isn't run, or None. A folder or a device can't be set aside as an old result,
    and a link would be replaced by a plain file."""
    if os.path.islink(path):
        return "its result path is a symbolic link; name the file it points to"
    if os.path.isdir(path):
        return "its result path is a folder"
    if os.path.lexists(path) and not os.path.isfile(path):
        return "its result path is not a regular file"
    return None


def set_aside(path):
    """Rename an old result out of the way (within its folder) before a gate runs, so a result there afterwards was
    written by this run, whatever the filesystem's timestamp resolution. None when there was no old result."""
    if not os.path.lexists(path):
        return None
    folder, name = os.path.split(path)
    for n in range(1000):
        aside = os.path.join(folder, f".{name}.repin-old-{os.getpid()}-{n}")
        if not os.path.lexists(aside):
            os.rename(path, aside)
            return aside
    raise OSError(f"no free name to set {name} aside")


def put_back(path, aside):
    """After the run: drop the old result if the gate wrote a new one, else put the old one back where it was."""
    if aside is None:
        return
    if os.path.lexists(path):
        os.remove(aside)
    else:
        os.rename(aside, path)


class Stuck(Exception):
    """Processes a gate started outlived SIGKILL (or the end of their Windows job): repin starts no further gate."""


class Interrupted(Exception):
    """repin got SIGINT, SIGTERM or SIGHUP; the running gate's processes are stopped on the way out. stuck, if set,
    says what could not be stopped."""

    def __init__(self, signum, stuck=None):
        super().__init__(signum)
        self.signum, self.stuck = signum, stuck


class Signals:
    """SIGINT, SIGTERM and SIGHUP while repin runs gates. A signal raises Interrupted at once, except from before a
    gate's old result is set aside until the gate is stopped and the result is back in place (run_gate): then it is
    only noted, the gate's wait() returns early because of it, and it is raised once the gate is dealt with. So there is
    no moment at which a signal can leave a gate running. The gate itself starts with the signal mask and handlers repin
    was started with."""

    def __init__(self):
        self.depth, self.pending, self.raised = 0, None, False

    def handler(self, signum, frame):
        if self.pending is None:
            self.pending = signum
        if self.depth == 0 and not self.raised:
            self.raised = True
            raise Interrupted(signum)

    def hold(self):
        self.depth += 1

    def release(self, stuck=None):
        """End a hold; raises Interrupted for a signal that came during it (with stuck noted, if given)."""
        self.depth -= 1
        if self.depth == 0 and self.pending is not None and not self.raised:
            self.raised = True
            raise Interrupted(self.pending, stuck)


SIGNALS = Signals()


# -- POSIX ---------------------------------------------------------------------------------------------------------
# On Linux repin is a child subreaper while it runs gates, so a process a gate left behind in a session or group of
# its own (setsid, setpgid) is reparented to repin instead of init, and is found and stopped after the gate. The
# gate's own process is waited for with WNOWAIT and reaped only once its group is empty, so its group id can't be
# reused by an unrelated process while repin still signals it. Elsewhere on POSIX (no /proc, no subreaper) only the
# gate's process group is stopped, after the gate's own process is reaped.

def set_subreaper(on):
    """PR_SET_CHILD_SUBREAPER on Linux; True when it took effect."""
    if not LINUX:
        return False
    try:
        return ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, int(bool(on)), 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def proc_stat(pid):
    """(state, ppid, pgrp) from /proc, or None when the process is gone. Any process on the machine is read here, and
    a process's name can hold any bytes."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            fields = f.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return fields[0], int(fields[1]), int(fields[2])


def group_members(pgid):
    """Live (not zombie) processes whose process group is pgid."""
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            st = proc_stat(int(name))
            if st and st[2] == pgid and st[0] not in "ZX":
                out.append(int(name))
    return out


def own_children():
    """This process's children: every /proc/PID/stat whose parent is this process (the children file needs a kernel
    option, so it isn't used)."""
    me, out = os.getpid(), set()
    for name in os.listdir("/proc"):
        if name.isdigit():
            st = proc_stat(int(name))
            if st and st[1] == me:
                out.add(int(name))
    return out


def start_time(pid):
    """A process's start time in clock ticks since boot (/proc/PID/stat field 22), or None."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            return int(f.read().rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def running():
    """{pid: start time} of every process /proc shows. The pair names a process: a pid can be used again, but not
    within the clock tick its first owner started in."""
    out = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            born = start_time(int(name))
            if born is not None:
                out[int(name)] = born
    return out


def wait_for_exit(proc, timeout):
    """True when proc ended (and is reaped); False after timeout seconds, or soon after a signal to repin."""
    end = time.monotonic() + timeout
    while SIGNALS.pending is None:
        left = end - time.monotonic()
        try:
            proc.wait(timeout=max(0.0, min(0.2, left)))
            return True
        except subprocess.TimeoutExpired:
            if left <= 0.2:
                return False
    return False


class PosixGate:
    def __init__(self, argv, **kw):
        self.before = own_children() if LINUX else set()     # repin's children that are no gate's
        self.earlier = running() if LINUX else {}            # every process that is there before the gate
        self.started = None
        self.proc = subprocess.Popen(argv, start_new_session=True, **kw)
        self.pid = self.proc.pid
        try:
            self.started = start_time(self.pid) if LINUX else None
        except BaseException:
            self.kill()
            raise

    def wait(self, timeout):
        """True when the gate's own process ended; False on the timeout, or soon after a signal to repin. On Linux the
        process is left unreaped, holding its group id."""
        if not LINUX:
            return wait_for_exit(self.proc, timeout)
        end = time.monotonic() + timeout
        while True:
            if SIGNALS.pending is not None:
                return False
            if os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None:
                return True
            left = end - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(0.05, left))

    def stop(self, exited):
        """Stop everything the gate started and reap it; True when anything besides an ended gate was still running.
        Raises Stuck when something outlives SIGKILL."""
        if not LINUX:
            left = stop_group(self.pid, lambda: self.proc.poll() if self.proc.returncode is None else None)
            self.reap()
            return left
        left = self.stop_group()
        left = self.stop_orphans() or left
        self.reap()
        return left

    def kill(self):
        """The last resort when stop() itself failed: SIGKILL to the gate's group without looking at /proc, then what
        it left in other sessions, if that can be found out. Raises Stuck when the gate's process outlives it."""
        if not LINUX or self.proc.returncode is None:        # once reaped on Linux, its group was already empty
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        self.reap()
        if LINUX:
            try:
                self.stop_orphans()
            except Stuck:
                raise
            except Exception:
                print("repin: could not look for processes the gate left in sessions of their own", file=sys.stderr)

    def reap_orphans(self):
        for pid in own_children() - self.before - {self.pid}:
            st = proc_stat(pid)
            if st and st[0] in "ZX":
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass

    def stop_group(self):
        if not group_members(self.pid):
            return False
        for sig, grace in ((signal.SIGTERM, GRACE), (signal.SIGKILL, KILL_WAIT)):
            try:
                os.killpg(self.pid, sig)
            except ProcessLookupError:
                return True
            end = time.monotonic() + grace
            while time.monotonic() < end:
                self.reap_orphans()
                if not group_members(self.pid):
                    return True
                time.sleep(0.05)
        raise Stuck("processes in its group outlived SIGKILL")

    def orphans(self):
        """Live processes reparented to repin (the subreaper) that were not there before the gate. A program that
        calls repin in-process keeps its own orphans. The start time alone can't tell them apart: it counts clock
        ticks (10 ms), and a process started just before the gate can share the gate's tick. So whatever the /proc
        scan before the gate saw is not the gate's, nor is one with an earlier start time that the scan missed."""
        me = os.getpid()
        out = []
        for pid in own_children() - self.before - {self.pid}:
            st = proc_stat(pid)
            born = start_time(pid)
            if st and st[1] == me and st[0] not in "ZX" and born is not None and self.started is not None \
                    and born >= self.started and self.earlier.get(pid) != born:
                out.append(pid)
        return out

    def stop_orphans(self):
        found = False
        for _ in range(20):                  # stopping one can orphan its own children to repin: look again
            self.reap_orphans()
            alive = self.orphans()
            if not alive:
                return found
            found = True
            for sig, grace in ((signal.SIGTERM, GRACE), (signal.SIGKILL, KILL_WAIT)):
                for pid in alive:
                    try:
                        os.kill(pid, sig)
                    except ProcessLookupError:
                        pass
                end = time.monotonic() + grace
                while alive and time.monotonic() < end:
                    self.reap_orphans()
                    alive = [p for p in alive if p in self.orphans()]
                    if alive:
                        time.sleep(0.05)
                if not alive:
                    break
            if alive:
                raise Stuck("processes it left behind outlived SIGKILL")
        raise Stuck("processes it left behind kept starting new ones")

    def reap(self):
        try:
            self.proc.wait(timeout=KILL_WAIT)
        except subprocess.TimeoutExpired:
            raise Stuck("its own process did not end after SIGKILL") from None


def stop_group(pgid, wait):
    """Without /proc: SIGTERM the gate's process group, give it GRACE seconds, then SIGKILL it and wait until it is
    gone. True when anything was still there to stop; Stuck when it outlives SIGKILL."""
    if not group_alive(pgid):
        return False
    for sig, grace in ((signal.SIGTERM, GRACE), (signal.SIGKILL, KILL_WAIT)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        end = time.monotonic() + grace
        while time.monotonic() < end:
            wait()
            if not group_alive(pgid):
                return True
            time.sleep(0.02)
    raise Stuck("processes in its group outlived SIGKILL")


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:          # the group id now belongs to someone else's processes: ours are gone
        return False
    return True


# -- Windows -------------------------------------------------------------------------------------------------------
# The gate is put in a Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, so every process it starts, also one whose
# parent has exited, belongs to the job and ends with it; the job's active-process count says whether a gate that
# exited left anything running. Limits: a process the gate starts in the moment between its start and its assignment
# to the job is outside it, and so is one created with CREATE_BREAKAWAY_FROM_JOB where the job allows it. When no job
# can be made (for example inside a job that forbids nesting), taskkill /F /T ends the gate's tree, which misses
# processes whose parent has already exited, and if taskkill is missing or fails, the gate's own process is killed.

class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                               "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                ("TotalPageFaultCount", ctypes.c_uint32), ("TotalProcesses", ctypes.c_uint32),
                ("ActiveProcesses", ctypes.c_uint32), ("TotalTerminatedProcesses", ctypes.c_uint32)]


JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_BASIC_ACCOUNTING = 1                 # JobObjectBasicAccountingInformation
JOB_EXTENDED_LIMITS = 9                  # JobObjectExtendedLimitInformation


def kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def declare(k):
    """argtypes and restype for the kernel32 calls, so handles aren't cut to 32 bits."""
    handle, dword, ptr, boolean = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int
    for name, args, res in (("CreateJobObjectW", [ptr, ctypes.c_wchar_p], handle),
                            ("SetInformationJobObject", [handle, ctypes.c_int, ptr, dword], boolean),
                            ("AssignProcessToJobObject", [handle, handle], boolean),
                            ("QueryInformationJobObject", [handle, ctypes.c_int, ptr, dword, ptr], boolean),
                            ("TerminateJobObject", [handle, ctypes.c_uint], boolean),
                            ("CloseHandle", [handle], boolean)):
        fn = getattr(k, name)
        fn.argtypes, fn.restype = args, res
    return k


class WindowsGate:
    def __init__(self, argv, **kw):
        self.k = declare(kernel32())
        self.proc = subprocess.Popen(argv, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200), **kw)
        self.pid = self.proc.pid
        self.job = None
        try:
            self.job = self.make_job()
        except BaseException:
            self.kill()
            raise

    def make_job(self):
        job = self.k.CreateJobObjectW(None, None)
        if not job:
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (not self.k.SetInformationJobObject(job, JOB_EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info))
                or not self.k.AssignProcessToJobObject(job, int(self.proc._handle))):
            self.k.CloseHandle(job)
            return None
        return job

    def active(self):
        info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        if not self.k.QueryInformationJobObject(self.job, JOB_BASIC_ACCOUNTING, ctypes.byref(info),
                                                ctypes.sizeof(info), None):
            return None
        return info.ActiveProcesses

    def wait(self, timeout):
        return wait_for_exit(self.proc, timeout)

    def kill(self):
        """The last resort when stop() itself failed: end the job, if it is still open, and the gate's own process."""
        if self.job is not None:
            self.k.CloseHandle(self.job)
            self.job = None
        self.proc.kill()

    def stop(self, exited):
        if self.job is None:
            left = self.taskkill(exited)
        else:
            try:
                active = self.active()
                left = bool(active) if active is not None else not exited
                if active != 0:
                    self.k.TerminateJobObject(self.job, 1)
                    end = time.monotonic() + KILL_WAIT
                    while self.active() and time.monotonic() < end:
                        time.sleep(0.05)
                    if self.active():
                        raise Stuck("processes in its job outlived the job's end")
            finally:
                self.k.CloseHandle(self.job)          # KILL_ON_JOB_CLOSE: closing ends anything still in it
                self.job = None
        try:
            self.proc.wait(timeout=KILL_WAIT)
        except subprocess.TimeoutExpired:
            raise Stuck("its own process did not end after it was killed") from None
        return left

    def taskkill(self, exited):
        """No job: taskkill /F /T ends the tree from the gate's own process, then a plain kill if that fails."""
        if exited:
            return False
        try:
            r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.pid)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            ok = r.returncode == 0
        except OSError:                  # taskkill missing (FileNotFoundError) or not runnable
            ok = False
        if not ok and self.proc.poll() is None:
            self.proc.kill()
        return True


def start_gate(argv, **kw):
    """The running gate, in a process group (POSIX) or a job (Windows) of its own."""
    return WindowsGate(argv, **kw) if os.name == "nt" else PosixGate(argv, **kw)


STOP_SIGNALS = [sig for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)) if sig is not None]


def gate_env(loom):
    """The environment a gate runs in: LOOM, LOOM_ROOT and PORT_KIT all name the Loom under test, so an exported
    LOOM_ROOT or PORT_KIT can't point both runs at the same Loom."""
    return dict(os.environ, LOOM=loom, LOOM_ROOT=loom, PORT_KIT=loom)


def run_gate(gate, loom, base, timeout, salt):
    """{"verdict", "exit", "counts", "states", "problem"} of one run of a gate with {loom} = loom. Everything the gate
    starts is stopped when it ends, times out, or repin is interrupted or fails; anything still running when it ends is
    a problem. A signal to repin is held for the whole of it (see Signals)."""
    SIGNALS.hold()
    try:
        run = held_gate(gate, loom, base, timeout, salt)
    except Stuck as stuck:
        SIGNALS.release(stuck=str(stuck))
        raise
    except BaseException:                        # an error of repin's own: it is raised, not a signal that also came
        SIGNALS.depth -= 1
        raise
    SIGNALS.release()
    return run


def held_gate(gate, loom, base, timeout, salt):
    argv = [x.replace(PLACEHOLDER, loom) for x in gate["argv"]]
    result = os.path.join(base, gate["result"]) if "result" in gate else None
    run = {"verdict": None, "exit": None, "counts": {}, "states": {}, "problem": None}
    name = gate["name"]
    refused = refused_result(result) if result else None
    if refused:
        run.update(verdict="NOT RUN", problem=refused)
        return run
    aside = set_aside(result) if result else None
    try:
        return finish_gate(run, name, argv, loom, base, timeout, gate, result, aside, salt)
    finally:
        if result:
            put_back(result, aside)


def finish_gate(run, name, argv, loom, base, timeout, gate, result, aside, salt):
    try:
        g = start_gate(argv, cwd=base, env=gate_env(loom), stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL if result else subprocess.PIPE,
                       stderr=subprocess.DEVNULL if result else subprocess.STDOUT)
    except (OSError, ValueError) as e:          # ValueError: an argument holding a NUL byte
        run.update(verdict="NOT RUN", problem=f"could not start: {getattr(e, 'strerror', None) or e}")
        return run
    printed = None
    try:
        if not result:
            printed = Output(g.proc.stdout)
            printed.start()
        exited = g.wait(timeout)
        left = g.stop(exited)
    except Stuck as stuck:
        raise Stuck(f"gate {name!r}: {stuck}") from None
    except BaseException as e:                   # an error of repin's own while the gate runs: stop it, then pass it on
        try:
            g.stop(False)
        except Stuck as stuck:
            raise Stuck(f"gate {name!r}: {stuck}") from e
        except BaseException:                    # stopping it the usual way is what fails
            g.kill()
        raise
    words = printed.finish() if printed else {}
    if not exited:                               # or repin got a signal: then run_gate raises it and drops this run
        run.update(verdict="TIMEOUT", problem=f"timed out after {timeout:g} s; its processes were stopped")
        return run
    if left:
        run["problem"] = "left processes running after it exited; they were stopped"
    rc = g.proc.returncode
    run["exit"] = rc
    if rc < 0:
        run.update(verdict=f"CRASH (signal {-rc})", problem=f"killed by signal {-rc}")
        return run
    run["verdict"] = "OK" if rc == 0 else f"FAIL (exit {rc})"
    if run["problem"]:
        return run
    if not result:
        run["states"] = {"(output)": words}
    elif not os.path.lexists(result):             # the old one was set aside: it can't stand in for this run
        run["problem"] = "did not rewrite its result" if aside else "wrote no result"
    elif not os.path.isfile(result):              # opening a named pipe would wait for ever
        run["problem"] = "wrote a result that is not a regular file"
    else:
        try:
            with open(result, encoding="utf-8") as f:
                doc = json.load(f)
            fields = gate.get("fields", [])
            run["counts"] = counts(doc, fields, salt)
            run["states"] = {shown(path, fields, salt): v for path, v in states(doc).items()}
        except (OSError, ValueError):
            run["problem"] = "result unreadable"
    return run


def short(verdict):
    return verdict.split(" (")[0] if verdict.startswith("FAIL") else verdict


def verdict_text(cur, cand):
    """FAIL (exit 1) -> FAIL (exit 2) keeps the exit codes; the short form only when it still shows the change."""
    if cur == cand:
        return short(cur)
    if short(cur) == short(cand):
        return f"{cur} -> {cand}"
    return f"{short(cur)} -> {short(cand)}"


def typed(v):
    """A count with its kind, so true and 1 differ (Python's True == 1 would hide that change)."""
    return (type(v) is bool, v)


def compare_runs(cur, cand):
    """[(field, before, after)] of the counts that differ (a count on one side only shows as None on the other)."""
    keys = sorted(set(cur["counts"]) | set(cand["counts"]))
    return [(k, cur["counts"].get(k), cand["counts"].get(k)) for k in keys
            if typed(cur["counts"].get(k)) != typed(cand["counts"].get(k))]


def fmt(v):
    """Every digit a float has (repr), so 0.1 and 0.10000001 never both print as 0.1."""
    return "none" if v is None else ("true" if v is True else "false" if v is False else repr(v)
                                     if isinstance(v, float) else str(v))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", required=True, help="the port's repin.json (schema loom.repin-config/1)")
    ap.add_argument("--current", required=True, help="the Loom folder the port uses now")
    ap.add_argument("--candidate", required=True, action="append", help="a Loom folder to compare (repeatable)")
    ap.add_argument("--timeout", type=float, default=1800.0, help="seconds per gate run (default 1800)")
    ap.add_argument("--json", help="write the report here (an ignored or untracked path)")
    a = ap.parse_args(argv)
    try:
        if a.timeout <= 0:
            raise UsageError("--timeout must be positive")
        gates = read_config(a.config)
        for d in [a.current] + a.candidate:
            if not os.path.isdir(d):
                raise UsageError(f"{d}: not a folder")
        if a.json:
            why = untracked_problem(a.json, what="the report holds counts from the port's own gates")
            if why:
                raise UsageError(why)
        looms = [os.path.realpath(d) for d in [a.current] + a.candidate]
        gate_cwd = os.path.dirname(os.path.abspath(a.config))
        for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep) if "PYTHONPATH" in os.environ else []:
            real = os.path.realpath(os.path.join(gate_cwd, entry))      # relative entries: from the gate's folder
            if any(real == d or real.startswith(d.rstrip(os.sep) + os.sep) for d in looms):
                raise UsageError("PYTHONPATH holds a folder inside the current or a candidate Loom, so both runs "
                                 "could import the same Loom; unset it or point it elsewhere")
    except UsageError as e:
        print(f"repin: {e}", file=sys.stderr)
        return 2
    SIGNALS.__init__()
    old = {sig: signal.signal(sig, SIGNALS.handler) for sig in STOP_SIGNALS
           if signal.getsignal(sig) is not signal.SIG_IGN}      # a caller that ignores one (nohup) keeps it ignored
    if hasattr(signal, "SIGCHLD"):               # waitid needs SIGCHLD at its default, even if the caller ignored it
        old[signal.SIGCHLD] = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    reaper = set_subreaper(True)
    if os.name == "posix" and not reaper:
        print("repin: leftover detection unavailable here (no child subreaper): a process a gate starts in a session "
              "of its own is not seen; each gate's own process group is still stopped", file=sys.stderr)
    try:
        return compare(a, gates)
    except Interrupted as e:
        print(f"repin: stopped by signal {e.signum}; the running gate's processes were stopped"
              if not e.stuck else f"repin: stopped by signal {e.signum}", file=sys.stderr)
        if e.stuck:
            print(f"repin: {e.stuck}; no further gate was started", file=sys.stderr)
        return 128 + e.signum
    except Stuck as e:
        print(f"repin: {e}; no further gate was started", file=sys.stderr)
        return 2
    finally:
        if reaper:
            set_subreaper(False)
        for sig, handler in old.items():
            signal.signal(sig, handler)
        SIGNALS.__init__()


def compare(a, gates):
    base = os.path.dirname(os.path.abspath(a.config))
    current = os.path.abspath(a.current)
    salt = secrets.token_bytes(16)
    cur_runs = {g["name"]: run_gate(g, current, base, a.timeout, salt) for g in gates}
    report = {"schema": REPORT_SCHEMA, "current": os.path.basename(current.rstrip(os.sep)), "candidates": []}
    changed = failed = failing = total = warned = skipped = 0
    many = len(a.candidate) > 1
    for i, cand_dir in enumerate(a.candidate, 1):
        cand_abs = os.path.abspath(cand_dir)
        label = os.path.basename(cand_abs.rstrip(os.sep))
        head = f"candidate {i} ({label}) " if many else ""
        rows = []
        for g in gates:
            cur, cand = cur_runs[g["name"]], run_gate(g, cand_abs, base, a.timeout, salt)
            diffs = compare_runs(cur, cand)
            problems = [f"{side}: {r['problem']}" for side, r in (("current", cur), ("candidate", cand))
                        if r["problem"]]
            total += 1
            moves = [] if problems else state_changes(cur, cand)
            worse = [(path, was, now) for path, was, now in moves if is_worse(was, now)]
            skips = [] if problems else skipped_on_both(cur, cand)
            for path, was, now in worse:
                print(f"WARNING {head}{g['name']}: {path} said {say(was)}, now {say(now)}")
            for path in skips:
                print(f"SKIPPED {head}{g['name']}: {path} says SKIP on both sides (current {say(cur['states'][path])}; "
                      f"candidate {say(cand['states'][path])})")
            warned += bool(worse)
            skipped += bool(skips)
            moved = cur["verdict"] != cand["verdict"] or bool(diffs) or bool(moves)
            both = not problems and cur["verdict"] != "OK" and cand["verdict"] != "OK"
            if problems:
                failed += 1
            elif moved:
                changed += 1
            if both:
                failing += 1
            changes = [f"{k} {fmt(x)} -> {fmt(y)}" for k, x, y in diffs] + \
                      [f"{path} {say(was)} -> {say(now)}" for path, was, now in moves]
            if len(changes) > SHOWN_CHANGES:
                changes[SHOWN_CHANGES:] = [f"and {len(changes) - SHOWN_CHANGES} more"]
            changes = ", ".join(changes)
            verdict = verdict_text(cur["verdict"], cand["verdict"])
            if problems:
                print(f"{head}{g['name']}: {verdict} FAILED ({'; '.join(problems)})" +
                      (f" ({changes})" if changes else ""))
            elif moved:
                print(f"{head}{g['name']}: {verdict}" + (" (failing on both)" if both else "") +
                      (f" ({changes})" if changes else ""))
            elif both:
                print(f"{head}{g['name']}: {cur['verdict']} on both, unchanged (failing on both)")
            rows.append({"name": g["name"], "current": {k: cur[k] for k in ("verdict", "exit", "counts", "problem")},
                         "candidate": {k: cand[k] for k in ("verdict", "exit", "counts", "problem")},
                         "changed": moved, "failed": bool(problems), "failing_on_both": both,
                         "changes": [{"field": k, "from": x, "to": y} for k, x, y in diffs],
                         "states": [{"field": path, "from": was, "to": now} for path, was, now in moves],
                         "warning": bool(worse), "skipped_on_both": skips})
        report["candidates"].append({"label": label, "gates": rows})
    skip_tail = f"; skipped on both: {skipped}" if skipped else ""
    tail = (f"; with a warning: {warned}" if warned else "") + \
        (f"; failing on both: {failing}" if failing else "") + skip_tail
    if failed:
        line = f"REPIN FAILED {failed} of {total} gate runs" + (f"; {changed} changed" if changed else "") + tail
    elif changed:
        line = f"REPIN CHANGED {changed} of {total} gate runs" + tail
    elif failing:
        line = f"REPIN FAILING ON BOTH {failing} of {total} gate runs" + skip_tail
    elif skipped:
        line = f"REPIN SKIPPED ON BOTH {skipped} of {total} gate runs"
    else:
        line = f"REPIN NO CHANGES {total} gate runs"
    report.update(changed=changed, failed=failed, failing_on_both=failing, warnings=warned, skipped_on_both=skipped,
                  total=total, result=line)
    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, sort_keys=True)
            f.write("\n")
    print(line)
    return 1 if failed or changed or failing or skipped else 0


if __name__ == "__main__":
    sys.exit(main())
