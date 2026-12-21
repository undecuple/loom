#!/usr/bin/env python3
"""Credits check: CREDITS.md agrees with the files' own copyright headers (standard library only).

    python3 ci/guards/credits.py [--root DIR]

The rule (docs/outside-code.md): a repository's own files carry no copyright header, so a file with one is outside
code and must be listed in CREDITS.md, in a project's "Ported files" list, as

    - `path/in/the/repo`: LICENCE, from `path/in/the/original`

with LICENCE one of MIT, GPL-3.0-or-later or GPL-3.0-only; a file whose header is GPL-3.0-only must say GPL-3.0-only.
Fails (exit 1) when a headed file is unlisted, a listed file is missing or lost its header, a line names no allowed
licence, or a GPL-3.0-only file is not marked. Exit 0 when they agree, 2 on bad usage. Also used by Spindle.

GPL code and game libraries: in a repository whose own LICENSE is not the GPL (Loom is MIT), GPL-sourced
code never goes into anything compiled into a game library. A GPL credit or GPL header under a runtime path
(addons/port_kit/ and localbuild/gdext/ by default; --runtime adds a port's own, such as its extension folder) fails,
and a GPL file anywhere else must sit in a build-time tool folder with its own GPL licence file (LICENSE, LICENSE.md,
COPYING or COPYING.md in its folder or a parent below the root). A repository that is itself GPL (Spindle) is exempt.

Art and fonts: every image or font file (see ART_EXT) must have its own CREDITS.md line, in any section,

    - `path/in/the/repo`: LICENCE, from SOURCE

with LICENCE CC-BY-4.0 (outside art such as the Godot logo, credited with its source) or one of the code licences
(a repository's own art: "MIT, from this repository"), and a source after "from". An art file needs no header.
Game art and game branding never go in at all; this check cannot tell them apart, the reviewer does.
"""
import argparse
import os
import re
import sys

LICENCES = ("MIT", "GPL-3.0-or-later", "GPL-3.0-only")
ART_LICENCES = ("CC-BY-4.0",) + LICENCES
ART_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tga", ".svg", ".ico", ".dds", ".ktx", ".ktx2", ".exr",
           ".hdr", ".ttf", ".otf", ".woff", ".woff2", ".fnt"}
FROM = re.compile(r",\s*from\s+\S")
RUNTIME = ("addons/port_kit/", "localbuild/gdext/")
LICENCE_FILES = ("LICENSE", "LICENSE.md", "COPYING", "COPYING.md")
GPL = re.compile(r"\bGPL\b|GPL-[0-9]|General Public License", re.I)
GPL_TEXT = re.compile(r"GNU GENERAL PUBLIC LICENSE|\bGPL-3\.0", re.I)
SKIP_DIRS = {".git", "__pycache__", "local", "out", "node_modules"}
SKIP_FILES = {"LICENSE", "LICENSE.md", "COPYING", "CREDITS.md"}
HEADER_LINES = 40
# A real header: the word followed by (c), the sign or a year, or an SPDX tag with an id. Built from fragments,
# so neither this comment nor the pattern's own text looks like a header.
HEADER = re.compile("Copy" + r"right\s+(\(c\)|©|\d{4})" + "|" + "SPDX-License-" + r"Identifier:\s*[A-Za-z0-9]", re.I)
ONLY = re.compile(r"GPL-3\.0-only|version 3 only|either version 3 of the License\b(?!, or)", re.I)
LISTED = re.compile(r"^\s*-\s+`([^`]+)`\s*:\s*(.*)$")
TEXT_EXT = {".py", ".md", ".toml", ".json", ".txt", ".sh", ".nix", ".svg", ".cfg", ".ini", ".yml", ".yaml", ".c",
            ".h", ".cc", ".cpp", ".hpp", ".cxx", ".inl", ".gd", ".gdshader", ".glsl", ".cmake", ".in", ".tscn",
            ".tres", ".godot", ".gdextension"}


def headed_files(root):
    """{relative path: first lines} for text files whose first lines carry a copyright or SPDX header."""
    found = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            rel = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")
            ext = os.path.splitext(name)[1].lower()
            if name in SKIP_FILES or (ext not in TEXT_EXT and name != "CMakeLists.txt"):
                continue
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as stream:
                head = "".join(next(stream, "") for _ in range(HEADER_LINES))
            if HEADER.search(head):
                found[rel] = head
    return found


def art_files(root):
    """Relative paths of every image and font file in the tree (the same folders as the header scan)."""
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() in ART_EXT:
                found.append(os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/"))
    return found


def is_art(rel):
    return os.path.splitext(rel)[1].lower() in ART_EXT


def names(rest, allowed):
    return [n for n in allowed if re.search(rf"(?<![\w.-]){re.escape(n)}(?![\w.-])", rest)]


def listed_files(credits_text):
    """{path: rest of line} for every ported-file line in CREDITS.md (example lines in double backticks skipped)."""
    out = {}
    for line in credits_text.splitlines():
        match = LISTED.match(line)
        if match and not match.group(1).startswith("`"):
            out[match.group(1)] = match.group(2)
    return out


def _licence_text(folder):
    for name in LICENCE_FILES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as stream:
                return stream.read(4096)
    return None


def gpl_placement(root, files, runtime=RUNTIME):
    """Problems with where GPL files sit: {relative path: text naming its licence} for each candidate file."""
    own = _licence_text(root)
    if own is None or GPL_TEXT.search(own):
        return []  # no licence of its own to protect, or the repository is GPL itself
    runtime = tuple(r.rstrip("/") + "/" for r in runtime)
    problems = []
    for rel, text in sorted(files.items()):
        if not GPL.search(text):
            continue
        if rel.startswith(runtime):
            problems.append(f"{rel}: GPL code under a runtime path ({', '.join(runtime)}); GPL-sourced code never "
                            "goes into anything compiled into a game library")
            continue
        folder = os.path.dirname(rel)
        while folder:
            licence = _licence_text(os.path.join(root, folder))
            if licence is not None:
                if not GPL_TEXT.search(licence):
                    folder = None  # the nearest licence file is not the GPL
                break
            folder = os.path.dirname(folder)
        if not folder:
            problems.append(f"{rel}: GPL code outside a build-time tool folder with its own GPL licence file")
    return problems


def check(root, runtime=RUNTIME):
    """Return a list of problems; empty when CREDITS.md and the headers agree."""
    path = os.path.join(root, "CREDITS.md")
    if not os.path.isfile(path):
        return ["CREDITS.md is missing"]
    with open(path, encoding="utf-8") as stream:
        listed = listed_files(stream.read())
    headed = headed_files(root)
    problems = []
    for rel, head in headed.items():
        if rel not in listed:
            problems.append(f"{rel}: has a copyright or SPDX header but is not listed in CREDITS.md")
        elif ONLY.search(head) and "GPL-3.0-only" not in listed[rel]:
            problems.append(f"{rel}: its header is GPL-3.0-only; mark its CREDITS.md line GPL-3.0-only")
    for rel in art_files(root):
        if rel not in listed:
            problems.append(f"{rel}: an image or font with no CREDITS.md line (licence and source)")
    for rel, rest in listed.items():
        if not os.path.isfile(os.path.join(root, rel)):
            problems.append(f"{rel}: listed in CREDITS.md but missing")
        elif rel not in headed and not is_art(rel):
            problems.append(f"{rel}: listed in CREDITS.md but has lost its original header")
        if is_art(rel):
            if not names(rest, ART_LICENCES):
                problems.append(f"{rel}: CREDITS.md line names none of {', '.join(ART_LICENCES)}")
            if not FROM.search(rest):
                problems.append(f"{rel}: CREDITS.md line gives no source (\"..., from SOURCE\")")
        elif not names(rest, LICENCES):
            problems.append(f"{rel}: CREDITS.md line names none of {', '.join(LICENCES)}")
    candidates = {rel: head for rel, head in headed.items()}
    for rel, rest in listed.items():
        candidates[rel] = candidates.get(rel, "") + "\n" + rest
    problems += gpl_placement(root, candidates, runtime)
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check CREDITS.md against the files' copyright headers")
    ap.add_argument("--root", default=".")
    ap.add_argument("--runtime", action="append", default=[], metavar="PATH",
                    help="another folder compiled into a game library (repeatable), besides " + ", ".join(RUNTIME))
    args = ap.parse_args(argv)
    if not os.path.isdir(args.root):
        print(f"credits: {args.root}: not a folder", file=sys.stderr)
        return 2
    problems = check(args.root, RUNTIME + tuple(args.runtime))
    for line in problems:
        print(f"CREDITS {line}")
    print(f"credits: {'FAIL' if problems else 'PASS'} ({len(problems)} problems)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
