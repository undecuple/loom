#!/usr/bin/env python3
"""Read the firmware import table of the player's decrypted PS3 executable: which library functions it imports, by
module and NID. Static: it reads the file and runs nothing.

    elf_imports.py EBOOT.ELF [--out local/imports/elf.json]

The table is read the way the lifter and the port's loader read it: PT_PROC_PRX_PARAM (0x60000002) gives
libstub_start..libstub_end, and each module entry there names a library and points at its NID table. Every pointer
must land in a PT_LOAD segment's file bytes; anything else refuses the file (exit 1) and says why. An encrypted SELF
is refused: the build takes the player's already-decrypted executable only.

Output, "loom.elf-imports/1": the modules (name and function, variable and TLS-variable counts) and the function
imports (module and NID), in table order. No addresses. It is game-derived, so it belongs in the port's ignored
local/ folder.
"""
import argparse
import json
import struct
import sys

PT_LOAD = 1
PT_PRX_PARAM = 0x60000002
PRX_PARAM_MAGIC = 0x1B434CEC


class ElfError(Exception):
    pass


def be16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def be32(b, o):
    return struct.unpack_from(">I", b, o)[0]


def be64(b, o):
    return struct.unpack_from(">Q", b, o)[0]


def read_imports(data):
    if data[:4] == b"SCE\0":
        raise ElfError("this is an encrypted SELF; the build takes the player's decrypted executable only")
    if len(data) < 64 or data[:4] != b"\x7fELF":
        raise ElfError("not an ELF file")
    if data[4] != 2 or data[5] != 2:
        raise ElfError(f"not a 64-bit big-endian ELF (class {data[4]}, data {data[5]})")
    if be16(data, 16) != 2:
        raise ElfError(f"ELF type 0x{be16(data, 16):04X} is not an executable (ET_EXEC)")
    if be16(data, 18) != 21:
        raise ElfError(f"ELF machine {be16(data, 18)} is not the PPC64 Cell PPU (21)")
    phoff, phentsize, phnum = be64(data, 32), be16(data, 54), be16(data, 56)
    if phentsize < 56 or phnum == 0 or phoff > len(data) or phentsize * phnum > len(data) - phoff:
        raise ElfError("the program headers are not inside the file")
    loads, prx = [], None
    for i in range(phnum):
        p = phoff + i * phentsize
        ptype, offset, vaddr, filesz = be32(data, p), be64(data, p + 8), be64(data, p + 16), be64(data, p + 32)
        if ptype == PT_LOAD and filesz:
            if offset > len(data) or filesz > len(data) - offset:
                raise ElfError(f"segment {i} is not inside the file")
            loads.append((vaddr, offset, filesz))
        elif ptype == PT_PRX_PARAM:
            prx = (offset, filesz)

    def at(va, n):
        for vaddr, offset, filesz in loads:
            if vaddr <= va and n <= filesz and va - vaddr <= filesz - n:
                return offset + (va - vaddr)
        return None

    def cstr(va):
        out = bytearray()
        for i in range(128):
            o = at(va + i, 1)
            if o is None:
                return None
            c = data[o]
            if c == 0:
                return out.decode("ascii") if out else None
            if not 0x20 <= c <= 0x7E:
                return None
            out.append(c)
        return None

    result = {"schema": "loom.elf-imports/1", "modules": [], "imports": []}
    if prx is None:
        return result
    offset, size = prx
    if offset > len(data) or size > len(data) - offset or size < 0x20:
        raise ElfError("PT_PROC_PRX_PARAM is not a 0x20-byte block inside the file")
    if be32(data, offset + 4) != PRX_PARAM_MAGIC:
        raise ElfError(f"PT_PROC_PRX_PARAM: magic 0x{be32(data, offset + 4):08X} is not 0x{PRX_PARAM_MAGIC:08X}")
    start, end = be32(data, offset + 24), be32(data, offset + 28)
    if end < start:
        raise ElfError(f"import table: libstub_end 0x{end:08X} is below libstub_start 0x{start:08X}")
    va = start
    while va < end:
        m = at(va, 0x1C)
        if m is None:
            raise ElfError(f"import table: the module entry at 0x{va:08X} is outside the loaded file bytes")
        entry_size = data[m]
        if entry_size < 0x1C or entry_size > end - va:
            raise ElfError(f"import table: the module entry at 0x{va:08X} has size 0x{entry_size:X}")
        num_func, num_var, num_tls = be16(data, m + 6), be16(data, m + 8), be16(data, m + 10)
        name = cstr(be32(data, m + 0x10))
        if name is None:
            raise ElfError(f"import table: the module entry at 0x{va:08X} names no readable library")
        nids = be32(data, m + 0x14)
        t = at(nids, num_func * 4) if num_func else None
        if num_func and t is None:
            raise ElfError(f"import table: {name}'s {num_func} NIDs are outside the loaded file bytes")
        result["modules"].append({"name": name, "num_func": num_func, "num_var": num_var, "num_tlsvar": num_tls})
        for i in range(num_func):
            result["imports"].append({"module": name, "nid": f"0x{be32(data, t + 4 * i):08X}"})
        va += entry_size
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("elf")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    try:
        with open(args.elf, "rb") as f:
            table = read_imports(f.read())
    except (OSError, ElfError, struct.error) as e:
        print(f"elf_imports: {args.elf}: {e}", file=sys.stderr)
        return 1
    text = json.dumps(table, indent=1) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    print(f"ELF_IMPORTS modules={len(table['modules'])} imports={len(table['imports'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
