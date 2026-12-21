#!/usr/bin/env python3
"""Verify a one-commit public export: its tree is the reviewed tree, and its parent is the previous public head (or none).

    python3 ci/export/verify_export.py REVIEWED EXPORTED [--parent PREV] [--repo DIR]

A public export is one fresh commit of a fully reviewed tree: with --parent, a commit whose single parent is the
previous public head (git commit-tree TREE -p PREV); without it, a parentless root (git commit-tree TREE, no -p). This
check takes the reviewed commit and the exported commit (and PREV), all in one repository (--repo, default the current
folder), and passes only when:
  - their tree object IDs are equal: the tree ID covers every tracked path, mode, blob, symlink target and gitlink,
    so a one-byte change, a mode-only change, a changed symlink target or a missing file all differ;
  - the exported commit's raw header has exactly one parent line naming PREV (with --parent), or no parent line
    (without it). The header is read with git cat-file, so a shallow checkout, where history tools show a commit
    with a parent as a root, can't pass it.
Replacement refs are ignored (GIT_NO_REPLACE_OBJECTS=1): a replaced object can't stand in for the real one. When the
trees differ it lists the differing paths from a two-endpoint diff of the two commits, which works for unrelated
roots (no merge base is needed).

It prints "verified export <commit> tree <tree> parent <PREV>" (with --parent) or "verified root <commit> tree
<tree>" on success, or "EXPORT FAIL <reason>". Exit 0 verified, 1 not
verified, 2 bad usage (an unknown commit, no repository). Standard library and git only; the repository is only
read. It does not check tags, signatures or release notes: those are a later step of the export.
"""
import argparse
import os
import subprocess
import sys

DIFF_LIMIT = 20


class UsageError(Exception):
    pass


def git(repo, *args):
    env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)


def object_id(repo, rev, kind):
    r = git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{{kind}}}")
    if r.returncode != 0 or not r.stdout.strip():
        raise UsageError(f"{rev}: no such {kind} in {repo}")
    return r.stdout.strip()


def parents(repo, commit):
    """The parent IDs in the commit object's own header (not what a shallow history says)."""
    r = git(repo, "cat-file", "commit", commit)
    if r.returncode != 0:
        raise UsageError(f"{commit}: cannot read the commit object")
    header = r.stdout.split("\n\n", 1)[0]
    return [line.split()[1] for line in header.splitlines() if line.startswith("parent ")]


def verify(repo, reviewed_rev, exported_rev, parent_rev=None):
    """(ok, lines): the result line last. parent_rev: the previous public head the export must sit on (None: a root)."""
    reviewed = object_id(repo, reviewed_rev, "commit")
    exported = object_id(repo, exported_rev, "commit")
    prev = object_id(repo, parent_rev, "commit") if parent_rev is not None else None
    want = object_id(repo, reviewed, "tree")
    got = object_id(repo, exported, "tree")
    if want != got:
        diff = git(repo, "diff", "--no-renames", "--name-status", reviewed, exported)
        rows = diff.stdout.splitlines() if diff.returncode == 0 else [f"(diff failed: {diff.stderr.strip()})"]
        lines = [f"  {row}" for row in rows[:DIFF_LIMIT]]
        if len(rows) > DIFF_LIMIT:
            lines.append(f"  ... and {len(rows) - DIFF_LIMIT} more")
        if not rows:
            lines.append("  (no path differs: a mode, link or tree entry type changed)")
        lines.append(f"EXPORT FAIL tree {got} of {exported} is not the reviewed tree {want} of {reviewed}")
        return False, lines
    found = parents(repo, exported)
    if prev is not None:
        if not found:
            return False, [f"EXPORT FAIL {exported} has no parent: it must sit on the previous head {prev}"]
        if len(found) != 1:
            return False, [f"EXPORT FAIL {exported} has {len(found)} parents ({', '.join(found)}): "
                           f"an export has one, the previous head {prev}"]
        if found[0] != prev:
            return False, [f"EXPORT FAIL {exported} parent {found[0]} is not the previous head {prev}"]
        return True, [f"verified export {exported} tree {got} parent {prev}"]
    if found:
        return False, [f"EXPORT FAIL {exported} has a parent ({', '.join(found)}): an export is a root commit"]
    return True, [f"verified root {exported} tree {got}"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("reviewed", help="the reviewed commit (a full commit ID)")
    ap.add_argument("exported", help="the exported commit (a full commit ID)")
    ap.add_argument("--parent", metavar="PREV",
                    help="the previous public head: the export must have exactly this one parent (default: none)")
    ap.add_argument("--repo", default=".", help="a repository holding both commits (default: the current folder)")
    a = ap.parse_args(argv)
    try:
        if not os.path.isdir(a.repo):
            raise UsageError(f"{a.repo}: not a folder")
        ok, lines = verify(a.repo, a.reviewed, a.exported, a.parent)
    except (UsageError, OSError) as e:
        print(f"verify_export: {e}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
