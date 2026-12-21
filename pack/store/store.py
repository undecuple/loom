"""Content-addressed store helpers: SHA-256 identities, canonical JSON and atomic writes.

    digest(data)       hex SHA-256 of bytes
    canonical(value)   compact, key-sorted ASCII JSON; NaN and infinity refused, so equal values give equal bytes
    key(value)         returns value if it is a 64-digit lowercase hex identity, else raises ValueError
    atomic(path, data) writes through a synced temporary file in the same folder, then renames it into place

Origin: kz2-godot tools/fixture_store.py (a9a053e), the generic part, under MIT.
"""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def key(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid object identity")
    return value


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stage:
        stage.write(data)
        stage.flush()
        os.fsync(stage.fileno())
    os.replace(stage.name, path)
