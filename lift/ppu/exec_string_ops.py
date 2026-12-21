#!/usr/bin/env python3
"""Run lifted string ops (lswi/stswi) and check them against PowerISA: the carried lifter lifts a synthetic program,
clang++ (or $CXX) builds it with a small harness over a byte array, and every register and stored byte is compared
with an independent model here. No game code or data.

    python3 lift/ppu/exec_string_ops.py

The cases cover NB 0 (32 bytes), a partial last register (zero-padded), registers wrapping from r31 to r0, rA = 0
(EA 0) and rA among the target registers (an invalid form whose EA must still be read first). A planted wrong
expectation must be detected. Prints "STRINGOPS PASS checks=N" or "STRINGOPS FAIL ..."; exit 0 only on PASS.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from synth_ppc import BASE, BLR, x_form  # noqa: E402

# (rt, ra, nb): lswi rt,ra,nb then stswi rt,r4,nb then blr
CASES = [(5, 3, 7), (6, 3, 4), (28, 3, 0), (31, 3, 9), (10, 0, 5), (2, 3, 8)]
SRC, DST = 0x100, 0x200
MEM = 0x400


def lswi(rt, ra, nb):
    return x_form(31, rt, ra, nb, 597)


def stswi(rs, ra, nb):
    return x_form(31, rs, ra, nb, 725)


def initial_memory():
    mem = bytearray(MEM)
    for i in range(0x40):
        mem[i] = 0x10 + i
        mem[SRC + i] = 0xA0 + i
    return mem


def initial_regs():
    regs = [0xFFFFFFFFFFFFFFFF] * 32
    regs[3], regs[4] = SRC, DST
    return regs


def model(rt, ra, nb):
    """PowerISA Book I, Load/Store String Word Immediate, 64-bit: bytes into the low word of each register in turn,
    big-endian, the high word and the unused low bytes zero, wrapping r31 -> r0; EA = (rA|0), read before any
    register is written."""
    mem, regs = initial_memory(), initial_regs()
    n = nb or 32
    ea = 0 if ra == 0 else regs[ra]
    loaded = list(mem[ea:ea + n])
    for k in range(0, n, 4):
        r = (rt + k // 4) % 32
        chunk = loaded[k:k + 4] + [0] * (4 - len(loaded[k:k + 4]))
        regs[r] = int.from_bytes(bytes(chunk), "big")
    ea = regs[4]
    for k in range(n):
        r = (rt + k // 4) % 32
        mem[ea + k] = (regs[r] >> (24 - 8 * (k % 4))) & 0xFF
    return mem, regs


HARNESS = r'''
#include "ppu_recomp.h"
#include <cstdio>
#include <cstring>
#undef vm_read8
#undef vm_write8
static uint8_t mem[%(mem)d];
extern "C" {
uint8_t* vm_base = mem;
uint8_t vm_read8(uint64_t a) { return mem[(uint32_t)a %% sizeof mem]; }
void vm_write8(uint64_t a, uint8_t v) { mem[(uint32_t)a %% sizeof mem] = v; }
}
const unsigned char* g_spu_coh_bits = nullptr;
int ppu_cost_on = 0;
unsigned long long ppu_acc_slow_ld, ppu_acc_slow_st, ppu_acc_coh_st;
int vm_inline_ok = 0, vm_inline_st_ok = 0;
uint32_t ppu_vm_size = sizeof mem, ppu_hle_inject_base = 0, g_barrier_sync_watch = 0, g_null_sweep_hi = 0;
unsigned char g_ppu_vm_page[65536];
static void run(void (*f)(ppu_context*), const char* name) {
    memset(mem, 0, sizeof mem);
    for (int i = 0; i < 0x40; i++) { mem[i] = (uint8_t)(0x10 + i); mem[%(src)d + i] = (uint8_t)(0xA0 + i); }
    ppu_context c;
    memset(&c, 0, sizeof c);
    for (int r = 0; r < 32; r++) c.gpr[r] = 0xFFFFFFFFFFFFFFFFull;
    c.gpr[3] = %(src)d; c.gpr[4] = %(dst)d;
    f(&c);
    printf("%%s mem", name);
    for (int i = 0; i < 0x40; i++) printf(" %%02X", mem[%(dst)d + i]);
    printf("\n%%s regs", name);
    for (int r = 0; r < 32; r++) printf(" %%016llX", (unsigned long long)c.gpr[r]);
    printf("\n");
}
int main() {
%(calls)s
    return 0;
}
'''


def expected_lines(cases):
    out = []
    for i, (rt, ra, nb) in enumerate(cases):
        mem, regs = model(rt, ra, nb)
        out.append(f"case{i} mem " + " ".join(f"{b:02X}" for b in mem[DST:DST + 0x40]))
        out.append(f"case{i} regs " + " ".join(f"{r:016X}" for r in regs))
    return out


def main():
    cxx = os.environ.get("CXX") or shutil.which("clang++")
    if not cxx:
        print("STRINGOPS FAIL no C++ compiler (set CXX or put clang++ on PATH)")
        return 1
    tmp = tempfile.mkdtemp(prefix="stringops.")
    try:
        words, funcs = [], []
        for i, (rt, ra, nb) in enumerate(CASES):
            start = BASE + 4 * len(words)
            words += [lswi(rt, ra, nb), stswi(rt, 4, nb), BLR]
            funcs.append({"name": f"case{i}", "start": hex(start), "end": hex(BASE + 4 * len(words))})
        with open(os.path.join(tmp, "s.bin"), "wb") as f:
            f.write(b"".join(struct.pack(">I", w) for w in words))
        with open(os.path.join(tmp, "s.json"), "w") as f:
            json.dump(funcs, f)
        out = os.path.join(tmp, "lift")
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py"),
                            os.path.join(tmp, "s.bin"), "--raw", "--base", hex(BASE), "--jobs", "1", "--functions",
                            os.path.join(tmp, "s.json"), "-o", out], capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("STRINGOPS FAIL lift")
            return 1
        calls = "\n".join(f'    run(func_{int(fn["start"], 16):08X}, "{fn["name"]}");' for fn in funcs)
        with open(os.path.join(tmp, "harness.cpp"), "w") as f:
            f.write(HARNESS % {"mem": MEM, "src": SRC, "dst": DST, "calls": calls})
        exe = os.path.join(tmp, "stringops")
        r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-Wno-macro-redefined", "-I", out, "-I",
                            os.path.join(HERE, "ps3recomp", "runtime", "ppu"), os.path.join(tmp, "harness.cpp"),
                            os.path.join(out, "ppu_recomp_000.cpp"), "-o", exe], capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("STRINGOPS FAIL build")
            return 1
        got = subprocess.run([exe], capture_output=True, text=True, timeout=60).stdout.splitlines()
        checks = fails = 0
        for want_line, got_line in zip(expected_lines(CASES), got + [""] * 2 * len(CASES)):
            checks += 1
            if want_line != got_line:
                fails += 1
                print(f"FAIL want {want_line}\n     got  {got_line}")
        # A planted wrong expectation (one byte more) must not match what ran.
        checks += 1
        if expected_lines([(5, 3, 8)]) == got[:2]:
            fails += 1
            print("FAIL planted wrong expectation not detected")
        if fails:
            print(f"STRINGOPS FAIL {fails}/{checks}")
            return 1
        print(f"STRINGOPS PASS checks={checks} cases={len(CASES)}")
        return 0
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    sys.exit(main())
