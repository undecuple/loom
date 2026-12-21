#!/usr/bin/env python3
"""Fixture identity: print the source tree id of a clean checkout, so fixtures are keyed by content, not commit.

    python3 ci/guards/fixture_revision.py [--root DIR]

Refuses (exit 1) when the work tree has any change or untracked file, since a fixture made from it could not be
reproduced. Prints the commit on stderr and the tree id (HEAD^{tree}) on stdout: two commits with the same files
(a rebase, a merge) share fixtures. Origin: rc-godot tooling/tools/fixture_revision.py (5832fca), with --root.
"""
import argparse
import subprocess
import sys


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args], check=True, capture_output=True, text=True).stdout.strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    args = ap.parse_args(argv)
    try:
        if git(args.root, "status", "--porcelain", "--untracked-files=all"):
            print("fixture_revision: the checkout has changes; commit them first", file=sys.stderr)
            return 1
        commit = git(args.root, "rev-parse", "--verify", "HEAD")
        tree = git(args.root, "rev-parse", commit + "^{tree}")
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"fixture_revision: {exc}", file=sys.stderr)
        return 2
    print(f"fixture commit {commit}", file=sys.stderr)
    print(tree)
    return 0


if __name__ == "__main__":
    sys.exit(main())
