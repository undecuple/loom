#!/usr/bin/env python3
"""PSARC reader: list, read and extract the entries of a PlayStation archive (.psarc), streaming (standard library).

    python3 pack/psarc/psarc.py info    ARCHIVE [--json]
    python3 pack/psarc/psarc.py list    ARCHIVE [--json]
    python3 pack/psarc/psarc.py cat     ARCHIVE NAME > out
    python3 pack/psarc/psarc.py extract ARCHIVE DEST [--only GLOB ...] [--sha256 LIST.json]

The format (version 1.x): a 32-byte big-endian header ("PSAR", version, compression "zlib" or "lzma", TOC length,
entry size, entry count, block size, flags), the entry table (MD5 of the name, first block index, 40-bit size and
40-bit offset per entry), then the block-size table (2, 3 or 4 bytes a block, by block size). Entry 0 is the manifest:
the names of entries 1..n, one per line. A name may appear more than once (real archives do this): find() and
cat return the first, list shows every entry, and info counts the repeated names. Each block is stored raw when its stored size equals its real size (a 0 in
the table means a whole block), and otherwise zlib or LZMA ("alone" framing) on its own. Offsets are 40-bit, so
archives past 4 GB work; blocks are read one at a time, so memory stays at a few blocks whatever the entry size.

Everything is bounds-checked against the file: a short, malformed or inconsistent archive is a PsarcError, never a
crash or a read outside the file. Encrypted archives are refused with what to supply instead: an encrypted TOC (flag
4), or an EDAT/SDAT ("NPD") or SELF ("SCE") container instead of a PSARC. Nothing here decrypts or holds keys.
Extraction writes only inside DEST, refuses names with "..", empty parts or a NUL, and never writes through a link
inside it. build() writes a synthetic archive for tests.
Origin: written for Loom (MIT); the reading approach follows rc-godot tooling/tools/psarc_toc.py
(5832fca) and the synthetic builder its synthetic.py, both rewritten with bounds checks and streaming.
"""
import argparse
import array
import contextlib
import fnmatch
import hashlib
import itertools
import json
import lzma
import os
import re
import secrets
import struct
import sys
import zlib

MAGIC = b"PSAR"
HEADER = struct.Struct(">4sHH4sIIIII")
FLAG_IGNORECASE, FLAG_ABSOLUTE, FLAG_ENCRYPTED = 1, 2, 4
CONTAINERS = ((b"NPD\x00", "an encrypted EDAT/SDAT (NPD header)"), (b"SCE\x00", "an encrypted SELF (SCE header)"))
MAX_BLOCK = 1 << 26
MAX_MANIFEST = 1 << 24
MAX_NAME = 4096
MAX_LZMA_MEMORY = 1 << 27  # for a block: a dictionary of up to MAX_BLOCK, and the decoder's own needs
# What Windows doesn't take as a plain name: a drive or stream (:), wildcards, control characters, a device, and a
# dot or space at the end, which it drops.
WINDOWS_NAME = re.compile(
    r'[:*?"<>|\x00-\x1f]|[. ]$|'
    r'^(con|prn|aux|nul|(com|lpt)[1-9¹²³]|conin\$|conout\$) *(\.|$)',
    re.IGNORECASE)


class PsarcError(ValueError):
    pass


def block_width(block_size):
    return 2 if block_size <= 1 << 16 else 3 if block_size <= 1 << 24 else 4


class Entry:
    __slots__ = ("index", "name", "md5", "first_block", "size", "offset")

    def __init__(self, index, md5, first_block, size, offset):
        self.index, self.name, self.md5, self.first_block, self.size, self.offset = index, None, md5, first_block, size, offset

    def as_dict(self):
        return {"index": self.index, "name": self.name, "size": self.size, "offset": self.offset,
                "first_block": self.first_block}


class Archive:
    def __init__(self, path):
        self.path = path
        self.stream = open(path, "rb")
        try:
            self._read_toc()
        except Exception:
            self.stream.close()
            raise

    def close(self):
        self.stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _read_toc(self):
        self.file_size = os.fstat(self.stream.fileno()).st_size
        head = self.stream.read(HEADER.size)
        for magic, what in CONTAINERS:
            if head[:4] == magic:
                raise PsarcError(f"{self.path}: this is {what}, not a PSARC; supply the decrypted archive")
        if len(head) < HEADER.size or head[:4] != MAGIC:
            raise PsarcError(f"{self.path}: not a PSARC (no PSAR header)")
        (_, self.major, self.minor, comp, self.toc_length, self.entry_size, self.count, self.block_size,
         self.flags) = HEADER.unpack(head)
        if self.major != 1:
            raise PsarcError(f"{self.path}: PSARC version {self.major}.{self.minor} is not supported (1.x only)")
        if self.flags & FLAG_ENCRYPTED:
            raise PsarcError(f"{self.path}: the archive's table of contents is encrypted (flag 4); "
                             "supply the decrypted archive")
        self.compression = comp.decode("latin1")
        if self.compression not in ("zlib", "lzma"):
            raise PsarcError(f"{self.path}: unknown compression {comp!r}")
        if not 0 < self.block_size <= MAX_BLOCK or self.entry_size < 30 or self.count < 1:
            raise PsarcError(f"{self.path}: bad block size, entry size or entry count")
        table_end = HEADER.size + self.count * self.entry_size
        if not table_end <= self.toc_length <= self.file_size:
            raise PsarcError(f"{self.path}: the table of contents does not fit the file")
        toc = self.stream.read(self.count * self.entry_size)
        self.entries = []
        for i in range(len(toc) // self.entry_size):
            e = toc[i * self.entry_size:i * self.entry_size + 30]
            entry = Entry(i, e[:16], struct.unpack(">I", e[16:20])[0], int.from_bytes(e[20:25], "big"),
                          int.from_bytes(e[25:30], "big"))
            if entry.offset < self.toc_length:  # before the block table is read, which a wrong length could make huge
                raise PsarcError(f"{self.path}: entry {i} lies outside the file's data")
            self.entries.append(entry)
        raw_sizes = self.stream.read(self.toc_length - table_end)
        if len(toc) + len(raw_sizes) != self.toc_length - HEADER.size:
            raise PsarcError(f"{self.path}: truncated table of contents")
        self.width = block_width(self.block_size)
        self.blocks = array.array("I", (int.from_bytes(raw_sizes[k:k + self.width], "big")
                                        for k in range(0, len(raw_sizes) - self.width + 1, self.width)))
        del raw_sizes
        ends = array.array("Q", [0])  # where each block's data ends, counted from the first: entries may share blocks
        ends.extend(itertools.accumulate(size or self.block_size for size in self.blocks))
        for i, entry in enumerate(self.entries):
            needed = -(-entry.size // self.block_size)
            if entry.first_block + needed > len(self.blocks):
                raise PsarcError(f"{self.path}: entry {i} runs past the block table")
            stored = ends[entry.first_block + needed] - ends[entry.first_block]
            if entry.offset + stored > self.file_size:
                raise PsarcError(f"{self.path}: entry {i} lies outside the file")
        self.entries[0].name = ""
        if self.entries[0].size > MAX_MANIFEST:
            raise PsarcError(f"{self.path}: a manifest of {self.entries[0].size} bytes is not supported")
        manifest = self.read(0)
        lines = manifest.count(b"\n") + 1
        if not self.count - 1 <= lines <= self.count:  # before each becomes a string
            raise PsarcError(f"{self.path}: the manifest names {lines} entries, the table has {self.count - 1}")
        names = manifest.replace(b"\r\n", b"\n").split(b"\n")
        longest = max(map(len, names))
        if longest > MAX_NAME:
            raise PsarcError(f"{self.path}: an entry name of {longest} bytes is not supported")
        names = [name.decode("utf-8", "replace") for name in names]
        if names and names[-1] == "" and len(names) == self.count:
            names.pop()
        if len(names) != self.count - 1:
            raise PsarcError(f"{self.path}: the manifest names {len(names)} entries, the table has {self.count - 1}")
        self.by_name, self.duplicates = {}, {}
        for entry, name in zip(self.entries[1:], names):
            entry.name = name
            key = name.lower() if self.flags & FLAG_IGNORECASE else name
            if key in self.by_name:  # real archives repeat names; find() gives the first, all stay listed
                self.duplicates.setdefault(name, [self.by_name[key].index]).append(entry.index)
            else:
                self.by_name[key] = entry

    def find(self, name):
        key = name.lower() if self.flags & FLAG_IGNORECASE else name
        entry = self.by_name.get(key)
        if entry is None and not name.startswith("/"):
            entry = self.by_name.get("/" + key)
        if entry is None:
            raise KeyError(name)
        return entry

    def names_verified(self):
        """How many entries' MD5 matches their manifest name (as stored, upper- and lower-cased): a format check."""
        good = 0
        for entry in self.entries[1:]:
            for form in (entry.name, entry.name.upper(), entry.name.lower()):
                if hashlib.md5(form.encode("utf-8")).digest() == entry.md5:
                    good += 1
                    break
        return good

    def _inflate(self, raw, real):
        try:
            if self.compression == "zlib":
                d = zlib.decompressobj()
                out = d.decompress(raw, real + 1)
            else:
                d = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=MAX_LZMA_MEMORY)
                out = d.decompress(raw, max_length=real + 1)
        except (zlib.error, lzma.LZMAError) as exc:
            if "Memory usage limit" in str(exc):
                raise PsarcError(f"{self.path}: an LZMA block needs more than {MAX_LZMA_MEMORY >> 20} MiB to unpack "
                                 "(its dictionary size)") from None
            raise PsarcError(f"{self.path}: a block does not decompress ({exc})") from None
        if len(out) > real:  # stopped there: a small block can unpack to a thousand times its size
            raise PsarcError(f"{self.path}: a block decodes to more than {real} bytes")
        if not d.eof:
            raise PsarcError(f"{self.path}: a truncated {self.compression} block")
        if len(out) != real:
            raise PsarcError(f"{self.path}: a block decodes to {len(out)} bytes, expected {real}")
        return out

    def chunks(self, entry, limit=None):
        """The entry's bytes, a block at a time (the first `limit` bytes if given)."""
        if isinstance(entry, (int, str)):
            entry = self.entries[entry] if isinstance(entry, int) else self.find(entry)
        want = entry.size if limit is None else min(limit, entry.size)
        done, block, position = 0, entry.first_block, entry.offset
        while done < want:
            real = min(self.block_size, entry.size - done)
            stored = self.blocks[block] or self.block_size
            if stored > 2 * self.block_size + 1024:  # a block that doesn't get smaller is stored as it is
                raise PsarcError(f"{self.path}: block {block} takes {stored} bytes, for a block size of "
                                 f"{self.block_size}")
            self.stream.seek(position)
            raw = self.stream.read(stored)
            if len(raw) != stored:
                raise PsarcError(f"{self.path}: truncated block {block}")
            data = raw if stored == real else self._inflate(raw, real)
            yield data[:want - done]
            done += len(data)
            position += stored
            block += 1

    def read(self, entry, limit=None):
        return b"".join(self.chunks(entry, limit))

    def info(self):
        return {"path": self.path, "version": f"{self.major}.{self.minor}", "compression": self.compression,
                "entries": self.count - 1, "block_size": self.block_size, "flags": self.flags,
                "bytes": self.file_size, "unpacked": sum(e.size for e in self.entries[1:]),
                "duplicate_names": len(self.duplicates)}


def safe_relative(name, windows=os.name == "nt"):
    parts = name.replace("\\", "/").lstrip("/").split("/")
    if (not name or "\0" in name or any(p in ("", ".", "..") for p in parts)
            or windows and any(map(WINDOWS_NAME.search, parts))):
        raise PsarcError(f"refusing the entry name {name!r}")
    return parts


def is_link(path):
    """A symbolic link, or a Windows junction (Python 3.12 and later can tell)."""
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _: False)(path)


def file_id(path):
    """What tells a file from another, whatever its name; None if there is none, or the disk has no file numbers."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return None
    return (status.st_dev, status.st_ino) if status.st_ino else None


def extract(archive, dest, only=(), hashes=None):
    """Write the selected entries under dest; returns [(name, size, sha256)]."""
    real_dest = os.path.realpath(dest)
    os.makedirs(real_dest, exist_ok=True)
    out, written = [], {}
    first = {id(e) for e in archive.by_name.values()}
    for entry in archive.entries[1:]:
        if id(entry) not in first:
            continue  # a repeated name: the first entry is the one extracted
        if only and not any(fnmatch.fnmatchcase(entry.name.lstrip("/"), g.lstrip("/")) for g in only):
            continue
        parts = safe_relative(entry.name)
        folder = real_dest
        for part in parts[:-1]:
            folder = os.path.join(folder, part)
            if is_link(folder):
                raise PsarcError(f"refusing to write through the link {folder}")
            os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, parts[-1])
        if is_link(target):
            raise PsarcError(f"refusing to write through the link {target}")
        earlier = written.get(target) or written.get(file_id(target))  # "a" and "/a", or "a" and "A" on some disks
        if earlier:
            raise PsarcError(f"refusing the entry name {entry.name!r}: it is the same file as {earlier!r}")
        digest = hashlib.sha256()
        temp = os.path.join(folder, f".{secrets.token_hex(16)}.part")
        made = False
        try:
            with open(temp, "xb") as stream:  # "x": a new file, never one or a link that is already there
                made = True
                for chunk in archive.chunks(entry):
                    digest.update(chunk)
                    stream.write(chunk)
            os.replace(temp, target)
        except BaseException as error:  # an interrupt too, before the file is made or after it is renamed
            if made or not isinstance(error, FileExistsError):  # that one is not extract()'s own
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp)
            raise
        written[target] = written[file_id(target)] = entry.name
        written.pop(None, None)
        out.append((entry.name, entry.size, digest.hexdigest()))
    if hashes:
        with open(hashes, "w", encoding="utf-8") as stream:
            json.dump([{"name": n, "size": s, "sha256": h} for n, s, h in out], stream, indent=1)
    return out


def build(path, files, compression="zlib", block_size=65536, flags=0, version=(1, 4), level=9, raw_names=()):
    """Write a synthetic PSARC of [(name, bytes)]; names in raw_names are stored uncompressed (for tests)."""
    def pack(data):
        if compression == "zlib":
            return zlib.compress(data, level)
        lz = [{"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": 1 << 16}]
        return bytes([0x5D]) + struct.pack("<IQ", 1 << 16, len(data)) + lzma.compress(data, lzma.FORMAT_RAW, filters=lz)

    width = block_width(block_size)
    manifest = "\n".join(name for name, _ in files).encode("utf-8")
    items = [("", manifest)] + list(files)
    stored = []
    for name, data in items:
        blocks = []
        for k in range(0, len(data), block_size):
            part = data[k:k + block_size]
            packed = part if name in raw_names else pack(part)
            if len(packed) >= len(part):
                packed = part
            blocks.append(packed)
        stored.append(blocks)
    count = sum(len(b) for b in stored)
    toc_length = HEADER.size + 30 * len(items) + count * width
    table, sizes, payload, first, offset = bytearray(), bytearray(), bytearray(), 0, toc_length
    for (name, data), blocks in zip(items, stored):
        table += hashlib.md5(name.encode("utf-8")).digest() + struct.pack(">I", first)
        table += len(data).to_bytes(5, "big") + offset.to_bytes(5, "big")
        for packed in blocks:
            sizes += (0 if len(packed) == block_size else len(packed)).to_bytes(width, "big")
            payload += packed
            offset += len(packed)
        first += len(blocks)
    head = HEADER.pack(MAGIC, version[0], version[1], compression.encode(), toc_length, 30, len(items), block_size,
                       flags)
    with open(path, "wb") as stream:
        stream.write(head + table + sizes + payload)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="action", required=True)
    for action in ("info", "list"):
        p = sub.add_parser(action)
        p.add_argument("archive")
        p.add_argument("--json", action="store_true")
    p = sub.add_parser("cat")
    p.add_argument("archive")
    p.add_argument("name")
    p = sub.add_parser("extract")
    p.add_argument("archive")
    p.add_argument("dest")
    p.add_argument("--only", action="append", default=[], metavar="GLOB")
    p.add_argument("--sha256", default=None, metavar="LIST.json", help="also write each entry's size and sha256")
    args = ap.parse_args(argv)
    try:
        with Archive(args.archive) as archive:
            if args.action == "info":
                info = dict(archive.info(), names_verified=archive.names_verified())
                print(json.dumps(info, indent=1) if args.json else "\n".join(f"{k}: {v}" for k, v in info.items()))
            elif args.action == "list":
                rows = [e.as_dict() for e in archive.entries[1:]]
                if args.json:
                    print(json.dumps(rows, indent=1))
                else:
                    for row in rows:
                        print(f"{row['size']:>12}  {row['name']}")
            elif args.action == "cat":
                for chunk in archive.chunks(archive.find(args.name)):
                    sys.stdout.buffer.write(chunk)
            else:
                done = extract(archive, args.dest, args.only, args.sha256)
                print(f"extracted {len(done)} entries, {sum(s for _, s, _ in done)} bytes")
    except KeyError as exc:
        print(f"psarc: no entry {exc}", file=sys.stderr)
        return 1
    except (PsarcError, OSError) as exc:
        print(f"psarc: {exc}", file=sys.stderr)
        return 2
    except MemoryError:
        print("psarc: not enough memory", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
