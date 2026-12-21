#!/usr/bin/env python3
"""Install Loom's Godot addon (addons/port_kit) into a port's Godot project, or check an installed copy
(standard library only).

    python3 LOOM/localbuild/use/install_addon.py PROJECT [--with-tests]
    python3 LOOM/localbuild/use/install_addon.py PROJECT --check

LOOM is the Loom checkout this script is in: a git submodule, an archive unpacked by bootstrap_loom.py, or a Nix
store path. The copy goes to PROJECT/addons/port_kit with a stamp (.loom-addon.json) that records Loom's version, the
commit when it is known, and every file's SHA-256.

- Install refuses an addons/port_kit folder without the stamp: it was not made here, so it may hold the port's own
  files. A stamped folder is replaced as a whole (an upgrade or a downgrade). The .uid files Godot generated for files
  that still exist are kept, so the port's scenes keep resolving their uid:// references.
- The addon's own tests (test/ folders) are left out unless --with-tests.
- --check compares the installed copy with its stamp and with this Loom: a changed, missing or extra file fails it
  (Godot's own .uid and .import files are ignored). Use it in a port's CI to catch edits made to the copy.

Exit codes: 0 done or the copy matches, 1 a refusal or a mismatch (the message says which), 2 bad usage.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LOOM = os.path.dirname(os.path.dirname(HERE))
ADDON = os.path.join("addons", "port_kit")
STAMP = ".loom-addon.json"
GODOT_OWN = (".uid", ".import")


class UseError(Exception):
    pass


def loom_version(loom=LOOM):
    with open(os.path.join(loom, "VERSION"), encoding="utf-8") as f:
        return f.read().strip()


def loom_commit(loom=LOOM):
    """The commit of this Loom: from git when it is a checkout, from bootstrap_loom.py's stamp when it is an
    unpacked archive, else None (a Nix store path carries no commit; the flake lock records it)."""
    if os.path.exists(os.path.join(loom, ".git")):
        try:
            out = subprocess.run(["git", "-C", loom, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
            return out.stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    try:
        with open(os.path.join(loom, ".loom-pin.json"), encoding="utf-8") as f:
            return json.load(f).get("commit")
    except (OSError, ValueError):
        return None


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def addon_files(src, with_tests=False):
    """Relative paths (forward slashes) of the addon's files to install, sorted."""
    out = []
    for d, dirs, files in os.walk(src):
        rel_d = os.path.relpath(d, src)
        dirs[:] = sorted(x for x in dirs if x != "__pycache__" and (with_tests or x != "test"))
        for n in sorted(files):
            if n.endswith(GODOT_OWN) or n.endswith(".pyc") or n == STAMP:
                continue
            out.append(n if rel_d == "." else f"{rel_d.replace(os.sep, '/')}/{n}")
    return sorted(out)


def install(project, loom=LOOM, with_tests=False):
    if not os.path.isfile(os.path.join(project, "project.godot")):
        raise UseError(f"{project} has no project.godot")
    src = os.path.join(loom, ADDON)
    dest = os.path.join(project, ADDON)
    if os.path.lexists(dest) and not os.path.isfile(os.path.join(dest, STAMP)):
        raise UseError(f"{dest} exists and was not installed by Loom (no {STAMP}); move it away first")
    files = addon_files(src, with_tests)
    new = dest + ".new"
    if os.path.lexists(new):
        shutil.rmtree(new)
    stamp = {"loom_version": loom_version(loom), "commit": loom_commit(loom), "with_tests": with_tests, "files": {}}
    for rel in files:
        s = os.path.join(src, *rel.split("/"))
        t = os.path.join(new, *rel.split("/"))
        os.makedirs(os.path.dirname(t), exist_ok=True)
        shutil.copyfile(s, t)
        stamp["files"][rel] = _sha256(t)
    if os.path.isdir(dest):  # keep Godot's .uid files for files that still exist
        for d, _, names in os.walk(dest):
            for n in names:
                if n.endswith(".uid"):
                    rel = os.path.relpath(os.path.join(d, n), dest).replace(os.sep, "/")
                    if rel[:-4] in stamp["files"]:
                        shutil.copyfile(os.path.join(d, n), os.path.join(new, *rel.split("/")))
    with open(os.path.join(new, STAMP), "w", encoding="utf-8") as f:
        json.dump(stamp, f, indent=1, sort_keys=True)
        f.write("\n")
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    os.replace(new, dest)
    return stamp


def check(project, loom=LOOM):
    """Problems with the installed copy, as text lines (empty: it matches its stamp and this Loom)."""
    dest = os.path.join(project, ADDON)
    try:
        with open(os.path.join(dest, STAMP), encoding="utf-8") as f:
            stamp = json.load(f)
    except (OSError, ValueError):
        return [f"{dest}: no readable {STAMP}; install it with install_addon.py"]
    problems = []
    have = set(addon_files(dest, with_tests=True))
    want = stamp.get("files", {})
    for rel in sorted(have - set(want)):
        problems.append(f"extra: {rel}")
    for rel in sorted(set(want) - have):
        problems.append(f"missing: {rel}")
    for rel in sorted(set(want) & have):
        if _sha256(os.path.join(dest, *rel.split("/"))) != want[rel]:
            problems.append(f"changed in the project: {rel}")
    src = os.path.join(loom, ADDON)
    source = set(addon_files(src, stamp.get("with_tests", False)))
    if source != set(want) or any(_sha256(os.path.join(src, *r.split("/"))) != want[r] for r in source & set(want)):
        problems.append(f"installed from Loom {stamp.get('loom_version')} {stamp.get('commit') or ''}".rstrip()
                        + f", which differs from this Loom {loom_version(loom)} {loom_commit(loom) or ''}".rstrip()
                        + "; install again to update")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", help="the port's Godot project folder (holds project.godot)")
    ap.add_argument("--with-tests", action="store_true", help="also install the addon's test/ folders")
    ap.add_argument("--check", action="store_true", help="compare the installed copy instead of installing")
    args = ap.parse_args(argv)
    try:
        if args.check:
            problems = check(args.project)
            for p in problems:
                print(f"  {p}")
            print(f"install_addon --check: {'FAIL' if problems else 'PASS'}")
            return 1 if problems else 0
        stamp = install(args.project, with_tests=args.with_tests)
        print(f"install_addon: port_kit from Loom {stamp['loom_version']} {stamp['commit'] or '(commit unknown)'}, "
              f"{len(stamp['files'])} files, into {os.path.join(args.project, ADDON)}")
        return 0
    except (UseError, OSError) as e:
        print(f"install_addon: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
