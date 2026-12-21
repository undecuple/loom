#!/usr/bin/env python3
"""Link guard: every relative link in the Markdown files points at a file or folder inside the tree.

    python3 ci/guards/links.py [--root DIR] [FILE.md ...]

Without files it checks git's tracked and untracked-not-ignored *.md under --root. Links with a scheme (https:,
mailto:) or a host, and links to an anchor only (#part), are not followed. Fenced code blocks and inline code are
skipped. A link that leaves the tree, or names a path that does not exist, fails. Standard library only.
Exit 0 clean, 1 findings (one "LINKS doc: target" line each), 2 bad usage.
Origin: rc-godot check_links.py (integration 015750d), generalised from its README/GOAL and games/ layout to any
Markdown file.
"""
import argparse
import os
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit

LINK = re.compile(r"!?\[(?:[^\]\\]|\\.)*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
FENCE = re.compile(r"^\s*(```|~~~)")
CODE = re.compile(r"`+[^`]*`+")


def markdown_files(root):
    command = ["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.md"]
    raw = subprocess.run(command, check=True, capture_output=True).stdout
    return [os.path.join(root, os.fsdecode(p)) for p in raw.split(b"\0") if p]


def links(text):
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            for target in LINK.findall(CODE.sub("", line)):
                yield number, target


def check(root, files):
    real_root = os.path.realpath(root)
    problems = []
    for doc in files:
        with open(doc, encoding="utf-8", errors="replace") as stream:
            text = stream.read()
        rel_doc = os.path.relpath(doc, root).replace(os.sep, "/")
        for number, target in links(text):
            url = urlsplit(target)
            if url.scheme or url.netloc or not url.path:
                continue
            path = os.path.realpath(os.path.join(os.path.dirname(doc), unquote(url.path)))
            if os.path.commonpath([real_root, path]) != real_root:
                problems.append(f"{rel_doc}:{number}: {target} leaves the tree")
            elif not os.path.exists(path):
                problems.append(f"{rel_doc}:{number}: {target} does not exist")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("files", nargs="*")
    args = ap.parse_args(argv)
    try:
        files = args.files or markdown_files(args.root)
        problems = check(args.root, files)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"links: {exc}", file=sys.stderr)
        return 2
    for line in problems:
        print(f"LINKS {line}")
    print(f"links: {'FAIL' if problems else 'PASS'} ({len(problems)} broken links in {len(files)} files)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
