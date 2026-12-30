#!/usr/bin/env python3
"""Record what the carried spu_fesd helper does under x86 DAZ mode. fesd widens the singles in SPU words 0 and 2 to
two doubles with a host float-to-double conversion, and on x86 that conversion reads a subnormal single as zero when
the thread's MXCSR has DAZ (bit 6) set. fesd_daz.c runs the helper on 15 edge-case singles (zeros, the smallest and
largest subnormals, the smallest normals, two plain normals, infinities and NaNs), once with DAZ clear and once with
it set, FTZ clear both times, built with clang (or $CC, which may carry a launcher such as "ccache clang") at -O2
without fast math. Each sample puts one input in word 0 and the next row's input in word 2, so each result
doubleword is checked against the input of its own word. No game code or data.

    python3 lift/spu/exec_spu_fesd.py [--table]

The GOLDEN table below is the helper's measured behaviour on an x86 host with the flake's clang 21, not a claim about
what SPU hardware returns: a change in either direction fails until the table is updated on purpose. The compiler's
version line is printed first ("SPUFESD CC ..."), so a run with another compiler shows. Checked too: MXCSR at start
has DAZ and FTZ clear (no fast-math start-up code), the MXCSR read back after each conversion holds the control bits
the run set, and every input that is not subnormal gives the same result with DAZ off and on (the must-agree control).
Three planted faults, each a build of its own, must be caught: a DAZ-on run that leaves DAZ clear must fail exactly
the subnormal inputs, and a copy of the helper that reads word 0 for both doublewords, or swaps them, must fail.
The program's output is parsed strictly: an empty, unknown or malformed line, a missing row or start line, or a SKIP
on an x86 machine or from only some builds is a failure. --table prints the measured table. Each compile and run
has a time limit and runs in its own process group, which is stopped (TERM, then KILL, every wait bounded) on a
timeout, a KeyboardInterrupt, or a SIGTERM or SIGHUP to this script, which then prints SPUFESD FAIL and exits 1.
Prints "SPUFESD PASS ...", "SPUFESD SKIP ..." (only on a machine that is not x86) or "SPUFESD FAIL <reason>"; exit 0
only on PASS or SKIP, 1 on FAIL, 2 on usage errors.
"""
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.join(HERE, "ps3recomp")
SOURCE = os.path.join(HERE, "fesd_daz.c")
DAZ, FTZ, FLAGS = 0x0040, 0x8000, 0x003F
X86 = {"x86_64", "amd64", "x64", "i386", "i486", "i586", "i686", "x86"}
BUILD_TIMEOUT, RUN_TIMEOUT = 300, 60

# input single bits -> (result with DAZ off, result with DAZ on), the 64-bit double of the input's doubleword.
# Measured on x86-64 with the flake's clang 21; it records today's behaviour only.
GOLDEN = {
    0x00000000: (0x0000000000000000, 0x0000000000000000),   # +0
    0x80000000: (0x8000000000000000, 0x8000000000000000),   # -0
    0x00000001: (0x36A0000000000000, 0x0000000000000000),   # smallest subnormal: 2^-149, or +0 under DAZ
    0x80000001: (0xB6A0000000000000, 0x8000000000000000),   # -2^-149, or -0 under DAZ
    0x007FFFFF: (0x380FFFFFC0000000, 0x0000000000000000),   # largest subnormal, or +0 under DAZ
    0x807FFFFF: (0xB80FFFFFC0000000, 0x8000000000000000),   # its negative, or -0 under DAZ
    0x00800000: (0x3810000000000000, 0x3810000000000000),   # smallest normal, 2^-126
    0x80800000: (0xB810000000000000, 0xB810000000000000),
    0x3F800000: (0x3FF0000000000000, 0x3FF0000000000000),   # 1.0
    0xC0200000: (0xC004000000000000, 0xC004000000000000),   # -2.5
    0x7F800000: (0x7FF0000000000000, 0x7FF0000000000000),   # +inf
    0xFF800000: (0xFFF0000000000000, 0xFFF0000000000000),   # -inf
    0x7FC00000: (0x7FF8000000000000, 0x7FF8000000000000),   # quiet NaN
    0x7F800001: (0x7FF8000020000000, 0x7FF8000020000000),   # signalling-pattern NaN: quieted by the host
    0xFFC00001: (0xFFF8000020000000, 0xFFF8000020000000),   # quiet NaN with payload, sign kept
}
SUBNORMAL = {0x00000001, 0x80000001, 0x007FFFFF, 0x807FFFFF}
INPUTS = [0x00000000, 0x80000000, 0x00000001, 0x80000001, 0x007FFFFF, 0x807FFFFF, 0x00800000, 0x80800000,
          0x3F800000, 0xC0200000, 0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFC00001]

# The planted helper faults: copies of the carried header whose spu_fesd reads the wrong words.
FESD = ("static inline u128 spu_fesd(u128 a) { u128 r; memset(&r,0,sizeof r); "
        "for(int i=0;i<2;i++) spu__dset(&r,i,(double)a._f32[i*2]); return r; }")
HELPER_PLANTS = {"word0": "(double)a._f32[0]", "swap": "(double)a._f32[2-i*2]"}
BUILDS = ("real", "daz", "word0", "swap")
# start MXCSR; row: word 0 input, word 2 input, DAZ off x2, DAZ on x2, MXCSR set off/on, MXCSR read back off/on.
ROW_WIDTHS = (8, 8, 16, 16, 16, 16, 8, 8, 8, 8)


class Bad(Exception):
    """A failure with its reason: SPUFESD FAIL <reason>."""


class Stuck(Bad):
    """A child that outlived SIGKILL. No further build is started."""


def compiler(env=None):
    """$CC as an argument list (it may carry a launcher), clang by default."""
    try:
        argv = shlex.split((os.environ if env is None else env).get("CC") or "")
    except ValueError as e:
        raise Bad(f"bad CC: {e}") from e
    return argv or ["clang"]


class Held:
    """While a child exists, SIGINT, SIGTERM and SIGHUP to this script are only noted; on leaving, the child being gone,
    the first one is raised again with its own handler back in place. Entered before the child starts, so there is no
    moment at which a signal could leave it running. A signal the caller ignores stays ignored."""

    def __enter__(self):
        self.got, self.old = None, {}
        if threading.current_thread() is threading.main_thread():     # only it may set handlers, and only it gets them
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                sig = getattr(signal, name, None)
                if sig is not None and signal.getsignal(sig) not in (None, signal.SIG_IGN):
                    self.old[sig] = signal.signal(sig, self.note)
        return self

    def note(self, signum, frame):
        if self.got is None:
            self.got = signum

    def __exit__(self, kind, error, trace):
        for sig, handler in self.old.items():
            signal.signal(sig, handler)
        if self.got is not None and not isinstance(error, Stuck):     # a child that cannot be stopped is said first
            signal.raise_signal(self.got)


def wait_output(proc, timeout, held):
    """communicate(), or None once the time limit has passed or a signal was noted."""
    end = time.monotonic() + timeout
    while held.got is None:
        left = end - time.monotonic()
        try:
            return proc.communicate(timeout=max(0.0, min(0.2, left)))
        except subprocess.TimeoutExpired:
            if left <= 0.2:
                break
    return None


def stop_group(proc):
    """Stops PROC and everything it started in its process group: TERM, a short wait, then KILL, every wait bounded.
    Returns False if PROC itself is still there after the KILL (a process in uninterruptible sleep), else True. Called
    inside Held, so a second SIGTERM cannot leave a process that ignores TERM running. On Windows only the process
    itself is killed (proc.kill()); a child that a compiler launcher started there may outlive it."""
    if os.name == "nt":
        proc.kill()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            return False
        return True
    pgid = proc.pid  # start_new_session: the process leads its own group
    exited = False
    for sig, grace in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        try:
            proc.wait(timeout=grace)
            exited = True
        except subprocess.TimeoutExpired:
            continue
        try:
            os.killpg(pgid, 0)  # an orphaned child of the launcher may still be in the group
        except ProcessLookupError:
            return True
    return exited


def close_pipes(proc):
    for pipe in (proc.stdout, proc.stderr):
        if pipe:
            pipe.close()


def run_bounded(cmd, timeout, what):
    """subprocess.run for a command that may start children (a compiler launcher such as ccache): it runs in a new
    session (a new process group on Windows), so the terminal's SIGINT and SIGHUP no longer reach it. The whole group
    is therefore stopped here whenever the wait ends early: on a timeout (raises Bad), on a SIGINT, SIGTERM or SIGHUP
    to this script (raised again once the group has ended, see Held), and on any exception while waiting. No wait is
    unbounded: a process that outlives SIGKILL raises Stuck, its pipes closed, and is not waited for."""
    kw = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
          else {"start_new_session": True})
    with Held() as held:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)
        done = None
        try:
            done = wait_output(proc, timeout, held)
        finally:
            if done is None:
                try:
                    stopped = stop_group(proc)
                finally:
                    close_pipes(proc)
                if not stopped:
                    raise Stuck(f"child {proc.pid} did not exit after SIGKILL") from None
    if done is None and held.got is not None:   # the caller's own handler returned
        raise Stopped(signal.Signals(held.got).name)
    if done is None:
        raise Bad(f"{what} ran past its {timeout} s limit; its process group was stopped")
    return subprocess.CompletedProcess(cmd, proc.returncode, *done)


class Stopped(BaseException):
    """Raised by the SIGTERM and SIGHUP handlers, so run_bounded stops the running group before main exits."""


def on_signal(signum, frame):
    raise Stopped(signal.Signals(signum).name)


def cc_version(cc):
    p = run_bounded(cc + ["--version"], BUILD_TIMEOUT, f"{' '.join(cc)} --version")
    first = (p.stdout.strip().splitlines() or [""])[0]
    if p.returncode != 0 or not first:
        raise Bad(f"{' '.join(cc)} --version failed ({p.returncode})")
    return first


def plant_tree(tmp, name):
    """A copy of the carried headers with spu_fesd changed for the planted fault NAME."""
    tree = os.path.join(tmp, name, "tree")
    for sub in ("runtime", "include"):
        shutil.copytree(os.path.join(TREE, sub), os.path.join(tree, sub))
    helpers = os.path.join(tree, "runtime", "spu", "spu_helpers.h")
    with open(helpers, encoding="utf-8") as f:
        text = f.read()
    if text.count(FESD) != 1:
        raise Bad("the planted helper fault's spu_fesd line is not in spu_helpers.h once")
    with open(helpers, "w", encoding="utf-8") as f:
        f.write(text.replace(FESD, FESD.replace("(double)a._f32[i*2]", HELPER_PLANTS[name])))
    return tree


def build(tmp, name, cc, machine):
    out = os.path.join(tmp, name)
    os.makedirs(out, exist_ok=True)
    tree = plant_tree(tmp, name) if name in HELPER_PLANTS else TREE
    exe = os.path.join(out, "fesd_daz")
    cmd = cc + ["-std=gnu11", "-O2", "-ffp-contract=off", "-fno-fast-math", "-w",
                "-I", tree, "-I", os.path.join(tree, "runtime"), "-I", os.path.join(tree, "include"),
                SOURCE, "-o", exe, "-lm"]
    if machine.lower() in X86:
        cmd[len(cc):len(cc)] = ["-msse4.1"]   # the carried helpers' vector path, as the port builds them
    if name == "daz":
        cmd[len(cc):len(cc)] = ["-DPLANT_SKIP_DAZ"]
    p = run_bounded(cmd, BUILD_TIMEOUT, f"build {name}")
    if p.returncode != 0:
        raise Bad(f"build {name} failed: {p.stderr.strip()[-1200:]}")
    return exe


def run(exe, name):
    p = run_bounded([exe], RUN_TIMEOUT, f"run {name}")
    if p.returncode != 0:
        raise Bad(f"run {name} failed ({p.returncode}): {p.stderr.strip()[-400:]}")
    return p.stdout


def hexfield(text, width, what):
    if not re.fullmatch(r"[0-9a-f]{%d}" % width, text):
        raise Bad(f"{what}: field {text[:20]!r} is not {width} hex digits")
    return int(text, 16)


def parse(text, machine, name="real"):
    """None for a SKIP (only allowed off x86), else (MXCSR at start, rows in INPUTS order)."""
    x86 = machine.lower() in X86
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) == 1 and lines[0].startswith("SKIP "):
        if x86:
            raise Bad(f"{name}: the program skipped on an x86 machine ({machine})")
        return None
    if not x86:
        raise Bad(f"{name}: not an x86 machine ({machine or 'unknown'}), yet the program did not skip")
    start, rows = None, []
    for ln in lines:
        fields = ln.split(" ")
        if fields[0] == "start" and len(fields) == 2:
            if start is not None:
                raise Bad(f"{name}: two start lines")
            start = hexfield(fields[1], 8, f"{name} start")
        elif fields[0] == "row" and len(fields) == 1 + len(ROW_WIDTHS):
            v = [hexfield(f, w, f"{name} row") for f, w in zip(fields[1:], ROW_WIDTHS)]
            rows.append({"in": (v[0], v[1]), "off": (v[2], v[3]), "on": (v[4], v[5]), "set": (v[6], v[7]),
                         "back": (v[8], v[9])})
        elif not ln:
            raise Bad(f"{name}: an empty line in the program's output")
        else:
            raise Bad(f"{name}: unrecognised or malformed line {ln[:60]!r}")
    if start is None:
        raise Bad(f"{name}: no start line")
    n = len(INPUTS)
    if [r["in"] for r in rows] != [(INPUTS[k], INPUTS[(k + 1) % n]) for k in range(n)]:
        raise Bad(f"{name}: the rows are not the listed inputs in order")
    return start, rows


def check(start, rows, golden):
    """Problems as (kind, input or None, text); kind is golden, control or table."""
    bad = []
    if start & (DAZ | FTZ):
        bad.append(("control", None, f"MXCSR at start is {start:08x}, DAZ or FTZ set before the test set it"))
    for row in rows:
        x0 = row["in"][0]
        set_off, set_on = row["set"]
        if set_off & (DAZ | FTZ) or (set_on & (DAZ | FTZ)) != DAZ or set_on & ~DAZ != set_off:
            bad.append(("control", x0, f"{x0:08x}: modes set {set_off:08x} and {set_on:08x} are not DAZ off and on"))
        for mode, want, back in (("off", set_off, row["back"][0]), ("on", set_on, row["back"][1])):
            if back & ~FLAGS != want & ~FLAGS:
                bad.append(("control", x0, f"{x0:08x}: DAZ {mode} read back MXCSR {back:08x}, set {want:08x}"))
        for lane in (0, 1):
            x, off, on = row["in"][lane], row["off"][lane], row["on"][lane]
            if x not in SUBNORMAL and off != on:
                bad.append(("control", x, f"{x:08x} in word {2 * lane}: not subnormal, yet DAZ off and on differ"))
            if x not in golden:
                bad.append(("table", x, f"{x:08x}: no golden row"))
            elif (off, on) != golden[x]:
                g = golden[x]
                bad.append(("golden", x, f"{x:08x} in word {2 * lane}: got off {off:016x} on {on:016x}, "
                                         f"golden off {g[0]:016x} on {g[1]:016x}"))
    return bad


def table(start, rows):
    out = [f"MXCSR at start {start:08x}", "input     DAZ off           DAZ on            MXCSR off MXCSR on"]
    for row in rows:
        out.append(f"{row['in'][0]:08x}  {row['off'][0]:016x}  {row['on'][0]:016x}  "
                   f"{row['back'][0]:08x}  {row['back'][1]:08x}")
    return out


def evaluate(outputs, machine, show_table=False, not_built=()):
    """Judges the builds' outputs; returns (lines to print, exit code). NOT_BUILT: reasons a planted build failed;
    the real build is still judged."""
    names = [name for name in BUILDS if name in outputs]
    try:
        if "real" not in names:
            raise Bad("no output from the real build")
        parsed = {name: parse(outputs[name], machine, name) for name in names}
    except Bad as e:
        return [f"SPUFESD FAIL {e}"], 1
    skipped = [name for name in names if parsed[name] is None]
    if skipped:
        if len(skipped) != len(BUILDS):
            return [f"SPUFESD FAIL only some builds skipped: {' '.join(skipped)}"], 1
        return [f"SPUFESD SKIP not x86 ({machine or 'unknown'}): MXCSR's DAZ and FTZ bits are x86 only"], 0
    start, rows = parsed["real"]
    lines = table(start, rows) if show_table else []
    bad = [text for _, _, text in check(start, rows, GOLDEN)] + list(not_built)
    # Plant: DAZ never set. Exactly the subnormal inputs must leave the golden table, and the read-back must show it.
    planted = check(*parsed["daz"], GOLDEN) if "daz" in parsed else [("table", None, "")]
    moved = {x for kind, x, _ in planted if kind == "golden"}
    if "daz" in parsed and moved != SUBNORMAL:
        bad.append("the planted skipped DAZ changed inputs " + (" ".join(f"{x:08x}" for x in sorted(moved)) or "none")
                   + ", not exactly the subnormal ones")
    if "daz" in parsed and not any(kind == "control" and "read back" in text for kind, _, text in planted):
        bad.append("the planted skipped DAZ was not seen in the MXCSR read-back")
    # Plants: the helper reads word 0 for both doublewords, or swaps them.
    for name, what in (("word0", "reads word 0 for both doublewords"), ("swap", "swaps the doublewords")):
        if name in parsed and not any(kind == "golden" for kind, _, _ in check(*parsed[name], GOLDEN)):
            bad.append(f"the planted helper fault ({what}) was not detected")
    lines += [f"SPUFESD FAIL {b}" for b in bad]
    if bad:
        return lines, 1
    lines.append(f"SPUFESD PASS rows={len(rows)} doublewords={2 * len(rows)} "
                 "controls=start,read-back,non-subnormal-agree plants=daz,word0,swap")
    return lines, 0


def main(argv):
    if argv not in ([], ["--table"]):
        print("usage: exec_spu_fesd.py [--table]", file=sys.stderr)
        return 2
    machine = platform.machine()
    stops = [getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)]
    old = {sig: signal.signal(sig, on_signal) for sig in stops}
    tmp = tempfile.mkdtemp(prefix="loom-spufesd-")
    outputs, not_built = {}, []
    try:
        cc = compiler()
        print(f"SPUFESD CC {cc_version(cc)}")
        for name in BUILDS:
            try:
                outputs[name] = run(build(tmp, name, cc, machine), name)
            except Bad as e:
                if name == "real" or isinstance(e, Stuck):
                    raise
                not_built.append(f"the planted build {name} did not run: {e}")
    except (Bad, OSError, subprocess.TimeoutExpired) as e:
        print(f"SPUFESD FAIL {type(e).__name__ + ': ' if not isinstance(e, Bad) else ''}{e}")
        return 1
    except Stopped as e:
        print(f"SPUFESD FAIL stopped by {e}; the running command's process group was stopped")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for sig, handler in old.items():
            signal.signal(sig, handler)
    lines, rc = evaluate(outputs, machine, "--table" in argv, not_built)
    for ln in lines:
        print(ln)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
