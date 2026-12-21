"""Verified local generations: each build's outputs in an immutable folder named by its manifest's SHA-256.

A store folder holds one folder per generation (manifest.json plus runtime/) and selected.json, which names the
current generation and the one before it. One writer at a time.

    publish(store, stage, provenance, required, engine, check)  inventory stage/runtime, write its manifest, verify,
                                         run check(runtime), verify again, move it in and select it; returns the identity.
                                         A generation already there is reused if it verifies; a damaged one is moved
                                         to store/quarantine/ and replaced by the stage
    select(store, identity, required, engine)    verify a generation and make it current (the old one becomes previous)
    selected(store, required, engine, slot)      (runtime folder, manifest) of the current or previous generation
    verify(folder, identity, required, engine)   the manifest's checksum, schema, engine, revision, settings, inputs,
                                         dependency lock and every output's size and SHA-256; raises ValueError

provenance must hold revision (a 40-digit commit), inputs (name -> SHA-256), settings (non-empty) and lock, the
dependency lock's digest from dependency_lock(). A port sets LOCK_FILE to its own lock file (nix/flake.lock); a
generation built under another lock is refused until it is rebuilt. Outputs must be regular, non-empty files; links
are refused. A crash at any point leaves the previous selection usable; a crash while a damaged generation is being
replaced leaves it unselectable until the next publish of the same outputs.

Origin: kz2-godot tools/generation.py (a9a053e), under MIT. The lock file became the LOCK_FILE setting.
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from store import atomic, canonical, digest, key  # noqa: E402

# The port's dependency lock. Ports set this to their own nix/flake.lock; PORT_LOCK_FILE overrides it.
LOCK_FILE = Path(os.environ.get("PORT_LOCK_FILE") or Path(__file__).resolve().parents[2]/"nix"/"flake.lock")


def fingerprint(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected regular file {path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dependency_lock():
    return fingerprint(Path(LOCK_FILE))


def inventory(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("runtime directory unavailable")
    records = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ValueError(f"unexpected link {name}")
        if path.is_dir():
            continue
        size = path.stat().st_size
        if not size:
            raise ValueError(f"empty output {name}")
        records[name] = [size, fingerprint(path)]
    return records


def state(store):
    path = store / "selected.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or set(data) not in ({"current"}, {"current", "previous"}):
        raise ValueError("invalid generation selection")
    for value in data.values():
        key(value)
    return data


def verify(folder, identity, required, engine):
    if folder.is_symlink():
        raise ValueError("unexpected generation link")
    data = (folder / "manifest.json").read_bytes()
    if digest(data) != key(identity):
        raise ValueError("manifest checksum mismatch")
    meta = json.loads(data)
    if (not isinstance(meta, dict) or canonical(meta) != data
            or type(meta.get("schema")) is not int or meta["schema"] != 1
            or meta.get("complete") is not True or meta.get("engine") != engine
            or not re.fullmatch("[0-9a-f]{40}", str(meta.get("revision", "")))
            or not isinstance(meta.get("settings"), dict) or not meta["settings"]
            or not isinstance(meta.get("inputs"), dict) or not meta["inputs"]
            or not isinstance(meta.get("outputs"), dict)):
        raise ValueError("unsupported or incomplete generation, check the engine and rebuild")
    if key(meta.get("lock")) != dependency_lock():
        raise ValueError("dependency lock changed, use the matching checkout or rebuild under the new lock")
    for value in meta["inputs"].values():
        key(value)
    actual = inventory(folder / "runtime")
    expected = meta["outputs"]
    if not required <= actual.keys():
        raise ValueError("missing required output " + min(required - actual.keys()))
    if canonical(actual) != canonical(expected):
        mismatch = next(name for name in sorted(actual.keys() | expected.keys())
                        if canonical(actual.get(name)) != canonical(expected.get(name)))
        raise ValueError(f"damaged or unexpected file {mismatch}, rebuild or roll back")
    return meta


def select(store, identity, required, engine):
    folder = store / key(identity)
    meta = verify(folder, identity, required, engine)
    previous = state(store)
    if previous.get("current") != identity:
        chosen = {"current": identity}
        if previous:
            chosen["previous"] = previous["current"]
        atomic(store / "selected.json", canonical(chosen))
    return meta


def publish(store, stage, provenance, required, engine, check):
    runtime = stage / "runtime"
    outputs = inventory(runtime)
    data = canonical(dict(provenance, schema=1, complete=True, engine=engine, outputs=outputs))
    identity = digest(data)
    atomic(stage / "manifest.json", data)
    verify(stage, identity, required, engine)
    check(runtime)
    verify(stage, identity, required, engine)
    target = store / identity
    if target.exists() or target.is_symlink():
        try:
            verify(target, identity, required, engine)        # a healthy generation is reused untouched
        except (OSError, ValueError):
            quarantine(store, target)                         # damaged: the verified stage replaces it
    if not target.exists():
        os.rename(stage, target)
    select(store, identity, required, engine)
    return identity


def quarantine(store, target):
    """Move a damaged generation to store/quarantine/<identity>.<n>, kept for inspection and never selected.

    A crash after this move and before the stage moves in leaves the identity without a folder: selecting it fails
    until the next publish of the same outputs moves a verified stage in."""
    folder = store / "quarantine"
    folder.mkdir(exist_ok=True)
    n = 1
    while (folder / f"{target.name}.{n}").exists():
        n += 1
    os.rename(target, folder / f"{target.name}.{n}")


def selected(store, required, engine, slot="current"):
    identity = state(store).get(slot)
    if not identity:
        raise ValueError(f"no {slot} generation, build a complete import first")
    folder = store / identity
    return folder / "runtime", verify(folder, identity, required, engine)
