"""Fetch a pinned toolchain after one confirmation, or take it from an offline bundle (standard library only).

Moved from kz3-godot port_kit/fetch.py (21aeaee) under MIT. Changes: tools are linked into ROOT/bin as hard links
named <tool>.exe on Windows (symlinks there need special rights), the messages name Loom, and macOS disk
images (.dmg, archive "dmg") unpack through hdiutil and ditto.

Toolchain manifest (JSON):

    {"format": "port-kit-toolchain/1",
     "components": [
       {"name": "cmake", "version": "3.31.6", "url": "https://.../cmake-3.31.6-linux-x86_64.tar.gz",
        "sha256": "<64 hex>",              (or "sha512": "<128 hex>"; "TO-FILL" = not pinned yet: refused)
        "archive": "tar" | "zip" | "file", "strip_top": true, "dest": "cmake",
        "bin": {"cmake": "bin/cmake"},     tool name -> path inside the unpacked folder
        "license": "BSD-3-Clause"}]}

fetch(components, root, ...) installs each component into ROOT/<dest>, checks the archive's hash before unpacking,
refuses unsafe archive members, writes ROOT/<dest>/.port-kit-stamp.json and links each tool into ROOT/bin.
Downloads happen only after confirm(text) returns True, once for the whole list. With offline=DIR the archives
are read from DIR (named as the last part of each URL) and nothing is downloaded; the hashes are checked the same way.
make_bundle(components, DIR) writes such a folder for players without network access.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

HEX = {"sha256": re.compile(r"[0-9a-f]{64}"), "sha512": re.compile(r"[0-9a-f]{128}")}
STAMP = ".port-kit-stamp.json"
CHUNK = 1 << 20


class FetchError(Exception):
    pass


def load(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("format") != "port-kit-toolchain/1" or not isinstance(data.get("components"), list):
        raise FetchError("toolchain manifest: bad format")
    return data


def pin(c):
    """(algorithm, hex) of a pinned component, or None when its hash is not filled in."""
    for algo, rx in HEX.items():
        v = c.get(algo)
        if isinstance(v, str) and rx.fullmatch(v):
            return algo, v
    return None


def archive_name(c):
    return os.path.basename(urllib.parse.urlparse(c["url"]).path)


def installed(c, root):
    try:
        with open(os.path.join(root, c["dest"], STAMP)) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return False
    p = pin(c)
    return bool(p) and st.get("hash") == list(p) and st.get("version") == c.get("version")


def for_tools(manifest, tools):
    """The components that provide the given tool names."""
    out = []
    for c in manifest["components"]:
        if set(c.get("bin", {})) & set(tools) and c not in out:
            out.append(c)
    return out


def _hash_file(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def _download(url, dest, algo, opener):
    h = hashlib.new(algo)
    tmp = dest + ".part"
    with opener(url) as r, open(tmp, "wb") as f:
        while True:
            b = r.read(CHUNK)
            if not b:
                break
            h.update(b)
            f.write(b)
    os.replace(tmp, dest)
    return h.hexdigest()


def _safe_member(name):
    parts = name.replace("\\", "/").split("/")
    return not (name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name) or ".." in parts)


def _unpack(c, archive, target):
    kind = c.get("archive", "file")
    if kind == "file":
        os.makedirs(target)
        shutil.copyfile(archive, os.path.join(target, archive_name(c)))
        return
    os.makedirs(target)
    if kind == "zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                if not _safe_member(info.filename):
                    raise FetchError(f"{c['name']}: unsafe path in archive: {info.filename}")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise FetchError(f"{c['name']}: link in archive: {info.filename}")
            for info in z.infolist():
                z.extract(info, target)
                perm = (info.external_attr >> 16) & 0o777
                if perm and not info.is_dir():
                    os.chmod(os.path.join(target, info.filename), perm)
    elif kind == "tar":
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                if not _safe_member(m.name):
                    raise FetchError(f"{c['name']}: unsafe path in archive: {m.name}")
            t.extractall(target, filter="data")
    elif kind == "dmg":
        _unpack_dmg(c, archive, target)
    else:
        raise FetchError(f"{c['name']}: unknown archive kind {kind}")
    if c.get("strip_top"):
        tops = os.listdir(target)
        if len(tops) == 1 and os.path.isdir(os.path.join(target, tops[0])):
            inner = os.path.join(target, tops[0])
            for n in os.listdir(inner):
                os.replace(os.path.join(inner, n), os.path.join(target, n))
            os.rmdir(inner)


def _unpack_dmg(c, archive, target, run=subprocess.run, system=None, mkdtemp=tempfile.mkdtemp):
    """Copy the .app bundles out of a macOS disk image (read-only attach, then ditto). macOS only."""
    if (system or platform.system()) != "Darwin":
        raise FetchError(f"{c['name']}: a .dmg image unpacks only on macOS")
    mnt = mkdtemp(prefix="loom-dmg-")
    try:
        run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mnt, archive], check=True,
            capture_output=True)
        try:
            apps = [n for n in os.listdir(mnt) if n.endswith(".app")]
            if not apps:
                raise FetchError(f"{c['name']}: no .app in the disk image")
            for app in apps:
                run(["ditto", os.path.join(mnt, app), os.path.join(target, app)], check=True, capture_output=True)
        finally:
            run(["hdiutil", "detach", mnt, "-quiet"], check=False, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as e:
        raise FetchError(f"{c['name']}: unpacking the disk image failed: {e}")
    finally:
        if os.path.isdir(mnt) and not os.listdir(mnt):
            os.rmdir(mnt)


def _remove_own(path):
    """Remove a component folder only when it carries our stamp or is our own unfinished .new folder."""
    if not os.path.lexists(path):
        return
    if path.endswith(".new") or os.path.exists(os.path.join(path, STAMP)):
        shutil.rmtree(path)
    else:
        raise FetchError(f"{path} exists and was not made by this tool; move it away first")


def link_bins(c, root):
    bindir = os.path.join(root, "bin")
    os.makedirs(bindir, exist_ok=True)
    for tool, rel in c.get("bin", {}).items():
        src = os.path.join(root, c["dest"], *rel.split("/"))
        if not os.path.isfile(src):
            raise FetchError(f"{c['name']}: {rel} is missing after unpacking")
        os.chmod(src, os.stat(src).st_mode | 0o111)
        if os.name == "nt":
            dst = os.path.join(bindir, tool if tool.lower().endswith(".exe") else tool + ".exe")
            if os.path.lexists(dst):
                os.unlink(dst)
            try:
                os.link(src, dst)        # a hard link needs no special rights on NTFS
            except OSError:
                shutil.copy2(src, dst)   # another volume: a copy
            continue
        dst = os.path.join(bindir, tool)
        if os.path.lexists(dst):
            os.unlink(dst)
        os.symlink(os.path.relpath(src, bindir), dst)


def describe(components):
    lines = []
    for c in components:
        lines.append(f"  {c['name']} {c.get('version', '')}: {c['url']} ({c.get('license', 'licence: see notice')})")
    return "\n".join(lines)


def fetch(components, root, offline=None, confirm=None, opener=None, out=print):
    """Install the components that are not installed yet. Returns the names installed."""
    todo = [c for c in components if not installed(c, root)]
    if not todo:
        return []
    unpinned = [c["name"] for c in todo if not pin(c)]
    if unpinned:
        raise FetchError("not pinned yet (no verified hash in the toolchain manifest): " + ", ".join(unpinned)
                         + "; install these tools yourself or use a bundle that pins them")
    if offline is None:
        if confirm is None or not confirm("Loom will download:\n" + describe(todo)):
            raise FetchError("download declined; install the tools yourself or pass an offline bundle")
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=60))
    dl = os.path.join(root, "downloads")
    os.makedirs(dl, exist_ok=True)
    done = []
    for c in todo:
        algo, want = pin(c)
        name = archive_name(c)
        if offline is not None:
            src = os.path.join(offline, name)
            if not os.path.isfile(src):
                raise FetchError(f"{c['name']}: {name} is not in the offline bundle {offline}")
            got = _hash_file(src, algo)
        else:
            src = os.path.join(dl, name)
            out(f"PROGRESS fetch name={c['name']} url={c['url']}")
            got = _download(c["url"], src, algo, opener)
        if got != want:
            if offline is None:
                os.unlink(src)
            raise FetchError(f"{c['name']}: {algo} of {name} is {got}, the manifest pins {want}; not used")
        target = os.path.join(root, c["dest"])
        _remove_own(target + ".new")
        _unpack(c, src, target + ".new")
        with open(os.path.join(target + ".new", STAMP), "w") as f:
            json.dump({"name": c["name"], "version": c.get("version"), "hash": [algo, want], "url": c["url"]}, f)
        _remove_own(target)
        os.replace(target + ".new", target)
        link_bins(c, root)
        done.append(c["name"])
    return done


def make_bundle(components, out_dir, manifest_path=None, opener=None, confirm=None):
    """Download every component's archive into out_dir (hash-checked), for an offline build."""
    unpinned = [c["name"] for c in components if not pin(c)]
    if unpinned:
        raise FetchError("cannot bundle components that are not pinned: " + ", ".join(unpinned))
    if confirm is not None and not confirm("Loom will download into the bundle:\n" + describe(components)):
        raise FetchError("download declined")
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=60))
    os.makedirs(out_dir, exist_ok=True)
    for c in components:
        algo, want = pin(c)
        dest = os.path.join(out_dir, archive_name(c))
        if not (os.path.isfile(dest) and _hash_file(dest, algo) == want):
            got = _download(c["url"], dest, algo, opener)
            if got != want:
                os.unlink(dest)
                raise FetchError(f"{c['name']}: {algo} mismatch ({got})")
    if manifest_path:
        shutil.copyfile(manifest_path, os.path.join(out_dir, os.path.basename(manifest_path)))
