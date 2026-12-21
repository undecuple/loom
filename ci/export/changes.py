#!/usr/bin/env python3
"""Change index check: CHANGELOG.md and docs/changes.json name the same review findings (standard library only).

    python3 ci/export/changes.py [--root DIR]

docs/changes.json has one row per stable finding ID (such as loom-6239108/F8): status, the change (a commit or a pull
request), the paths it touches, the test command, the must-fail control and the remaining limitation. CHANGELOG.md
names the same IDs: a merged or open finding on a line that also names its change (the commit, or "PR #N"), and a
finding not addressed under a "### Not yet addressed" heading. This fails (exit 1) when an ID is in one file and not
the other, a row lacks a field, a status is not merged, open or not addressed, no changelog line of a fixed finding
names its change, a finding not addressed sits elsewhere or a fixed one under that heading, a merged row's change is
a pull request (or an open row's a commit), a fixed row names no test or control, or a listed path is not in the tree.
Exit 0 when they agree, 2 when a file is missing or unreadable. The last line is CHANGES OK or CHANGES FAIL with the
first problem.
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ID = re.compile(r"\b[a-z][a-z0-9-]*-[0-9a-f]{7,40}/F[0-9]+\b")
STATUSES = ("merged", "open", "not addressed")
UNADDRESSED = "### not yet addressed"
PR = re.compile(r"^PR #[0-9]+$")
FIELDS = ("id", "title", "status", "change", "paths", "test", "control", "semantics", "limitation")


class UsageError(Exception):
    pass


def changelog_ids(text):
    """{id: [(under "Not yet addressed", the list item's text)]}; a list item runs on over its indented lines."""
    items, heading = [], None
    for line in text.splitlines():
        if line.startswith("#"):
            heading = line.strip().lower()
        elif line.startswith("- ") or not items or not line.startswith("  "):
            items.append([heading == UNADDRESSED, line])
        else:
            items[-1][1] += " " + line.strip()
    found = {}
    for unaddressed, item in items:
        for fid in ID.findall(item):
            found.setdefault(fid, []).append((unaddressed, item))
    return found


def problems(root):
    try:
        with open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8") as f:
            log = changelog_ids(f.read())
        with open(os.path.join(root, "docs", "changes.json"), encoding="utf-8") as f:
            index = json.load(f)
    except (OSError, ValueError) as e:
        raise UsageError(str(e))
    rows = index.get("findings") if isinstance(index, dict) else None
    if index.get("format") != "loom.changes/1" or not isinstance(rows, list):
        raise UsageError("docs/changes.json: not a loom.changes/1 file with a findings list")
    out, seen = [], set()
    for n, row in enumerate(rows):
        if not isinstance(row, dict) or any(k not in row for k in FIELDS):
            out.append(f"row {n}: needs the fields {', '.join(FIELDS)}")
            continue
        fid, status = row["id"], row["status"]
        if fid in seen:
            out.append(f"{fid}: listed twice in docs/changes.json")
        seen.add(fid)
        if status not in STATUSES:
            out.append(f"{fid}: status {status!r} is not merged, open or not addressed")
        fixed = status in ("merged", "open")
        if fixed:
            for k in ("change", "test", "control"):
                if not row[k]:
                    out.append(f"{fid}: a {status} row needs a {k}")
            if row["change"] and bool(PR.match(str(row["change"]))) != (status == "open"):
                want = "a pull request (PR #N)" if status == "open" else "a commit"
                out.append(f"{fid}: the change of a row that is {status} must be {want}, not {row['change']!r}")
        if fid not in log:
            out.append(f"{fid}: in docs/changes.json, not in CHANGELOG.md")
        elif status == "not addressed" and not all(u for u, _ in log[fid]):
            out.append(f"{fid}: not addressed in docs/changes.json, but CHANGELOG.md lists it outside \"Not yet "
                       f"addressed\"")
        elif fixed and any(u for u, _ in log[fid]):
            out.append(f"{fid}: {status} in docs/changes.json, but under \"Not yet addressed\" in CHANGELOG.md")
        elif fixed and row["change"] and not any(re.search(rf"(?<![0-9A-Za-z#]){re.escape(str(row['change']))}"
                                                           rf"(?![0-9A-Za-z])", item) for _, item in log[fid]):
            out.append(f"{fid}: no CHANGELOG.md line names it with its change {row['change']}")
        for p in row["paths"] or []:
            if not os.path.exists(os.path.join(root, *p.split("/"))):
                out.append(f"{fid}: path {p} is not in the tree")
    for fid in sorted(set(log) - seen):
        out.append(f"{fid}: in CHANGELOG.md, not in docs/changes.json")
    return out, len(seen)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=ROOT, help="the repository (default: this checkout)")
    a = ap.parse_args(argv)
    try:
        found, count = problems(a.root)
    except UsageError as e:
        print(f"changes: {e}", file=sys.stderr)
        return 2
    for p in found:
        print(f"  {p}")
    if found:
        more = f" (and {len(found) - 1} more)" if len(found) > 1 else ""
        print(f"CHANGES FAIL {found[0]}{more}")
        return 1
    print(f"CHANGES OK {count} findings in CHANGELOG.md and docs/changes.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
