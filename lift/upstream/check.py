#!/usr/bin/env python3
"""Check a newer ps3recomp commit against Loom's carried lifters, offline and read-only.

    python3 lift/upstream/check.py --toolkit PS3RECOMP_CHECKOUT --candidate FULL_COMMIT_ID --json OUT.json
                                   [--log OUT.log] [--root LOOM_ROOT]

PS3RECOMP_CHECKOUT is a local ps3recomp git repository that already holds both the pinned base commit (the `toolkit`
line of lift/ppu/PINNED.txt and lift/spu/PINNED.txt) and the candidate. Nothing is fetched: every git command and
every child tool runs with the caller's GIT_* environment removed, no system or global git config, lazy fetching off
and every transport refused, so a missing object is an error, never a download. Only the trees the run reads are
named as safe.directory (exact resolved paths, never "*"), so they may belong to another user; any other tree such
as that is still refused as dubious. The candidate must be a full commit
id; a branch, tag or short id is refused, because a name can move. Nothing is written into the checkout or into Loom:
the work runs in a temporary folder, which must lie outside both trees, and --json and --log must lie outside both
trees, outside the checkouts that enclose them (a linked worktree's main checkout included) and outside the git
checkout this script is in, if it is in one (a folder holding .git that git cannot read is invalid input). Paths
are compared case-folded on Windows and macOS. Children get a TMPDIR inside the run's own temporary folder.

Steps:
1. The base: both PINNED.txt files name the same commit; each lifter's `pinned.py` passes (the carried files and
   patches are the recorded ones); `lift/ppu/pin_series.py --compare` rebuilds each carried tree from the base and
   the series and finds every listed file the same, created files included; and each carried LICENSE is the base's.
   Both tools run as they do from the command line; a zero exit and their own OK line are both needed.
2. The paths: every path either lifter lists (files.txt, plus LICENSE) is compared between the base and the
   candidate and classed unchanged, changed, added, missing or created (absent from both commits; a patch of the
   series creates it). A missing path makes the candidate incompatible (missing_input), and so does a changed
   LICENSE (license_changed: the licence is a pinned carried file). Files no lifter lists are not looked at.
3. The replay: each lifter's whole series, in order, on the candidate's files, in a clean temporary folder per
   lifter, with pin_series.py's patch functions (its `git apply` call, run here under a time limit). At the first
   patch that fails, the rest are `not_run`; the other lifter still runs. A failed patch that applies in reverse gets
   the hint `reverse_applies` (the candidate may already hold that change); it is a hint for review only and the
   patch still counts as failed.

Every child runs in a new session (a new process group on Windows) under a time limit; on a timeout its whole group is
stopped (TERM, a short wait, then KILL; on Windows only the child itself is killed) and the run is invalid.

The JSON (schema loom.upstream-check/1) has sorted keys and holds no timestamps, absolute paths or git message text,
so the same inputs give the same bytes anywhere. The full log (tool output, git messages) goes to --log only.
A compatible verdict says only that the series applies; the lifted output still needs its tests.

Prints one line, "UPSTREAM COMPATIBLE ...", "UPSTREAM INCOMPATIBLE ...", "UPSTREAM INVALID ..." or, for an unexpected
error, "UPSTREAM ERROR <type>: <message>" (no report is written then). A KeyboardInterrupt, or SIGTERM or SIGHUP to
this script ("UPSTREAM ERROR stopped by SIG...", exit 2, no report), stops the running child's group first; a child
that outlives SIGKILL gives "UPSTREAM ERROR child <pid> did not exit after SIGKILL", exit 2, and is not waited for.
Exit 0 compatible, 1 incompatible (a patch fails, a needed file is missing at the candidate, the licence changed),
2 invalid input or an infrastructure error (an absent or unreadable object, a base that does not verify, an output or
temporary path inside a source tree, a time limit, an unexpected error). Standard library only.
"""
import argparse
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True  # loading pin_series.py must leave no __pycache__ in Loom's tree

SCHEMA = "loom.upstream-check/1"
CPUS = ("ppu", "spu")
TAG = "loom"  # the series' folder tag: <cpu>/patches
LOOM = Path(__file__).resolve().parents[2]
FULL_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
GIT_TIMEOUT, TOOL_TIMEOUT = 600, 1800
# The only GIT_* variables a child sees. Lazy fetching off; GIT_ALLOW_PROTOCOL names no real protocol, and
# protocol.allow=never (through GIT_CONFIG_COUNT) refuses every transport as well; no system config, and the global
# config is an empty file of this run (GIT_CONFIG_GLOBAL); no replace refs, no optional locks, no prompts. After
# protocol.allow, GIT_CONFIG_COUNT carries one safe.directory entry per tree the run reads (see safe_directories).
GIT_ENV = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "loom-no-protocol", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.allow", "GIT_CONFIG_VALUE_0": "never"}
MAX_SAFE = 6  # the toolkit, Loom's root and this script's checkout, each with a main checkout if it is a worktree
GIT_ALLOWED = (frozenset(GIT_ENV) | {"GIT_CONFIG_GLOBAL"}
               | {f"GIT_CONFIG_{kv}_{i}" for kv in ("KEY", "VALUE") for i in range(1, 1 + MAX_SAFE)})
# This run's empty global config, temporary folder, the children's TMPDIR inside it, and its safe.directory paths.
_run = {"global_config": None, "tmp": None, "child_tmp": None, "safe": ()}


class Invalid(Exception):
    """Invalid input or an infrastructure error: exit 2."""


class Stuck(Exception):
    """A child that outlived SIGKILL (uninterruptible sleep): UPSTREAM ERROR <message>, exit 2, no report."""


class Stopped(BaseException):
    """Raised by the SIGTERM and SIGHUP handlers, so the running child's group is stopped before the run ends."""


def on_signal(signum, frame):
    raise Stopped(signal.Signals(signum).name)


def child_env():
    """The environment of every child: the caller's without any GIT_* variable, plus GIT_ENV, this run's
    safe.directory entries, and during a run a TMPDIR inside the run's own temporary folder (a child stopped on its
    time limit cannot remove what it made there, so the run removes it with its own folder)."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_ENV)
    env["GIT_CONFIG_GLOBAL"] = _run["global_config"] or os.devnull
    n = int(GIT_ENV["GIT_CONFIG_COUNT"])
    for i, path in enumerate(_run["safe"], start=n):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = "safe.directory", path
    env["GIT_CONFIG_COUNT"] = str(n + len(_run["safe"]))
    if _run["child_tmp"]:
        for name in ("TMPDIR", "TEMP", "TMP"):
            env[name] = _run["child_tmp"]
    return env


def main_checkout(path):
    """For a linked worktree (its .git is a file naming its git folder), the main checkout: the parent of the common
    git folder when that folder is named .git. None otherwise. Read from the files, since git itself may refuse the
    tree before safe.directory names it."""
    try:
        text = (path / ".git").read_text(encoding="utf-8").strip() if (path / ".git").is_file() else ""
        if not text.startswith("gitdir: "):
            return None
        gitdir = path / text[len("gitdir: "):]  # an absolute path replaces PATH
        common = gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    common = common.resolve()
    return common.parent if common.name == ".git" else None


def safe_directories(root, toolkit):
    """The exact resolved paths git may read although another user owns them: the toolkit, Loom's root and this
    script's checkout, and for a linked worktree among them its main checkout. Never "*": any other tree owned by
    another user is still refused as dubious. Passed as command-scope config (GIT_CONFIG_COUNT), which git honours
    for safe.directory, so the empty global config stays empty."""
    paths = []
    for tree in (toolkit, root, LOOM):
        tree = Path(tree).resolve()
        for p in (tree, main_checkout(tree)):
            if p is not None:
                s = p.as_posix() if os.name == "nt" else str(p)
                if s not in paths:
                    paths.append(s)
    return tuple(paths)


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
    """Stops PROC and everything in its process group: TERM, a short wait, then KILL, every wait bounded. Returns
    False if PROC itself is still there after the KILL (a process in uninterruptible sleep), else True. Called inside
    Held, so a second SIGTERM cannot leave a child that ignores TERM running. On Windows only the process itself is
    killed (proc.kill()); a child it started may outlive it there."""
    if os.name == "nt":
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return False
        return True
    pgid = proc.pid  # start_new_session: the child leads its own group
    exited = False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        try:
            proc.wait(timeout=2)
            exited = True
        except subprocess.TimeoutExpired:
            continue
        try:
            os.killpg(pgid, 0)  # an orphaned grandchild may still be in the group
        except ProcessLookupError:
            return True
    return exited


def close_pipes(proc):
    for pipe in (proc.stdout, proc.stderr):
        if pipe:
            pipe.close()


def run_bounded(cmd, timeout, what, cwd=None):
    """Runs CMD in a new session with the clean environment; bytes out. A child in its own session no longer gets the
    terminal's SIGINT or SIGHUP, so its whole group is stopped here whenever the wait ends early: on a timeout
    (Invalid), on a SIGINT, SIGTERM or SIGHUP to this script (raised again once the group has ended, see Held), and on
    any exception while waiting. No wait is unbounded: a child that outlives SIGKILL raises Stuck, its pipes closed,
    and is not waited for."""
    kw = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
          else {"start_new_session": True})
    with Held() as held:
        try:
            proc = subprocess.Popen([str(c) for c in cmd], cwd=cwd, env=child_env(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
        except OSError as e:
            raise Invalid(f"{what} did not run: {type(e).__name__}") from e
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
        raise Invalid(f"{what} ran past its time limit ({timeout} s); its process group was stopped")
    return subprocess.CompletedProcess(cmd, proc.returncode, *done)


def git(repo, *args):
    """git -C REPO ARGS, bytes out; returns the CompletedProcess (a git failure is the caller's to judge)."""
    return run_bounded(["git", "-C", str(repo)] + list(args), GIT_TIMEOUT, f"git {args[0]}")


def run_tool(argv, log):
    """Runs a Loom tool as from the command line; returns (exit code, stdout lines)."""
    r = run_bounded([sys.executable, "-I", "-B"] + list(argv), TOOL_TIMEOUT, Path(argv[0]).name)
    out, err = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    log.append(f"$ {' '.join(str(a) for a in argv)}\n{out}{err}exit {r.returncode}")
    return r.returncode, out.splitlines()


def apply_argv(patch, includes, extra=()):
    """pin_series.git_apply's command (test_check.py holds the two equal)."""
    return (["git", "apply", "--whitespace=nowarn"] + list(extra) + [f"--include={f}" for f in includes]
            + [patch])


def git_apply(tree, patch, includes, extra=()):
    r = run_bounded(apply_argv(patch, includes, extra), GIT_TIMEOUT, "git apply", cwd=tree)
    text = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    return r.returncode == 0, text.splitlines()[:1]


def parse_pinned(rc, lines):
    """pinned.py's result: ok needs exit 0 and its own "PINNED OK" line."""
    last = lines[-1] if lines else ""
    return {"ok": rc == 0 and last.startswith("PINNED OK"), "exit": rc,
            "differs": sum(1 for ln in lines if ln.startswith("PINNED differs: "))}


SHA_LINE = re.compile(r"([0-9a-f]{64})  (.+)")


def parse_pin_series(rc, lines):
    """pin_series.py's result: ok needs exit 0, its own "PIN-SERIES OK" line and every --compare file the same."""
    verdict, patches, files = "", {}, {}
    for ln in lines:
        if ln.startswith("PIN-SERIES "):
            verdict = ln
        elif ln.startswith("probe "):
            continue
        else:
            head, _, state = ln.partition("\t")
            m = SHA_LINE.fullmatch(head)
            if m:
                files[m.group(2)] = state or "built"
            elif state:
                patches[head.split(":", 1)[-1]] = ("applied" if state == "applied" else
                                                   "no_lifter_file" if state == "no lifter file" else "failed")
    ok = rc == 0 and verdict.startswith("PIN-SERIES OK") and all(v in ("same", "built") for v in files.values())
    return {"ok": ok, "exit": rc, "applied": sum(1 for v in patches.values() if v == "applied"),
            "differs": sorted(f for f, v in files.items() if v != "same"), "files": len(files)}


class Lifter:
    """One carried lifter's record: lift/<cpu>/{PINNED.txt, files.txt, series.txt, patches/, ps3recomp/}."""

    def __init__(self, root, cpu, ps):
        self.cpu, self.dir = cpu, root / "lift" / cpu
        try:
            text = (self.dir / "PINNED.txt").read_text(encoding="utf-8")
            self.files = ps.read_list(str(self.dir / "files.txt"))
            entries = ps.read_list(str(self.dir / "series.txt"))
        except (OSError, UnicodeError) as e:
            raise Invalid(f"lift/{cpu}: {type(e).__name__} reading its record") from e
        base = [ln.split()[1] for ln in text.splitlines() if ln.startswith("toolkit ") and len(ln.split()) == 2]
        if len(base) != 1 or not FULL_ID.fullmatch(base[0]):
            raise Invalid(f"lift/{cpu}/PINNED.txt: no single full toolkit commit")
        self.base = base[0]
        self.series = []
        for e in entries:
            parts = e.split()
            if len(parts) != 2 or parts[0] != TAG:
                raise Invalid(f"lift/{cpu}/series.txt: line {e!r} is not '{TAG} <file>'")
            p = self.dir / "patches" / parts[1]
            if not p.is_file():
                raise Invalid(f"lift/{cpu}/series.txt: patch {parts[1]} is missing")
            self.series.append((parts[1], str(p)))


def load_pin_series(root):
    path = root / "lift" / "ppu" / "pin_series.py"
    spec = importlib.util.spec_from_file_location("loom_upstream_pin_series", path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except (OSError, SyntaxError, ImportError) as e:
        raise Invalid(f"lift/ppu/pin_series.py cannot be loaded: {type(e).__name__}") from e
    return mod


def tree_ids(toolkit, commit, paths):
    """{path: blob id} for the listed paths present in COMMIT."""
    r = git(toolkit, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths)
    if r.returncode != 0:
        raise Invalid(f"git ls-tree failed on {commit}")
    ids = {}
    for rec in r.stdout.split(b"\0"):
        if rec:
            meta, _, name = rec.partition(b"\t")
            ids[name.decode("utf-8", "surrogateescape")] = meta.split()[2].decode()
    return ids


def replay(ps, toolkit, commit, lifter, log):
    """The whole series on COMMIT's listed files, in order, in a clean temporary folder. Returns the lifter's record.
    A listed path that ls-tree does not show is absent (missing_input, unless the series creates it); one it shows
    whose object cannot be read is an infrastructure error (Invalid)."""
    files, series = lifter.files, lifter.series
    out = {"total": len(series), "missing": [], "not_created": [], "first": None, "reason": None}
    patches = []
    present = tree_ids(toolkit, commit, files)
    with tempfile.TemporaryDirectory(prefix="replay-", dir=_run["tmp"]) as tmp:
        tree = Path(tmp) / "tree"
        tree.mkdir()
        for f in files:
            if f not in present:
                if not any(ps.creates(p, f) for _, p in series):
                    out["missing"].append(f)
                continue
            r = git(toolkit, "cat-file", "blob", present[f])
            if r.returncode != 0:
                raise Invalid(f"the object of {f} at {commit} is unreadable (git ls-tree lists it, git cat-file fails)")
            dest = tree / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(r.stdout)
        if out["missing"]:
            out["reason"] = "missing_input"
        else:
            if run_bounded(["git", "init", "-q", "."], GIT_TIMEOUT, "git init", cwd=tree).returncode != 0:
                raise Invalid("git init failed in a temporary folder")
            for name, path in series:
                if not ps.touches(path, files):
                    patches.append({"name": name, "status": "no_lifter_file"})
                    continue
                ok, msg = git_apply(tree, path, files)
                if ok:
                    patches.append({"name": name, "status": "applied"})
                    continue
                log.append(f"{lifter.cpu} {commit} {name}: {' '.join(msg)}")
                entry = {"name": name, "status": "failed"}
                if git_apply(tree, path, files, ["--check", "-R"])[0]:
                    entry["hint"] = "reverse_applies"
                patches.append(entry)
                out.update(first=name, reason="patch_failed")
                break  # the rest of the series is not run
            if out["reason"] is None:
                out["not_created"] = [f for f in files if not (tree / f).is_file()]
                if out["not_created"]:
                    out["reason"] = "not_created"
    patches += [{"name": name, "status": "not_run"} for name, _ in series[len(patches):]]
    out["patches"] = patches
    for status in ("applied", "failed", "not_run", "no_lifter_file"):
        out[status] = sum(1 for p in patches if p["status"] == status)
    return out


def classify(toolkit, base, candidate, lifters):
    """The listed paths' classes, and the problems among them: a missing path, a changed LICENSE."""
    listed = {}
    for lf in lifters:
        for f in lf.files + ["LICENSE"]:
            listed.setdefault(f, set()).add(lf.cpu)
    at_base, at_cand = tree_ids(toolkit, base, sorted(listed)), tree_ids(toolkit, candidate, sorted(listed))
    rows, problems = [], []
    for f in sorted(listed):
        b, c = at_base.get(f), at_cand.get(f)
        cls = ("unchanged" if b == c else "changed") if b and c else "added" if c else "missing" if b else "created"
        rows.append({"path": f, "cpus": sorted(listed[f]), "class": cls})
        if cls == "missing":
            problems.append({"path": f, "class": cls, "reason": "missing_input"})
        elif f == "LICENSE" and cls != "unchanged":
            problems.append({"path": f, "class": cls, "reason": "license_changed"})
    return rows, problems


def norm(path):
    """PATH resolved, for comparing. Case is folded on Windows (normcase) and also on macOS (casefold on darwin and
    win32), whose file systems usually ignore case; a case-sensitive macOS volume is then guarded more widely, never
    less."""
    s = os.path.normcase(str(Path(path).resolve()))
    return Path(s.casefold() if sys.platform in ("darwin", "win32") else s)


def inside(path, tree):
    return path == tree or tree in path.parents


def guarded_trees(root, toolkit):
    """Where nothing may be written: Loom's root and the toolkit, and for each of them and for this script's own folder
    that is in a git repository its top level, its common git folder and (for a non-bare repository) that folder's
    parent, the main checkout of a linked worktree. (A copy of Loom outside git, such as a build sandbox, has no
    checkout to guard beyond --root.) A folder that holds .git but that git cannot read cannot be guarded: Invalid."""
    trees = {norm(root), norm(toolkit)}
    for what, repo in (("--root", root), ("--toolkit", toolkit), ("this script's checkout", LOOM)):
        if not Path(repo).is_dir():
            continue
        holds_git = (Path(repo) / ".git").exists()
        top = git(repo, "rev-parse", "--show-toplevel")
        common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        ok = top.returncode == 0 and top.stdout.strip() and common.returncode == 0 and common.stdout.strip()
        if not ok:
            if holds_git:
                raise Invalid(f"{what} holds .git, but git cannot read it, so its checkout cannot be guarded")
            continue
        trees.add(norm(top.stdout.decode("utf-8", "surrogateescape").strip()))
        c = Path(common.stdout.decode("utf-8", "surrogateescape").strip())
        trees.add(norm(c))
        if c.name == ".git":
            trees.add(norm(c.parent))
    return sorted(trees)


def check(toolkit, candidate, root, log):
    """The report's payload (the verdict is added by main)."""
    errors = []
    payload = {"schema": SCHEMA, "base": None, "candidate": candidate, "base_verified": False, "base_checks": {},
               "paths": [], "path_problems": [], "cpus": {}, "first_failure": None, "errors": errors}
    if not FULL_ID.fullmatch(candidate):
        raise Invalid("--candidate must be a full commit id (40 or 64 hex digits), not a name that can move")
    if git(toolkit, "rev-parse", "--git-dir").returncode != 0:
        raise Invalid("--toolkit is not a git repository")
    ps = load_pin_series(root)
    lifters = [Lifter(root, cpu, ps) for cpu in CPUS]
    bases = {lf.base for lf in lifters}
    if len(bases) != 1:
        raise Invalid("lift/ppu and lift/spu PINNED.txt name different toolkit commits")
    base = payload["base"] = bases.pop()
    for what, rev in (("base", base), ("candidate", candidate)):
        if git(toolkit, "cat-file", "-e", f"{rev}^{{commit}}").returncode != 0:
            raise Invalid(f"the {what} commit {rev} is not in the toolkit checkout (nothing is fetched)")
    for lf in lifters:
        checks = {"pinned": parse_pinned(*run_tool([lf.dir / "pinned.py"], log))}
        checks["compare"] = parse_pin_series(*run_tool(
            [root / "lift" / "ppu" / "pin_series.py", "--toolkit", toolkit, "--commit", base,
             "--files", lf.dir / "files.txt", "--series", lf.dir / "series.txt", "--dir", f"{TAG}={lf.dir / 'patches'}",
             "--compare", lf.dir / "ps3recomp"], log))
        lic = git(toolkit, "show", f"{base}:LICENSE")
        carried = lf.dir / "ps3recomp" / "LICENSE"
        checks["license"] = lic.returncode == 0 and carried.is_file() and carried.read_bytes() == lic.stdout
        checks["replay"] = replay(ps, toolkit, base, lf, log)["reason"] is None
        payload["base_checks"][lf.cpu] = checks
        for name in ("pinned", "compare"):
            if not checks[name]["ok"]:
                errors.append(f"{lf.cpu}: the base does not verify ({name})")
        if not checks["license"]:
            errors.append(f"{lf.cpu}: the carried LICENSE is not the base's")
        if not checks["replay"]:
            errors.append(f"{lf.cpu}: the series does not replay on the base")
    payload["base_verified"] = not errors
    payload["paths"], payload["path_problems"] = classify(toolkit, base, candidate, lifters)
    for lf in lifters:
        payload["cpus"][lf.cpu] = rec = replay(ps, toolkit, candidate, lf, log)
        if rec["reason"] and payload["first_failure"] is None:
            payload["first_failure"] = {"cpu": lf.cpu, "patch": rec["first"],
                                        "path": rec["missing"][0] if rec["missing"] else None, "reason": rec["reason"]}
    if payload["first_failure"] is None and payload["path_problems"]:
        p = payload["path_problems"][0]
        payload["first_failure"] = {"cpu": None, "patch": None, "path": p["path"], "reason": p["reason"]}
    return payload


def verdict(payload):
    if payload["errors"]:
        return "invalid", 2
    incompatible = any(rec["reason"] for rec in payload["cpus"].values()) or bool(payload["path_problems"])
    return ("incompatible", 1) if incompatible else ("compatible", 0)


def summary(payload):
    parts = []
    for cpu, rec in sorted(payload["cpus"].items()):
        part = f"{cpu} applied={rec['applied']}/{rec['total']}"
        if rec["reason"]:
            part += f" first={rec['first'] or '-'} ({rec['reason']})"
        parts.append(part)
    parts += [f"{p['path']} ({p['reason']})" for p in payload["path_problems"]]
    return " ".join(parts)


def invalid_payload(candidate, message):
    return {"schema": SCHEMA, "base": None, "candidate": candidate, "base_verified": False, "base_checks": {},
            "paths": [], "path_problems": [], "cpus": {}, "first_failure": None, "errors": [message]}


def run(a):
    root, toolkit = Path(a.root).resolve(), Path(a.toolkit).resolve()
    _run["safe"] = safe_directories(root, toolkit)
    try:
        return run_checked(a, root, toolkit)
    finally:
        _run["safe"] = ()


def run_checked(a, root, toolkit):
    out = norm(a.json)
    log_path = norm(a.log) if a.log else None
    log = []
    try:
        trees = guarded_trees(root, toolkit)
    except Invalid as e:  # where the report may go is not known yet: no report is written
        print(f"UPSTREAM INVALID {e}")
        return 2
    for p in [out] + ([log_path] if log_path else []):
        if any(inside(p, t) for t in trees):
            print(f"UPSTREAM INVALID {p.name}: the output must be outside Loom and the toolkit checkout, and outside "
                  "the checkouts that hold them")
            return 2
    if log_path == out:
        print("UPSTREAM INVALID --json and --log are the same file")
        return 2
    if any(inside(norm(tempfile.gettempdir()), t) for t in trees):
        print("UPSTREAM INVALID the temporary folder (TMPDIR) must be outside Loom and the toolkit checkout")
        return 2
    with tempfile.TemporaryDirectory(prefix="loom-upstream-") as tmp:
        cfg = Path(tmp) / "empty.gitconfig"
        cfg.write_bytes(b"")
        child_tmp = Path(tmp) / "child-tmp"
        child_tmp.mkdir()
        _run.update(global_config=str(cfg), tmp=tmp, child_tmp=str(child_tmp))
        try:
            payload = check(toolkit, a.candidate, root, log)
        except Invalid as e:
            payload = invalid_payload(a.candidate, str(e))
        finally:
            _run.update(global_config=None, tmp=None, child_tmp=None)
    payload["errors"] = sorted(payload["errors"])
    payload["verdict"], rc = verdict(payload)
    text = json.dumps(payload, sort_keys=True, indent=1) + "\n"
    try:
        Path(a.json).write_text(text, encoding="utf-8", newline="\n")
        if a.log:
            Path(a.log).write_text("\n".join(log) + "\n", encoding="utf-8", newline="\n")
    except OSError as e:
        print(f"UPSTREAM INVALID cannot write the report: {type(e).__name__}")
        return 2
    if rc == 2:
        print(f"UPSTREAM INVALID {payload['errors'][0]}")
    else:
        print(f"UPSTREAM {payload['verdict'].upper()} {summary(payload)}")
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--toolkit", required=True, help="a local ps3recomp git checkout (read only)")
    ap.add_argument("--candidate", required=True, help="the full commit id to check")
    ap.add_argument("--json", required=True, help="the report, outside both source trees")
    ap.add_argument("--log", help="the full log, outside both source trees")
    ap.add_argument("--root", default=str(LOOM), help="Loom's root (default: this checkout)")
    a = ap.parse_args(argv)
    stops = [getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)]
    old = {sig: signal.signal(sig, on_signal) for sig in stops}
    try:
        return run(a)
    except Stopped as e:  # the running child's group was stopped on the way out
        print(f"UPSTREAM ERROR stopped by {e}")
        return 2
    except Stuck as e:
        print(f"UPSTREAM ERROR {e}")
        return 2
    except Exception as e:  # anything unforeseen: one line, no report, exit 2
        print(f"UPSTREAM ERROR {type(e).__name__}: {e}")
        return 2
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    sys.exit(main())
