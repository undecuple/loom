#!/usr/bin/env python3
"""Weft's lift stand-in: turn the executable's PowerPC functions into C++ in the shape a route B PPU lifter emits.

    python3 tools/lift_ppc.py EBOOT.ELF OUT_DIR

It reads the ELF's PT_LOAD segments and the function table at the start of the data segment (u32 count, then u32
entry addresses), decodes each function from its entry to its `blr`, and writes:

    OUT_DIR/ppu_recomp.h          the context struct, func_entry and the table's declaration
    OUT_DIR/ppu_recomp_000.cpp    one `void func_XXXXXXXX(ppu_context* ctx)` per function
    OUT_DIR/ppu_recomp_table.cpp  the function table, in entry order

A real lifter handles the whole PowerPC instruction set, calls, branches and the guest memory; this one knows only
the instructions Weft uses (addi/li, addis/lis, mulli, ori, xori, andi., add, rlwinm, blr) and stops on anything
else, naming the address and the word. Exit 0 on success, 1 when it meets an instruction it can't lift, 2 on a bad
file. Standard library only.
"""
import os
import struct
import sys

HEADER = """/* Lifted from the player's executable by samples/weft/tools/lift_ppc.py; generated, never committed. */
#pragma once
#include <stdint.h>

struct ppu_context {
  uint64_t gpr[32];
  uint32_t cr;
  uint64_t lr, ctr;
  uint32_t xer;
  uint64_t cia;
};
typedef void (*recomp_func)(ppu_context *);
struct func_entry { uint64_t addr; recomp_func fn; const char *name; };
extern const func_entry function_table[];
extern const uint64_t function_table_count;
"""


class Bad(Exception):
    pass


class Unliftable(Exception):
    pass


def segments(elf):
    if elf[:4] != b"\x7fELF" or elf[4] != 2 or elf[5] != 2:
        raise Bad("not a 64-bit big-endian ELF")
    if struct.unpack_from(">H", elf, 18)[0] != 21:
        raise Bad("not a PowerPC64 executable")
    phoff, = struct.unpack_from(">Q", elf, 32)
    phentsize, phnum = struct.unpack_from(">HH", elf, 54)
    segs = []
    for i in range(phnum):
        p_type, p_flags, off, va, _, filesz, _, _ = struct.unpack_from(">IIQQQQQQ", elf, phoff + i * phentsize)
        if p_type == 1:
            if off + filesz > len(elf):
                raise Bad(f"segment {i} runs past the end of the file")
            segs.append({"va": va, "off": off, "size": filesz, "exec": bool(p_flags & 1)})
    return segs


def read32(elf, segs, va):
    for s in segs:
        if s["va"] <= va and va + 4 <= s["va"] + s["size"]:
            return struct.unpack_from(">I", elf, s["off"] + va - s["va"])[0]
    raise Bad(f"address 0x{va:x} is outside every segment")


def sext(v, bits):
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def u64(v):
    return f"0x{v & 0xFFFFFFFFFFFFFFFF:x}ull"


def lift_one(word, va):
    """One instruction as C++ lines; None for blr."""
    op = word >> 26
    d, a, b = (word >> 21) & 31, (word >> 16) & 31, (word >> 11) & 31
    imm = word & 0xFFFF
    g = lambda r: f"ctx->gpr[{r}]"  # noqa: E731
    if word == 0x4E800020:
        return None
    if op == 14:                                   # addi (li when rA = 0)
        src = u64(sext(imm, 16)) if a == 0 else f"{g(a)} + {u64(sext(imm, 16))}"
        return [f"{g(d)} = {src};"]
    if op == 15:                                   # addis (lis when rA = 0)
        val = u64(sext(imm, 16) << 16)
        return [f"{g(d)} = {val};" if a == 0 else f"{g(d)} = {g(a)} + {val};"]
    if op == 7:                                    # mulli: the low 64 bits of the product
        return [f"{g(d)} = {g(a)} * {u64(sext(imm, 16))};"]
    if op in (24, 26, 28):                         # ori, xori, andi.: rA = rS op UIMM
        s, ra = d, a
        sym = {24: "|", 26: "^", 28: "&"}[op]
        lines = [f"{g(ra)} = {g(s)} {sym} 0x{imm:x}ull;"]
        if op == 28:                               # andi. records CR0: LT, GT, EQ from the signed result, plus SO
            lines.append(f"ctx->cr = (ctx->cr & 0x0fffffffu) | ((int64_t){g(ra)} < 0 ? 0x80000000u : "
                         f"(int64_t){g(ra)} > 0 ? 0x40000000u : 0x20000000u) | ((ctx->xer >> 3) & 0x10000000u);")
        return lines
    if op == 31 and (word >> 1) & 0x3FF == 266 and not word & 1 and not (word >> 10) & 1:   # add
        return [f"{g(d)} = {g(a)} + {g(b)};"]
    if op == 21 and not word & 1:                  # rlwinm: rotate the low word, then mask
        s, ra, sh, mb, me = d, a, b, (word >> 6) & 31, (word >> 1) & 31
        mask = 0
        bit = mb
        while True:
            mask |= 1 << (31 - bit)
            if bit == me:
                break
            bit = (bit + 1) & 31
        rot = f"(uint32_t){g(s)}" if sh == 0 else f"(((uint32_t){g(s)} << {sh}) | ((uint32_t){g(s)} >> {32 - sh}))"
        if mb > me:                                # a wrapping mask also keeps the rotated high word
            return [f"{{ uint64_t w = (uint32_t)({rot}); {g(ra)} = ((w << 32) | w) & 0x{mask | (mask << 32):x}ull; }}"]
        return [f"{g(ra)} = (uint64_t)((uint32_t)({rot}) & 0x{mask:x}u);"]
    raise Unliftable(f"0x{va:08x}: can't lift 0x{word:08x} (primary opcode {op})")


def lift(elf):
    segs = segments(elf)
    data = [s for s in segs if not s["exec"]]
    if not data:
        raise Bad("no data segment holds the function table")
    table = data[0]["va"]
    count = read32(elf, segs, table)
    if not 1 <= count <= 4096:
        raise Bad(f"function table count {count} is implausible")
    funcs = []
    for i in range(count):
        entry = read32(elf, segs, table + 4 + 4 * i)
        if not any(s["exec"] and s["va"] <= entry < s["va"] + s["size"] for s in segs):
            raise Bad(f"function {i}'s entry 0x{entry:x} is not in an executable segment")
        lines, va = [], entry
        while True:
            body = lift_one(read32(elf, segs, va), va)
            if body is None:
                break
            lines += [f"  /* {va:08x} */ " + body[0]] + ["  " + x for x in body[1:]]
            va += 4
            if va - entry > 0x10000:
                raise Unliftable(f"function at 0x{entry:x} has no blr within 64 KiB")
        lines.append(f"  ctx->cia = ctx->lr; /* {va:08x} blr */")
        funcs.append((entry, lines))
    return funcs


def write(out, funcs):
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "ppu_recomp.h"), "w") as f:
        f.write(HEADER)
    with open(os.path.join(out, "ppu_recomp_000.cpp"), "w") as f:
        f.write('#include "ppu_recomp.h"\n\n')
        for entry, lines in funcs:
            f.write(f"void func_{entry:08x}(ppu_context *ctx) {{\n" + "\n".join(lines) + "\n}\n\n")
    with open(os.path.join(out, "ppu_recomp_table.cpp"), "w") as f:
        f.write('#include "ppu_recomp.h"\n\n')
        f.writelines(f"void func_{e:08x}(ppu_context *ctx);\n" for e, _ in funcs)
        f.write("\nconst func_entry function_table[] = {\n")
        f.writelines(f'  {{0x{e:x}ull, func_{e:08x}, "func_{e:08x}"}},\n' for e, _ in funcs)
        f.write(f"}};\nconst uint64_t function_table_count = {len(funcs)};\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: lift_ppc.py EBOOT.ELF OUT_DIR", file=sys.stderr)
        return 2
    try:
        with open(argv[0], "rb") as f:
            funcs = lift(f.read())
    except (Bad, OSError, struct.error) as e:
        print(f"lift_ppc: {e}", file=sys.stderr)
        return 2
    except Unliftable as e:
        print(f"lift_ppc: {e}", file=sys.stderr)
        return 1
    write(argv[1], funcs)
    print(f"lift_ppc: {len(funcs)} functions, {sum(len(l) for _, l in funcs)} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
