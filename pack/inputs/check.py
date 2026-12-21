#!/usr/bin/env python3
"""Check a folder of supplied input files against a manifest of names, sizes and SHA-256 hashes.

    python3 pack/inputs/check.py check MANIFEST.json FOLDER [--json REPORT.json] [--ignore-case] [--strict]
    python3 pack/inputs/check.py make FOLDER [--out MANIFEST.json] [--title NAME] [--allow-encrypted]

Manifest format (JSON):

    {
      "title": "free text, shown in the report",
      "files": [
        {"path": "relative/path/inside/the/folder", "size": 1234, "sha256": "64 lowercase hex digits",
         "optional": false}
      ]
    }

An optional "identity" entry names the title's PARAM.SFO and the values it must hold, checked before any file is
hashed, so the wrong game or version fails at once with what was found:

    "identity": {"path": "PS3_GAME/PARAM.SFO", "TITLE_ID": "BCES00000", "APP_VER": "01.29"}

Paths use forward slashes, are relative to FOLDER and may not contain "." or ".." parts. "optional" defaults to
false: a missing optional file is reported but does not fail the check; a present one must still match.

check exits 0 when every required file is present and matches, 1 when any file is missing or differs (or, with
--strict, when FOLDER holds files the manifest doesn't list), and 2 on a bad manifest or folder. Sizes are compared
before hashing, so a wrong file fails fast. Links are followed; the report marks files reached through a link.
make writes a manifest for every regular file under FOLDER, for a maintainer to create a title's manifest from
their own copy. Manifests describe a player's own files: keep real ones out of public repositories if asked to.

Route B builds take the player's already-decrypted files. A file that doesn't match its entry is sniffed: if it still
starts with an encrypted container's header (SELF/SPRX "SCE", EDAT/SDAT "NPD", package "PKG"), the report says so and
what to supply instead. make refuses a folder holding such containers unless --allow-encrypted. Only the first bytes
are read; nothing here opens, decrypts or holds keys for any container.
"""
import argparse
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sfo  # noqa: E402

HEX = re.compile(r"[0-9a-f]{64}")
CHUNK = 1 << 20

# Headers of the encrypted containers a player might supply by mistake: (magic, label, what to supply instead).
CONTAINERS = (
    (b"SCE\x00", "encrypted SELF/SPRX (SCE header)", "your own decrypted ELF or PRX"),
    (b"NPD\x00", "encrypted EDAT/SDAT (NPD header)", "the decrypted file"),
    (b"\x7fPKG", "PKG package", "the installed files, decrypted"),
)


class ManifestError(ValueError):
    pass


def safe_parts(path):
    parts = path.split("/")
    if not path or path.startswith("/") or "\\" in path or any(p in ("", ".", "..") for p in parts):
        raise ManifestError(f"unsafe or malformed path {path!r}")
    return parts


def load_manifest(path):
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ManifestError(f"cannot read manifest: {error}") from None
    if not isinstance(data, dict) or not isinstance(data.get("files"), list) or not data["files"]:
        raise ManifestError("manifest needs a non-empty files list")
    seen = set()
    for entry in data["files"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ManifestError("every file entry needs a path")
        safe_parts(entry["path"])
        key = entry["path"].lower()
        if key in seen:
            raise ManifestError(f"duplicate path {entry['path']} (paths must differ ignoring case)")
        seen.add(key)
        size = entry.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ManifestError(f"{entry['path']}: size must be a non-negative integer")
        if not isinstance(entry.get("sha256"), str) or not HEX.fullmatch(entry["sha256"]):
            raise ManifestError(f"{entry['path']}: sha256 must be 64 lowercase hex digits")
        if not isinstance(entry.get("optional", False), bool):
            raise ManifestError(f"{entry['path']}: optional must be true or false")
    identity = data.get("identity")
    if identity is not None:
        if not isinstance(identity, dict) or not isinstance(identity.get("path"), str):
            raise ManifestError("identity needs the PARAM.SFO path")
        safe_parts(identity["path"])
        wanted = {k: v for k, v in identity.items() if k != "path"}
        if not wanted or not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in wanted.values()):
            raise ManifestError("identity needs at least one PARAM.SFO key with a text or integer value")
    return data


def check_identity(identity, root, ignore_case=False):
    """{path, expected, found, status} for the manifest's PARAM.SFO identity."""
    expected = {k: v for k, v in identity.items() if k != "path"}
    row = {"path": identity["path"], "expected": expected}
    path = locate(root, identity["path"], ignore_case)
    if path is None or not os.path.isfile(path):
        row["status"] = "missing"
        return row
    try:
        table = sfo.read(path)
    except (OSError, ValueError) as error:
        row["status"] = f"unreadable: {error}"
        return row
    row["found"] = {k: table.get(k) for k in expected}
    row["status"] = "ok" if row["found"] == expected else "differs"
    return row


def locate(root, rel, ignore_case):
    """Return the on-disk path for rel under root, or None."""
    path = os.path.join(root, *rel.split("/"))
    if os.path.lexists(path) or not ignore_case:
        return path if os.path.lexists(path) else None
    current = root
    for part in rel.split("/"):
        try:
            names = os.listdir(current)
        except OSError:
            return None
        match = [n for n in names if n.lower() == part.lower()]
        if len(match) != 1:
            return None
        current = os.path.join(current, match[0])
    return current


def through_link(root, path):
    rel = os.path.relpath(path, root)
    current = root
    for part in rel.split(os.sep):
        current = os.path.join(current, part)
        if os.path.islink(current):
            return True
    return False


def container(path):
    """Return (label, hint) when path starts with an encrypted container's header, else None."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(4)
    except OSError:
        return None
    for magic, label, hint in CONTAINERS:
        if head == magic:
            return label, hint
    return None


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def walk(root):
    for folder, dirs, files in os.walk(root, followlinks=True):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                yield os.path.relpath(full, root).replace(os.sep, "/"), full


def check(manifest, root, ignore_case=False, strict=False):
    identity = None
    if manifest.get("identity"):
        identity = check_identity(manifest["identity"], root, ignore_case)
        if identity["status"] != "ok":  # the wrong game or version: hash nothing
            return {"title": manifest.get("title", ""), "folder": os.path.abspath(root), "identity": identity,
                    "files": [], "extras": [], "strict": strict, "pass": False}
    results, found = [], set()
    for entry in manifest["files"]:
        rel, optional = entry["path"], entry.get("optional", False)
        row = {"path": rel, "optional": optional, "expected_size": entry["size"]}
        path = locate(root, rel, ignore_case)
        if path is None or not os.path.isfile(path):
            row["status"] = "missing" if path is None else "not a file"
        else:
            found.add(os.path.realpath(path))
            row["link"] = through_link(root, path)
            if ignore_case and os.path.relpath(path, root).replace(os.sep, "/") != rel:
                row["found_as"] = os.path.relpath(path, root).replace(os.sep, "/")
            try:
                size = os.path.getsize(path)
                row["size"] = size
                if size != entry["size"]:
                    row["status"] = "size differs"
                else:
                    row["status"] = "ok" if sha256(path) == entry["sha256"] else "hash differs"
            except OSError as error:
                row["status"] = f"unreadable: {error.strerror}"
            if row["status"] in ("size differs", "hash differs"):
                found_container = container(path)
                if found_container:
                    row["status"] = "encrypted"
                    row["container"], row["supply"] = found_container
        row["fails"] = row["status"] != "ok" and not (optional and row["status"] == "missing")
        results.append(row)
    extras = [rel for rel, full in walk(root) if os.path.realpath(full) not in found]
    failed = any(r["fails"] for r in results) or (strict and bool(extras))
    return {"title": manifest.get("title", ""), "folder": os.path.abspath(root), "identity": identity,
            "files": results, "extras": extras, "strict": strict, "pass": not failed}


def text_report(report):
    ok = sum(r["status"] == "ok" for r in report["files"])
    lines = [f"Input check{': ' + report['title'] if report['title'] else ''}",
             f"Folder: {report['folder']}",
             f"Result: {'PASS' if report['pass'] else 'FAIL'} ({ok} of {len(report['files'])} files match)"]
    identity = report.get("identity")
    if identity:
        if identity["status"] == "differs":
            notes = [f"{k} {identity['found'][k]}, expected {v}" for k, v in identity["expected"].items()
                     if identity["found"].get(k) != v]
            lines.append(f"  FAIL {identity['path']}: a different title or version ({'; '.join(notes)}); "
                         "no files were checked")
        elif identity["status"] != "ok":
            lines.append(f"  FAIL {identity['path']}: {identity['status']}; no files were checked")
        else:
            lines.append(f"  ok   {identity['path']}: " + ", ".join(f"{k} {v}" for k, v in identity["found"].items()))
    for r in report["files"]:
        if r["status"] == "ok" and not r.get("found_as") and not r.get("link"):
            continue
        notes = []
        if r["status"] == "size differs":
            notes.append(f"size {r['size']}, expected {r['expected_size']}")
        if r["status"] == "encrypted":
            notes.append(f"this is an {r['container']}; supply {r['supply']}")
        if r.get("found_as"):
            notes.append(f"found as {r['found_as']}")
        if r.get("link"):
            notes.append("through a link")
        mark = "FAIL" if r["fails"] else ("note" if r["status"] != "ok" or notes else "ok")
        lines.append(f"  {mark:4} {r['path']}: {r['status']}{' (optional)' if r['optional'] else ''}"
                     f"{'; ' + '; '.join(notes) if notes else ''}")
    if report["extras"]:
        label = "FAIL" if report["strict"] else "note"
        lines.append(f"  {label} {len(report['extras'])} file(s) not in the manifest, e.g. {report['extras'][0]}")
    return "\n".join(lines)


def make(root, title="", allow_encrypted=False):
    found = list(walk(root))
    if not found:
        raise ManifestError("no files under the folder")
    if not allow_encrypted:
        wrapped = [(rel, sniffed[0]) for rel, full in found if (sniffed := container(full))]
        if wrapped:
            listed = "; ".join(f"{rel} ({label})" for rel, label in wrapped[:5])
            more = f" and {len(wrapped) - 5} more" if len(wrapped) > 5 else ""
            raise ManifestError(f"{len(wrapped)} encrypted container(s): {listed}{more}. Manifests list the "
                                "decrypted files a build reads; pass --allow-encrypted only for a file the port "
                                "really reads as it is")
    files = [{"path": rel, "size": os.path.getsize(full), "sha256": sha256(full)} for rel, full in found]
    return {"title": title, "files": files}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="check FOLDER against MANIFEST")
    c.add_argument("manifest")
    c.add_argument("folder")
    c.add_argument("--json", help="also write the report as JSON to this path")
    c.add_argument("--ignore-case", action="store_true", help="match path parts case-insensitively")
    c.add_argument("--strict", action="store_true", help="fail when the folder holds files the manifest lacks")
    m = sub.add_parser("make", help="write a manifest for every file under FOLDER")
    m.add_argument("folder")
    m.add_argument("--out", help="manifest path (default: standard output)")
    m.add_argument("--title", default="")
    m.add_argument("--allow-encrypted", action="store_true",
                   help="list files that start with an encrypted container header instead of refusing")
    args = parser.parse_args(argv)
    if not os.path.isdir(args.folder):
        print(f"inputs: {args.folder} is not a folder", file=sys.stderr)
        return 2
    try:
        if args.command == "make":
            text = json.dumps(make(args.folder, args.title, args.allow_encrypted), indent=1) + "\n"
            if args.out:
                with open(args.out, "w", encoding="utf-8") as stream:
                    stream.write(text)
            else:
                sys.stdout.write(text)
            return 0
        report = check(load_manifest(args.manifest), args.folder, args.ignore_case, args.strict)
    except ManifestError as error:
        print(f"inputs: {error}", file=sys.stderr)
        return 2
    print(text_report(report))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as stream:
            json.dump(report, stream, indent=1)
            stream.write("\n")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
