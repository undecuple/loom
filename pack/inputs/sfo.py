#!/usr/bin/env python3
"""PARAM.SFO reader: a PS3 title's identity (TITLE_ID, APP_VER, VERSION, CATEGORY, TITLE) from its metadata file.

    python3 pack/inputs/sfo.py PARAM.SFO [--json] [--key NAME]

PARAM.SFO is a small key-value table at the root of a disc's PS3_GAME folder or an installed title's folder. It is
never encrypted. parse() returns {key: value}: text for formats 0x0004 and 0x0204 (UTF-8, trailing NULs dropped),
an int for 0x0404. Every offset is bounds-checked; a short, malformed or duplicated table is a ValueError, and files
over 1 MiB are refused. build() writes a synthetic table, for tests. Standard library only.
Origin: the parsing half of rc-godot tooling/tools/media.py (5832fca), extended from TITLE_ID to every entry.
"""
import argparse
import json
import struct
import sys

MAGIC = b"\x00PSF"
LIMIT = 1 << 20
TEXT, TEXT_Z, INT = 0x0004, 0x0204, 0x0404


def parse(raw):
    if len(raw) < 20 or raw[:4] != MAGIC:
        raise ValueError("not a PARAM.SFO (no PSF header)")
    keys, data, count = struct.unpack_from("<III", raw, 8)
    if not 20 + 16 * count <= keys <= data <= len(raw):
        raise ValueError("PARAM.SFO tables are out of bounds")
    out = {}
    for i in range(count):
        key_off, fmt, length, capacity, offset = struct.unpack_from("<HHIII", raw, 20 + 16 * i)
        end = raw.find(b"\0", keys + key_off, data)
        if keys + key_off >= data or end < 0 or length > capacity or data + offset + capacity > len(raw):
            raise ValueError(f"PARAM.SFO entry {i} is out of bounds")
        try:
            name = raw[keys + key_off:end].decode("ascii")
        except UnicodeDecodeError:
            raise ValueError(f"PARAM.SFO entry {i} has a non-ASCII key") from None
        if not name or name in out:
            raise ValueError(f"PARAM.SFO key {name!r} is empty or repeated")
        value = raw[data + offset:data + offset + length]
        if fmt == INT:
            if length != 4:
                raise ValueError(f"PARAM.SFO {name}: an integer entry must be 4 bytes")
            out[name] = struct.unpack("<I", value)[0]
        elif fmt in (TEXT, TEXT_Z):
            try:
                out[name] = value.rstrip(b"\0").decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError(f"PARAM.SFO {name}: not UTF-8 text") from None
        else:
            raise ValueError(f"PARAM.SFO {name}: unknown format 0x{fmt:04x}")
    return out


def read(path):
    with open(path, "rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError(f"{path}: larger than 1 MiB, not a PARAM.SFO")
    return parse(raw)


def build(entries):
    """A PARAM.SFO for {key: str or int}, keys in the given order (for tests and synthetic fixtures)."""
    key_table, data_table, index = b"", b"", b""
    for name, value in entries.items():
        if isinstance(value, int):
            payload, fmt = struct.pack("<I", value), INT
        else:
            payload, fmt = value.encode("utf-8") + b"\0", TEXT_Z
        capacity = (len(payload) + 3) & ~3
        index += struct.pack("<HHIII", len(key_table), fmt, len(payload), capacity, len(data_table))
        key_table += name.encode("ascii") + b"\0"
        data_table += payload.ljust(capacity, b"\0")
    key_table = key_table.ljust((len(key_table) + 3) & ~3, b"\0")
    keys = 20 + len(index)
    return MAGIC + struct.pack("<IIII", 0x101, keys, keys + len(key_table), len(entries)) + index + key_table + data_table


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--key", default=None, help="print only this entry")
    args = ap.parse_args(argv)
    try:
        table = read(args.path)
    except (OSError, ValueError) as exc:
        print(f"sfo: {exc}", file=sys.stderr)
        return 2
    if args.key:
        if args.key not in table:
            print(f"sfo: no {args.key} entry", file=sys.stderr)
            return 1
        print(table[args.key])
    elif args.json:
        print(json.dumps(table, indent=1, ensure_ascii=False))
    else:
        for name, value in table.items():
            print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
