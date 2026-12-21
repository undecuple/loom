#!/usr/bin/env python3
"""Goal status: read each title's acceptance checks from its GOAL file and print the queue (standard library only).

    python3 ci/goals/status.py [--roster roster.json | GOAL.md ...] [--checks 7] [--json]

A roster lists the titles in release order, each with its GOAL file (relative to the roster):

    {"goals": [{"id": "kz3", "goal": "docs/GOAL.md"}, {"id": "kz2", "goal": "../kz2-godot/docs/GOAL.md"}]}

Each GOAL file holds exactly one acceptance section (docs/goal-template.md):

    ## Campaign acceptance · 01 / 02          (the "· NN / MM" part is optional; when given, it must match)
    1. [x] **Source and reference.** ...
    2. [ ] **First scene.** ...

with the checks numbered 1..N in order (N is --checks, 7 by default). For each title it prints the checks done, then
DONE, NEXT (the first unchecked check of the first unfinished title) or QUEUED, and that check's name. A missing,
repeated or misnumbered section is an error: the queue never guesses. Exit 0 when read, 2 on any error.
Origin: rc-godot campaign_status.py (integration 015750d), with the roster as a file instead of R&C's ten titles.
"""
import argparse
import json
import os
import re
import sys

HEADER = re.compile(r"^## Campaign acceptance(?: · (\d+) / (\d+))?\s*$", re.M)
CHECK = re.compile(r"^(\d+)\. \[([ xX])\] \*\*([^*]+)\*\*", re.M)


def progress(name, text, index=None, total=None, checks=7):
    """(done, first unchecked check's name or None) for one GOAL text."""
    headers = list(HEADER.finditer(text))
    if len(headers) != 1:
        raise ValueError(f"{name}: expected one '## Campaign acceptance' section, found {len(headers)}")
    match = headers[0]
    if match.group(1) is not None and (int(match.group(1)), int(match.group(2))) != (index, total):
        raise ValueError(f"{name}: its section says {match.group(1)} / {match.group(2)}, "
                         f"but it is {index:02d} / {total:02d} in the roster")
    section = text[match.end():].split("\n## ", 1)[0]
    entries = CHECK.findall(section)
    if [int(n) for n, _, _ in entries] != list(range(1, checks + 1)):
        raise ValueError(f"{name}: expected {checks} checks numbered 1 to {checks} in order")
    remaining = [title.strip().rstrip(".") for _, flag, title in entries if flag == " "]
    return checks - len(remaining), remaining[0] if remaining else None


def load_roster(path):
    with open(path, encoding="utf-8") as stream:
        doc = json.load(stream)
    goals = doc.get("goals") if isinstance(doc, dict) else None
    if not isinstance(goals, list) or not goals:
        raise ValueError(f"{path}: expected {{\"goals\": [{{\"id\": ..., \"goal\": ...}}, ...]}}")
    base, out, seen = os.path.dirname(os.path.abspath(path)), [], set()
    for n, item in enumerate(goals):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("goal"), str):
            raise ValueError(f"{path}: goals[{n}] needs an id and a goal path")
        if item["id"] in seen:
            raise ValueError(f"{path}: {item['id']} is listed twice")
        seen.add(item["id"])
        out.append((item["id"], os.path.join(base, item["goal"])))
    return out


def queue(goals, checks=7):
    rows, pending = [], True
    for index, (name, path) in enumerate(goals, 1):
        with open(path, encoding="utf-8") as stream:
            done, item = progress(name, stream.read(), index, len(goals), checks)
        state = "DONE" if item is None else "NEXT" if pending else "QUEUED"
        if item is not None:
            pending = False
        rows.append({"order": index, "id": name, "done": done, "checks": checks, "state": state, "check": item})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--roster", default=None)
    ap.add_argument("goals", nargs="*", help="GOAL files in release order (instead of a roster)")
    ap.add_argument("--checks", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        if bool(args.roster) == bool(args.goals):
            raise ValueError("give --roster FILE or GOAL files, not both")
        goals = load_roster(args.roster) if args.roster else [
            (os.path.basename(os.path.dirname(os.path.abspath(p))) or p, p) for p in args.goals]
        rows = queue(goals, args.checks)
    except (OSError, ValueError) as exc:
        print(f"goals: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows, indent=1))
    else:
        for row in rows:
            print(f"{row['order']:02d}  {row['id']:8} {row['done']}/{row['checks']}  {row['state']:6}  "
                  f"{row['check'] or 'all checks signed off'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
