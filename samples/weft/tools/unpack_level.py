#!/usr/bin/env python3
"""Weft's level step: take level/pillars.json out of the player's data.psarc and check its shape.

    python3 tools/unpack_level.py DATA.PSARC OUT_DIR

Writes OUT_DIR/pillars.json. Exit 1 when the archive has no level or the level is malformed, 2 on bad usage.
"""
import json
import os
import sys
import tempfile

LOOM = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
sys.path.insert(0, os.path.join(LOOM, "pack", "psarc"))
import psarc  # noqa: E402


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: unpack_level.py DATA.PSARC OUT_DIR", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with psarc.Archive(argv[0]) as archive:
                psarc.extract(archive, tmp, only=["level/pillars.json"])
        except (psarc.PsarcError, OSError) as e:
            print(f"unpack_level: {e}", file=sys.stderr)
            return 1
        path = os.path.join(tmp, "level", "pillars.json")
        if not os.path.isfile(path):
            print("unpack_level: the archive has no level/pillars.json", file=sys.stderr)
            return 1
        with open(path) as f:
            level = json.load(f)
    pillars = level.get("pillars")
    if level.get("schema") != "weft/level/1" or not isinstance(pillars, list) or not pillars:
        print("unpack_level: not a weft/level/1 level", file=sys.stderr)
        return 1
    for p in pillars:
        if len(p.get("position", [])) != 3 or len(p.get("size", [])) != 3 or not isinstance(p.get("function"), int):
            print(f"unpack_level: pillar {p.get('name', '?')} is malformed", file=sys.stderr)
            return 1
    os.makedirs(argv[1], exist_ok=True)
    with open(os.path.join(argv[1], "pillars.json"), "w") as f:
        json.dump(level, f, indent=1, sort_keys=True)
    print(f"unpack_level: {len(pillars)} pillars")
    return 0


if __name__ == "__main__":
    sys.exit(main())
