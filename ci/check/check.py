#!/usr/bin/env python3
"""Run Loom's checks without Nix: the same suites as `nix flake check ./nix`, with the toolchain from
localbuild/toolchain and the system's X server, Mesa and helpers (standard library only).

    python3 ci/check/check.py [--list] [--keep] [--jobs N] [NAME ...]

Load the toolchain first (eval "$(python3 localbuild/toolchain/toolchain.py env)"). Each check runs, as in the
flake, in a fresh copy of the tracked files with a private HOME and cache folders. A check whose system helpers are
missing fails before it starts and names them; a suite that skips itself (exit 77, for example the sandbox without
user namespaces) is reported SKIP. The list of checks is ci/check/checks.json; a test keeps it in step with
nix/flake.nix.

Exit codes: 0 every check passed or skipped, 1 a check failed, 2 bad usage.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CHECKS = os.path.join(HERE, "checks.json")
SKIP = 77


def load(path=CHECKS):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("format") != "loom-checks/1":
        raise SystemExit(f"{path}: not a loom-checks/1 file")
    return data


def tracked_copy(dest, root=ROOT):
    """Copy the tracked files (and untracked ones not ignored, so work in progress is checked) into dest."""
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, check=True).stdout
        names = [n for n in out.decode().split("\0") if n]
    except (OSError, subprocess.CalledProcessError):
        names = None
    if names is None:  # not a git checkout (an unpacked archive, the Nix build sandbox): copy all but .git
        work = os.path.realpath(os.path.dirname(dest))

        def skip(folder, entries):
            # .git, caches, and the check's own work folder (inside the tree when TMPDIR is, as in the Nix sandbox)
            return {e for e in entries
                    if e in (".git", "__pycache__") or os.path.realpath(os.path.join(folder, e)) == work}

        shutil.copytree(root, dest, ignore=skip, symlinks=True, dirs_exist_ok=True)
        return
    for n in names:
        src = os.path.join(root, n)
        if not os.path.lexists(src):
            continue  # deleted in the work tree
        dst = os.path.join(dest, n)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.islink(src):
            os.symlink(os.readlink(src), dst)
        else:
            shutil.copy2(src, dst)


def missing_tools(names):
    return [n for n in names if shutil.which(n) is None]


def missing_env(names):
    return [n for n in names if not os.environ.get(n)]


def run_check(check, tools, keep=False, jobs=None, out=print):
    """Run one check in a fresh copy. Returns (verdict, seconds, log path or None)."""
    need = missing_tools(sorted(set(tools.get("base", [])) | set(check.get("tools", []))))
    need_env = missing_env(check.get("env", []))
    if need or need_env:
        why = ", ".join(need + [f"${e}" for e in need_env])
        return "FAIL", 0.0, f"missing: {why} (see docs/building.md, Without Nix)"
    work = tempfile.mkdtemp(prefix=f"loom-check-{check['name']}-")
    src = os.path.join(work, "src")
    os.makedirs(src)
    tracked_copy(src)
    # $LOOM_SOURCE is an untouched copy, the flake's ${root}: the guards read it, never the copy the tests ran in.
    pristine = os.path.join(work, "source")
    os.makedirs(pristine)
    tracked_copy(pristine)
    env = dict(os.environ)
    for d in ("home", "cache", "data", "config", "tmp"):
        os.makedirs(os.path.join(work, d))
    env.update(HOME=os.path.join(work, "home"), XDG_CACHE_HOME=os.path.join(work, "cache"),
               XDG_DATA_HOME=os.path.join(work, "data"), XDG_CONFIG_HOME=os.path.join(work, "config"),
               TMPDIR=os.path.join(work, "tmp"), PORT_GDEXT_JOBS=str(jobs or os.cpu_count() or 1),
               PYTHONDONTWRITEBYTECODE="1", LOOM_SOURCE=pristine)  # as in Nix builds: no __pycache__ for the paths guard to find
    env.setdefault("CC", "clang")
    env.setdefault("CXX", "clang++")
    log = os.path.join(work, "log.txt")
    script = "set -e\n" + "\n".join(check["run"]) + "\n"
    t0 = time.monotonic()
    with open(log, "w") as f:
        rc = subprocess.run(["bash", "-c", script], cwd=src, env=env, stdout=f, stderr=subprocess.STDOUT).returncode
    secs = time.monotonic() - t0
    verdict = "PASS" if rc == 0 else "SKIP" if rc == SKIP else "FAIL"
    if verdict == "FAIL" or keep:
        return verdict, secs, log
    shutil.rmtree(work, ignore_errors=True)
    return verdict, secs, None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("names", nargs="*", help="checks to run (default: all)")
    ap.add_argument("--list", action="store_true", help="list the checks and what each needs")
    ap.add_argument("--keep", action="store_true", help="keep every check's work folder, not only failed ones")
    ap.add_argument("--jobs", type=int, help="compile jobs per check (default: every CPU)")
    args = ap.parse_args(argv)
    data = load()
    checks = data["checks"]
    by_name = {c["name"]: c for c in checks}
    unknown = [n for n in args.names if n not in by_name]
    if unknown:
        print(f"check: no such check: {', '.join(unknown)}; --list shows them", file=sys.stderr)
        return 2
    if args.list:
        for c in checks:
            needs = sorted(set(data["tools"]["base"]) | set(c.get("tools", []))) + [f"${e}" for e in c.get("env", [])]
            print(f"{c['name']:10} {c['about']}\n{'':10} needs: {' '.join(needs)}")
        return 0
    chosen = [by_name[n] for n in args.names] if args.names else checks
    failed = 0
    for c in chosen:
        verdict, secs, log = run_check(c, data["tools"], keep=args.keep, jobs=args.jobs)
        where = f"  ({log})" if log else ""
        print(f"{verdict} {c['name']:10} {secs:7.1f}s{where}", flush=True)
        failed += verdict == "FAIL"
    print(f"check: {'FAIL' if failed else 'PASS'} ({len(chosen) - failed} of {len(chosen)} passed or skipped)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
