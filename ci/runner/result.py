#!/usr/bin/env python3
"""The one result line CI posts for a `nix flake check` run, and the details under it.

    result.py --rc N --log flake.log --sha SHA --seconds S --outputs outputs.json --cores N --out result.md
              [--jobs N] [--stopped REASON]

outputs.json maps every check's name to its output in the store. A check that could not run here has written
"NOT RUN: <reason>" there (ci/check/may_not_run.sh). Exit 0 only for a PASS line.

PASS:  "CHECK PASS nix flake check at SHA: N checks built (build server, C cores, M min)", or, when a check in
       MAY_NOT_RUN could not run, "... N of M checks built, NOT RUN: NAME (REASON) (build server, ...)". Any other check
       that did not run, an output that is not there and a missing outputs.json are failures.
FAIL:  "CHECK FAIL nix flake check at SHA: NAME, NAME failed (build server, C cores, M min)", with the failing
       checks named from the log (the derivations named loom-NAME), or "evaluation failed" when no check built,
       then the last lines of the log in a folded block. With --stopped, REASON comes first, and a run with a REASON
       is never a pass. --jobs above 1 adds "N at once" to the brackets.
Standard library only.
"""
import argparse
import json
import re
import sys

FAILED = re.compile(r"(?:builder for|Cannot build|Failed to build) '/nix/store/[a-z0-9]{32}-([^']+?)\.drv'")
TAIL = 60
NOT_RUN = "NOT RUN: "
MAY_NOT_RUN = {"sandbox"}          # as mayNotRun in nix/flake.nix


def failing(log):
    names = set()
    for m in FAILED.finditer(log):
        name = m.group(1)
        names.add(name[len("loom-"):] if name.startswith("loom-") else name)
    return sorted(names)


def read_outputs(path):
    """(number of checks, {name: why it did not run}, [checks whose output cannot be read]), or None without a list."""
    try:
        with open(path, encoding="utf-8") as f:
            outputs = json.load(f)
        items = sorted(outputs.items())
    except (OSError, ValueError, AttributeError):
        return None
    not_run, missing = {}, []
    for name, out in items:
        try:
            with open(out, encoding="utf-8", errors="replace") as f:
                text = f.read(500)
        except (OSError, TypeError):
            missing.append(name)
            continue
        if text.startswith(NOT_RUN):
            not_run[name] = text[len(NOT_RUN):].strip().split("\n")[0]
    return len(items), not_run, missing


def render(rc, log, sha, seconds, outputs, cores, jobs=1, stopped=""):
    """(the text, whether it is a pass). outputs: read_outputs()."""
    minutes = max(1, round(seconds / 60))
    where = f"(build server, {cores} cores, {f'{jobs} at once, ' if jobs > 1 else ''}{minutes} min)"
    checks, not_run, missing = outputs or (0, {}, [])
    unrun = ", ".join(f"{n} ({why})" for n, why in not_run.items())
    problems = [stopped] if stopped else []
    if rc != 0:
        names = failing(log)
        if names or not stopped:
            problems.append(f"{', '.join(names)} failed" if names else "evaluation failed")
    elif not checks:
        problems.append("the list of checks could not be read")
    elif missing:
        problems.append(f"no output of {', '.join(missing)}")
    refused = [n for n in not_run if n not in MAY_NOT_RUN]
    if refused:
        problems.append(f"{', '.join(refused)} did not run")
    if not problems:
        count = f"{checks - len(not_run)} of {checks} checks built, NOT RUN: {unrun}" if not_run else f"{checks} checks built"
        return f"CHECK PASS nix flake check at {sha}: {count} {where}\n", True
    what = "; ".join(problems) + (f"; NOT RUN: {unrun}" if unrun else "")
    tail = "\n".join(log.rstrip("\n").splitlines()[-TAIL:]).replace("```", "'''")
    return (f"CHECK FAIL nix flake check at {sha}: {what} {where}\n\n"
            f"<details><summary>Last {TAIL} lines of the log</summary>\n\n```\n{tail}\n```\n</details>\n"), False


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rc", type=int, required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--seconds", type=int, required=True)
    ap.add_argument("--outputs", required=True, help="JSON: each check's name and output path")
    ap.add_argument("--cores", type=int, required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--stopped", default="", help="why the run was stopped before it finished")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        with open(a.log, encoding="utf-8", errors="replace") as f:
            log = f.read()
    except OSError:
        log = ""
    text, passed = render(a.rc, log, a.sha, a.seconds, read_outputs(a.outputs), a.cores,
                          a.jobs, a.stopped)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text)
    print(text.splitlines()[0])
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
