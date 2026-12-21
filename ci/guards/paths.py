#!/usr/bin/env python3
"""Path guard: no private, game-derived or generated files in a tree, judged by path alone (standard library only).

    python3 ci/guards/paths.py [--root DIR] [--tracked | --walk] [--rules FILE] [--allow FILE]

Lists git's tracked files plus untracked files that are not ignored (--tracked: the index only; --walk: every file
under --root, for a bundle or an export tree) and fails on any path that

- has a part with a blocked extension (game containers and executables, extracted media, build products, saves,
  logs, images: see EXTENSIONS), folders included, so x.elf/readme.txt is blocked too;
- has a blocked folder anywhere in it (local, .godot, __pycache__, result) or a part starting with .env.

Every part is compared without case: Local/, .GODOT/ and Result/ are blocked like their lowercase names.

Nothing is opened, so a 10 GB archive costs nothing. Images are blocked by default: a repository's own or credited
art (see credits.py) is let through by name in --allow.

Per-repository files; each line needs a reason after "#", and a line without one is an error:
- --rules FILE: "+EXT", "-EXT", "+dir:NAME" or "-dir:NAME" to add to or drop from the defaults ("+.ktx  # reason").
- --allow FILE: exact paths that pass anyway ("menus/godot-splash.png  # CC BY 4.0, credited").

Exit 0 clean, 1 findings (one "PATHS path" line each), 2 bad usage.
Origin: rc-godot tooling/tools/check_paths.py (f689b45), generalised: per-repository rules and allow files in place of
the hard-coded R&C art list and layout, and --walk.
"""
import argparse
import os
import subprocess
import sys

EXTENSIONS = set(
    "glb gltf bin pyc psarc elf core dxt tex rgba so uid scn pkg iso self exe log pck rap sfo dll o vram dat ps3 "
    "xvag bnk bik sav mp4 png zip trace save dmp wav webp jpg jpeg".split())
FOLDERS = {"local", ".godot", "__pycache__", "result"}


class Usage(Exception):
    pass


def read_lines(path):
    """[(line number, text before '#')] for a per-repository file whose every line gives a reason."""
    out = []
    with open(path, encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            body, sep, reason = line.partition("#")
            if not sep or not reason.strip() or not body.strip():
                raise Usage(f"{path}:{number}: give a reason after '#'")
            out.append((number, body.strip()))
    return out


def rules(path):
    extensions, folders = set(EXTENSIONS), set(FOLDERS)
    for number, body in read_lines(path) if path else []:
        sign, rest = body[:1], body[1:].strip()
        if sign not in "+-" or not rest:
            raise Usage(f"{path}:{number}: expected +EXT, -EXT, +dir:NAME or -dir:NAME")
        target, item = (folders, rest[4:]) if rest.startswith("dir:") else (extensions, rest.lstrip(".").lower())
        if not item or "/" in item:
            raise Usage(f"{path}:{number}: bad entry {body!r}")
        (target.add if sign == "+" else target.discard)(item)
    return extensions, folders


def part_blocked(part, extensions, folders):
    """One lowercased path part: a blocked folder name, a .env name, or a blocked extension."""
    return part in folders or part.startswith(".env") or ("." in part and part.rsplit(".", 1)[1] in extensions)


def blocked(path, extensions, folders):
    """Every part of the path is checked without case, folders included: Local/, .GODOT/ and x.ELF/readme.txt are
    blocked like local/, .godot/ and x.elf."""
    folders = {name.lower() for name in folders}
    return any(part_blocked(part, extensions, folders) for part in path.lower().split("/"))


def listing(root, tracked, walk):
    if walk:
        found = []
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
                found.append(os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/"))
        return found
    command = ["git", "-C", root, "ls-files", "-z", "--cached"]
    if not tracked:
        command += ["--others", "--exclude-standard"]
    try:
        raw = subprocess.run(command, check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Usage(f"{root}: not a git work tree ({exc}); use --walk for a plain folder")
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]


def check(root, tracked=False, walk=False, rules_file=None, allow_file=None):
    extensions, folders = rules(rules_file)
    allowed = {body for _, body in read_lines(allow_file)} if allow_file else set()
    return sorted(p for p in set(listing(root, tracked, walk)) if p not in allowed and blocked(p, extensions, folders))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--tracked", action="store_true", help="the index only")
    mode.add_argument("--walk", action="store_true", help="every file under --root (not a git tree)")
    ap.add_argument("--rules", default=None, help="+EXT/-EXT/+dir:NAME/-dir:NAME lines, each with a reason")
    ap.add_argument("--allow", default=None, help="exact paths that pass, each with a reason")
    args = ap.parse_args(argv)
    try:
        if not os.path.isdir(args.root):
            raise Usage(f"{args.root}: not a folder")
        found = check(args.root, args.tracked, args.walk, args.rules, args.allow)
    except (Usage, OSError) as exc:
        print(f"paths: {exc}", file=sys.stderr)
        return 2
    for path in found:
        print(f"PATHS {path!a}")
    print(f"paths: {'FAIL' if found else 'PASS'} ({len(found)} blocked paths)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
