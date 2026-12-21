#!/usr/bin/env python3
"""Get the Loom a port pins, without Nix and without git submodules (standard library only, one file).

A port copies this file into its own repository (it depends on nothing else in Loom) next to a pin file:

    {"commit": "<40 hex>", "sha256": "<64 hex>",
     "url": "https://github.com/undecuple/loom/archive/<commit>.tar.gz"}

    python3 tools/bootstrap_loom.py [--pin loom.pin.json] [--dest third_party/loom] [--yes] [--offline FILE]

- If DEST is a git checkout (a submodule) at the pinned commit, it is used as it is. At another commit it is refused.
- If DEST holds an archive this script unpacked for the same commit (its .loom-pin.json stamp), it is used as it is.
- Otherwise the archive is downloaded after one confirmation (--yes answers it), or taken from --offline FILE, and
  its SHA-256 is checked before anything is unpacked. A wrong hash is refused and nothing is kept. The archive must
  hold one top folder and no absolute paths, '..' parts or links that leave it.
- DEST is replaced only when it carries the stamp; a folder made by anything else is refused, never removed.

Exit codes: 0 Loom is in place, 1 a refusal (the message says which), 2 bad usage.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

STAMP = ".loom-pin.json"
CHUNK = 1 << 20


class PinError(Exception):
    pass


def load_pin(path):
    with open(path, encoding="utf-8") as f:
        pin = json.load(f)
    if not re.fullmatch(r"[0-9a-f]{40}", str(pin.get("commit", ""))):
        raise PinError(f"{path}: commit must be 40 lowercase hex digits")
    if not re.fullmatch(r"[0-9a-f]{64}", str(pin.get("sha256", ""))):
        raise PinError(f"{path}: sha256 must be 64 lowercase hex digits")
    if not str(pin.get("url", "")).startswith(("https://", "file://")):
        raise PinError(f"{path}: url must be https://")
    return pin


def state(dest, pin):
    """'ready' (usable as it is), 'absent', or 'replace' (our own stamp for another commit). Raises on a folder that
    is not ours or a checkout at another commit."""
    if not os.path.lexists(dest):
        return "absent"
    if os.path.exists(os.path.join(dest, ".git")):
        try:
            head = subprocess.run(["git", "-C", dest, "rev-parse", "HEAD"], capture_output=True, text=True,
                                  check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as e:
            raise PinError(f"{dest} is a git checkout, but its commit can't be read: {e}")
        if head != pin["commit"]:
            raise PinError(f"{dest} is a git checkout at {head}, the pin is {pin['commit']}; "
                           "run `git submodule update` (or check out the pinned commit)")
        return "ready"
    try:
        with open(os.path.join(dest, STAMP), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        raise PinError(f"{dest} exists and was not made by bootstrap_loom.py; move it away first")
    if st.get("commit") == pin["commit"] and st.get("sha256") == pin["sha256"]:
        return "ready"
    return "replace"


def _safe(member, top):
    name = member.name
    parts = name.split("/")
    if name.startswith("/") or ".." in parts or parts[0] != top:
        return False
    if member.issym() or member.islnk():
        target = os.path.normpath(os.path.join(os.path.dirname(name), member.linkname))
        if os.path.isabs(member.linkname) or not (target == top or target.startswith(top + "/")):
            return False
    return member.isfile() or member.isdir() or member.issym() or member.islnk()


def unpack(archive, dest):
    """Unpack a .tar.gz with one top folder into dest (its contents become dest's)."""
    with tarfile.open(archive, "r:gz") as t:
        members = t.getmembers()
        tops = {m.name.split("/")[0] for m in members if m.name not in ("", "pax_global_header")}
        if len(tops) != 1:
            raise PinError(f"the archive has {len(tops)} top-level entries, expected one folder")
        top = tops.pop()
        for m in members:
            if m.name == "pax_global_header":
                continue
            if not _safe(m, top):
                raise PinError(f"unsafe entry in the archive: {m.name}")
        tmp = dest + ".unpack"
        if os.path.lexists(tmp):
            shutil.rmtree(tmp)
        t.extractall(tmp, members=[m for m in members if m.name != "pax_global_header"], filter="tar")
    os.replace(os.path.join(tmp, top), dest)
    os.rmdir(tmp)


def bootstrap(pin, dest, offline=None, confirm=None, opener=None):
    """Make dest the pinned Loom. Returns 'ready' when nothing had to change, else 'installed'."""
    st = state(dest, pin)
    if st == "ready":
        return "ready"
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    if offline is None:
        if confirm is None or not confirm(f"Download Loom {pin['commit'][:12]} from {pin['url']}?"):
            raise PinError("download declined; pass --offline with the archive, or add Loom as a git submodule")
        opener = opener or (lambda url: urllib.request.urlopen(url, timeout=120))
        archive = dest + ".download"
        h = hashlib.sha256()
        with opener(pin["url"]) as r, open(archive, "wb") as f:
            for b in iter(lambda: r.read(CHUNK), b""):
                h.update(b)
                f.write(b)
    else:
        archive = offline
        h = hashlib.sha256()
        with open(archive, "rb") as f:
            for b in iter(lambda: f.read(CHUNK), b""):
                h.update(b)
    try:
        if h.hexdigest() != pin["sha256"]:
            raise PinError(f"the archive's SHA-256 is {h.hexdigest()}, the pin is {pin['sha256']}; not used")
        new = dest + ".new"
        if os.path.lexists(new):
            shutil.rmtree(new)
        unpack(archive, new)
        if not os.path.isfile(os.path.join(new, "VERSION")):
            shutil.rmtree(new)
            raise PinError("the archive is not a Loom tree (no VERSION file)")
        with open(os.path.join(new, STAMP), "w", encoding="utf-8") as f:
            json.dump({"commit": pin["commit"], "sha256": pin["sha256"], "url": pin["url"]}, f, indent=1)
            f.write("\n")
        if st == "replace":
            shutil.rmtree(dest)
        os.replace(new, dest)
    finally:
        if offline is None and os.path.exists(archive):
            os.unlink(archive)
    return "installed"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pin", default="loom.pin.json")
    ap.add_argument("--dest", default=os.path.join("third_party", "loom"))
    ap.add_argument("--yes", action="store_true", help="answer the download confirmation")
    ap.add_argument("--offline", help="the pinned archive, already downloaded; nothing is downloaded")
    args = ap.parse_args(argv)

    def ask(text):
        print(text)
        try:
            return input("[y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False

    try:
        pin = load_pin(args.pin)
        got = bootstrap(pin, args.dest, offline=args.offline, confirm=(lambda t: True) if args.yes else ask)
        print(f"bootstrap_loom: Loom {pin['commit'][:12]} {'already in place' if got == 'ready' else 'installed'} "
              f"at {args.dest}")
        return 0
    except (PinError, OSError, ValueError, tarfile.TarError) as e:
        print(f"bootstrap_loom: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
