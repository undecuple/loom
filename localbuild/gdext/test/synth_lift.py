#!/usr/bin/env python3
"""Write a synthetic lift in the shape a route B PPU lifter emits, for build tests and scale measurements.

    python3 synth_lift.py OUT_DIR [--functions N] [--chunks K] [--ops M] [--seed S]

OUT_DIR gets ppu_recomp.h (the context struct and helpers), ppu_recomp_000.cpp ... (K chunk files of
`void func_XXXXXXXX(ppu_context* ctx)` bodies: register arithmetic, condition updates, memory through a small guest
array, and calls to later functions, bounded to depth 3 through ctx->thread_id so the checksum stays computable) and ppu_recomp_table.cpp (the function table). Nothing comes
from any game: the bodies are generated from the seed. Checksum: synth_lift_expect() returns what calling
func_00010000 on a zeroed context leaves in gpr[3], computed here in Python, so a test can prove the build linked
and runs the generated code. Standard library only.
"""
import argparse
import os
import random

MASK = (1 << 64) - 1
BASE = 0x10000
HEADER = """/* synthetic lift header (localbuild/gdext/test/synth_lift.py); not from any game */
#pragma once
#include <stdint.h>
#include <string.h>

typedef union { uint8_t b[16]; uint16_t h[8]; uint32_t w[4]; uint64_t d[2]; float f[4]; } ppu_vr;
struct ppu_context {
  uint64_t gpr[32]; double fpr[32]; alignas(16) ppu_vr vr[32];
  uint32_t cr; uint64_t lr; uint64_t ctr; uint32_t xer; uint32_t fpscr; uint32_t vscr; uint64_t cia;
  uint64_t thread_id; uint64_t reserve_addr; uint64_t reserve_value; int reserve_valid; uint32_t vrsave;
};
typedef void (*recomp_func)(ppu_context *);
struct func_entry { uint64_t addr; recomp_func fn; const char *name; };
extern const func_entry function_table[];
extern const uint64_t function_table_count;

/* guest memory: a small array, big-endian like the guest */
extern uint8_t synth_mem[1 << 16];
static inline uint64_t ld64(uint64_t a) { uint64_t v = 0; for (int i = 0; i < 8; i++) v = (v << 8) | synth_mem[(a + i) & 0xFFFF]; return v; }
static inline void st64(uint64_t a, uint64_t v) { for (int i = 7; i >= 0; i--) { synth_mem[(a + i) & 0xFFFF] = (uint8_t)v; v >>= 8; } }
static inline uint32_t cr_cmp(uint64_t a, uint64_t b) { return a < b ? 8u : a > b ? 4u : 2u; }
"""


def generate(functions, ops, seed):
    """Return (bodies as C lines per function, expected gpr[3]). Calls only go to higher-numbered functions, so the
    call graph is acyclic; each function runs its straight-line body once."""
    rng = random.Random(seed)
    plans = []
    for i in range(functions):
        body = []
        for _ in range(ops):
            kind = rng.randrange(6)
            d, a, b = rng.randrange(3, 12), rng.randrange(3, 12), rng.randrange(3, 12)
            imm = rng.randrange(1, 1 << 15)
            body.append((kind, d, a, b, imm))
        callee = i + 1 + rng.randrange(8) if i + 1 < functions and rng.random() < 0.15 else None
        if callee is not None and callee >= functions:
            callee = None
        tail = i + 1 if i + 1 < functions and callee is None and rng.random() < 0.05 else None
        plans.append((body, callee, tail))
    return plans


def simulate(plans, index, gpr, mem, depth=0):
    body, callee, tail = plans[index]
    for kind, d, a, b, imm in body:
        if kind == 0:
            gpr[d] = (gpr[a] + imm) & MASK
        elif kind == 1:
            gpr[d] = (gpr[a] ^ gpr[b]) & MASK
        elif kind == 2:
            gpr[d] = ((gpr[a] << (imm & 31)) | (gpr[a] >> (64 - (imm & 31)))) & MASK if imm & 31 else gpr[a]
        elif kind == 3:
            gpr[d] = (gpr[a] * (imm | 1)) & MASK
        elif kind == 4:
            addr = (imm * 8) & 0xFFFF
            mem[addr] = gpr[a]
        else:
            gpr[d] = (gpr[d] + mem.get((imm * 8) & 0xFFFF, 0)) & MASK
        gpr[3] = (gpr[3] + gpr[d]) & MASK
    if callee is not None and depth < 3:
        simulate(plans, callee, gpr, mem, depth + 1)
    if tail is not None and depth < 3:
        simulate(plans, tail, gpr, mem, depth + 1)


def c_body(index, plans):
    body, callee, tail = plans[index]
    out = []
    for kind, d, a, b, imm in body:
        if kind == 0:
            out.append(f"ctx->gpr[{d}] = ctx->gpr[{a}] + {imm}ull;")
        elif kind == 1:
            out.append(f"ctx->gpr[{d}] = ctx->gpr[{a}] ^ ctx->gpr[{b}];")
        elif kind == 2:
            s = imm & 31
            out.append(f"ctx->gpr[{d}] = (ctx->gpr[{a}] << {s}) | (ctx->gpr[{a}] >> {64 - s});" if s
                       else f"ctx->gpr[{d}] = ctx->gpr[{a}];")
        elif kind == 3:
            out.append(f"ctx->gpr[{d}] = ctx->gpr[{a}] * {imm | 1}ull;")
        elif kind == 4:
            out.append(f"st64({(imm * 8) & 0xFFFF}u, ctx->gpr[{a}]);")
        else:
            out.append(f"ctx->gpr[{d}] += ld64({(imm * 8) & 0xFFFF}u);")
        out.append(f"ctx->gpr[3] += ctx->gpr[{d}]; ctx->cr = cr_cmp(ctx->gpr[{d}], ctx->gpr[3]);")
    return out, callee, tail


def name(index):
    return f"func_{BASE + 4 * index * 16:08X}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out")
    ap.add_argument("--functions", type=int, default=2000)
    ap.add_argument("--chunks", type=int, default=4)
    ap.add_argument("--ops", type=int, default=12, help="operations per function body")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args(argv)
    if args.functions < 1 or args.chunks < 1 or args.ops < 1:
        ap.error("--functions, --chunks and --ops must be at least 1")
    os.makedirs(args.out, exist_ok=True)
    plans = generate(args.functions, args.ops, args.seed)
    gpr, mem = [0] * 32, {}
    simulate(plans, 0, gpr, mem)
    expect = gpr[3]
    with open(os.path.join(args.out, "ppu_recomp.h"), "w") as stream:
        stream.write(HEADER)
        stream.write("\n".join(f"void {name(i)}(ppu_context *ctx);" for i in range(args.functions)) + "\n")
        stream.write(f"static inline uint64_t synth_lift_expect(void) {{ return {expect}ull; }}\n")
        stream.write("#define SYNTH_LIFT_DEPTH_LIMIT 3\n")
    per = -(-args.functions // args.chunks)
    for k in range(args.chunks):
        lines = ['#include "ppu_recomp.h"', ""]
        if k == 0:
            lines += ["uint8_t synth_mem[1 << 16];", ""]
        for i in range(k * per, min(args.functions, (k + 1) * per)):
            body, callee, tail = c_body(i, plans)
            lines.append(f"void {name(i)}(ppu_context *ctx) {{")
            lines += ["    " + b for b in body]
            if callee is not None:
                lines.append(f"    if (ctx->thread_id < SYNTH_LIFT_DEPTH_LIMIT) {{ ctx->thread_id++; {name(callee)}(ctx); ctx->thread_id--; }}")
            if tail is not None:
                lines.append(f"    if (ctx->thread_id < SYNTH_LIFT_DEPTH_LIMIT) {{ ctx->thread_id++; {name(tail)}(ctx); ctx->thread_id--; }}")
            lines += ["}", ""]
        with open(os.path.join(args.out, f"ppu_recomp_{k:03d}.cpp"), "w") as stream:
            stream.write("\n".join(lines))
    table = ['#include "ppu_recomp.h"', "", "const func_entry function_table[] = {"]
    table += [f'    {{ 0x{BASE + 4 * i * 16:08X}ULL, {name(i)}, "{name(i)}" }},' for i in range(args.functions)]
    table += ["    { 0, nullptr, nullptr }", "};", f"const uint64_t function_table_count = {args.functions};", ""]
    with open(os.path.join(args.out, "ppu_recomp_table.cpp"), "w") as stream:
        stream.write("\n".join(table))
    print(f"synth_lift: {args.functions} functions in {args.chunks} chunks, expect gpr[3] = {expect}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
