#!/usr/bin/env python3
"""Run lifted single-precision loads and stores and check them against the PowerPC architecture: a word that goes through
a floating-point register with no arithmetic on it comes out with every bit it had. Titles copy words that are not
floats this way (colours, packed values), and some of those are the pattern of a signaling NaN, which a C float to
double conversion changes. No game code or data.

    python3 lift/ppu/exec_single_moves.py

This is the lifter's option --keep-nan-bits: on for all functions, for the functions of a file, and off, where the text
is that of a lifter without the option.

The rule is from IBM's PowerPC User Instruction Set Architecture, Book I, version 2.01: section 4.6.2 (single to double
on a load: zero, infinity and NaN are copied bit by bit), 4.6.3 (double to single on a store, the same) and 4.6.4 (fmr,
fneg and fabs treat a NaN like any other value and change at most its sign bit). Arithmetic makes a signaling NaN quiet
(4.3.2). The model below is written from those sections with integers only.

Every load and store form (D, indexed, both with update) runs on normal numbers, denormals, zeros, infinities and both
kinds of NaN, straight, through the moves, and into arithmetic. Compiled with -O0 and with -O2, because a compiler may or
may not fold a conversion pair away. Two planted faults, the C conversions in the load and in the store, must be found.
Prints "SINGLES PASS checks=N" or "SINGLES FAIL ..."; exit 0 only on PASS.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from synth_ppc import BASE, BLR, d_form, x_form  # noqa: E402

SRC, DST, ONE, MEM = 0x100, 0x200, 0x80, 0x400
QUIET = 1 << 51
WORDS = [0x00000000, 0x80000000, 0x3F800000, 0xC2F6E979, 0x7F7FFFFF, 0x00800000,      # numbers
         0x00000001, 0x007FFFFF, 0x80012345,                                          # denormals
         0x7F800000, 0xFF800000,                                                      # infinities
         0x7FC00000, 0xFFC00001, 0x7FFFFFFF, 0xFFFFFFFF,                              # quiet NaNs
         0x7F800001, 0xFF800001, 0x7FA01234, 0xFFA0C8BF, 0x7FBFFFFF, 0xFFBFFFFF]      # signaling NaNs
# doubles whose store is a copy of bits: NaNs, also one whose upper fraction is zero (its single is an infinity)
DOUBLES = [0x7FF4000000000000, 0xFFF4123460000000, 0x7FF8000000000000, 0xFFFFFFFFFFFFFFFF, 0x7FF0000020000001,
           0x7FF0000000000001, 0x3FF0000000000000, 0xC05EDD2F20000000]


def a_form(op, frt, fra, frb, frc, xo):
    return op << 26 | frt << 21 | fra << 16 | frb << 11 | frc << 6 | xo << 1


def double_of(w):
    """DOUBLE(WORD), section 4.6.2"""
    sign, exp, frac = w >> 31, w >> 23 & 0xFF, w & 0x7FFFFF
    if 0 < exp < 255:
        return sign << 63 | exp + 896 << 52 | frac << 29
    if exp == 0 and frac:
        e = -126
        while not frac >> 23:
            frac, e = frac << 1, e - 1
        return sign << 63 | e + 1023 << 52 | (frac & 0x7FFFFF) << 29
    return (w >> 30) << 62 | (w >> 30 & 1) * (7 << 59) | (w & 0x3FFFFFFF) << 29


def single_of(d):
    """SINGLE(FRS), section 4.6.3; None where the book leaves it undefined"""
    exp = d >> 52 & 0x7FF
    if exp > 896 or not d & ~(1 << 63):
        return (d >> 62) << 30 | d >> 29 & 0x3FFFFFFF
    if 874 <= exp:
        return (d >> 63) << 31 | (1 << 23 | d >> 29 & 0x7FFFFF) >> 897 - exp
    return None


def is_nan(d):
    return d & ~(1 << 63) > 0x7FF << 52


def as_float(d):
    return struct.unpack(">d", struct.pack(">Q", d))[0]


def rounded(x):
    """a number of single arithmetic, as a double"""
    try:
        return struct.unpack(">Q", struct.pack(">d", struct.unpack(">f", struct.pack(">f", x))[0]))[0]
    except OverflowError:
        return (0xFFF if x < 0 else 0x7FF) << 52


def arithmetic(op):
    """op on f1 and 1.0: a NaN comes out quiet with its sign and the fraction a single can hold"""
    return lambda d: (d | QUIET) >> 29 << 29 if is_nan(d) else rounded(op(as_float(d)))


SIGN = 1 << 63
LOADS = {"lfs": (d_form(48, 1, 3, 0), 0), "lfsu": (d_form(49, 1, 3, 4), 4), "lfsx": (x_form(31, 1, 3, 5, 535), 8),
         "lfsux": (x_form(31, 1, 3, 5, 567), 8)}
STORES = {"stfs": (d_form(52, 1, 4, 0), 0), "stfsu": (d_form(53, 1, 4, 4), 4), "stfsx": (x_form(31, 1, 4, 5, 663), 8),
          "stfsux": (x_form(31, 1, 4, 5, 695), 8)}
BETWEEN = {"fmr": (x_form(63, 1, 0, 1, 72), lambda d: d), "fneg": (x_form(63, 1, 0, 1, 40), lambda d: d ^ SIGN),
           "fabs": (x_form(63, 1, 0, 1, 264), lambda d: d & ~SIGN), "fnabs": (x_form(63, 1, 0, 1, 136), lambda d: d | SIGN),
           "fadds": (a_form(59, 1, 1, 2, 0, 21), arithmetic(lambda x: x + 1.0)),
           "fmuls": (a_form(59, 1, 1, 0, 2, 25), arithmetic(lambda x: x * 1.0)),
           "fmadds": (a_form(59, 1, 1, 2, 2, 29), arithmetic(lambda x: x + 1.0)),
           "frsp": (x_form(63, 1, 0, 1, 12), arithmetic(lambda x: x))}


def cases():
    """(name, instruction words, loaded as double?, load offset, store offset, stored as double?, change)"""
    out = []
    for load, (lw, lo) in LOADS.items():
        for store, (sw, so) in STORES.items():
            out.append((f"{load}_{store}", [lw, sw], False, lo, so, False, lambda d: d))
        out.append((f"{load}_stfd", [lw, d_form(54, 1, 4, 0)], False, lo, 0, True, lambda d: d))
    for store, (sw, so) in STORES.items():
        out.append((f"lfd_{store}", [d_form(50, 1, 3, 0), sw], True, 0, so, False, lambda d: d))
    for name, (w, change) in BETWEEN.items():
        out.append((f"lfs_{name}_stfs", [LOADS["lfs"][0], w, STORES["stfs"][0]], False, 0, 0, False, change))
        out.append((f"lfs_{name}_stfd", [LOADS["lfs"][0], w, d_form(54, 1, 4, 0)], False, 0, 0, True, change))
    return out


def expected(case):
    """one line for each input: the eight bytes at the store's address, and r3 and r4 after it"""
    name, _, wide_in, lo, so, wide_out, change = case
    out = []
    for w in DOUBLES if wide_in else WORDS:
        d = change(w if wide_in else double_of(w))
        stored = f"{d:016X}" if wide_out else f"{single_of(d):08X}EEEEEEEE"
        r3 = SRC + (lo if name.startswith(("lfsu_", "lfsux_")) else 0)
        r4 = DST + (so if name.endswith(("_stfsu", "_stfsux")) else 0)
        out.append(f"{name} {w:X} {stored} {r3:X} {r4:X}")
    return out


HARNESS = r'''
#include "ppu_recomp.h"
#include <cstdio>
#include <cstring>
#undef vm_read32
#undef vm_read64
#undef vm_write32
#undef vm_write64
static uint8_t mem[%(mem)d];
extern "C" {
uint8_t* vm_base = mem;
uint32_t vm_read32(uint64_t a) { uint32_t v; memcpy(&v, mem + a %% sizeof mem, 4); return __builtin_bswap32(v); }
uint64_t vm_read64(uint64_t a) { uint64_t v; memcpy(&v, mem + a %% sizeof mem, 8); return __builtin_bswap64(v); }
void vm_write32(uint64_t a, uint32_t v) { v = __builtin_bswap32(v); memcpy(mem + a %% sizeof mem, &v, 4); }
void vm_write64(uint64_t a, uint64_t v) { v = __builtin_bswap64(v); memcpy(mem + a %% sizeof mem, &v, 8); }
}
const unsigned char* g_spu_coh_bits = nullptr;
int ppu_cost_on = 0;
unsigned long long ppu_acc_slow_ld, ppu_acc_slow_st, ppu_acc_coh_st;
int vm_inline_ok = 0, vm_inline_st_ok = 0;
uint32_t ppu_vm_size = sizeof mem, ppu_hle_inject_base = 0, g_barrier_sync_watch = 0, g_null_sweep_hi = 0;
unsigned char g_ppu_vm_page[65536];
static const uint32_t words[] = {%(words)s};
static const uint64_t doubles[] = {%(doubles)s};
static void one(void (*f)(ppu_context*), const char* name, bool wide, unsigned long long w, int lo, int so) {
    memset(mem, 0xEE, sizeof mem);
    vm_write64(%(one)d, 0x3FF0000000000000ull);
    if (wide) vm_write64(%(src)d + lo, w); else vm_write32(%(src)d + lo, (uint32_t)w);
    ppu_context c;
    memset(&c, 0, sizeof c);
    c.gpr[3] = %(src)d; c.gpr[4] = %(dst)d; c.gpr[5] = 8;
    c.fpr[2] = 1.0;
    f(&c);
    printf("%%s %%llX %%016llX %%llX %%llX\n", name, w, (unsigned long long)vm_read64(%(dst)d + so), (unsigned long long)c.gpr[3], (unsigned long long)c.gpr[4]);
}
static void run(void (*f)(ppu_context*), const char* name, bool wide, int lo, int so) {
    if (wide) for (uint64_t d : doubles) one(f, name, true, d, lo, so);
    else for (uint32_t w : words) one(f, name, false, w, lo, so);
}
int main() {
%(calls)s
    return 0;
}
'''
# the C conversions, as planted faults: (name, the helper, what its body becomes, the inputs that must show it)
PLANTS = [("load", r"static inline double ppu_lfs\(uint32_t w\)\n\{", "\n    float p; memcpy(&p, &w, 4); return p;", "lfs_stfd FFA0C8BF"),
          ("store", r"static inline uint32_t ppu_stfs\(double d\)\n\{", "\n    float p = (float)d; uint32_t q; memcpy(&q, &p, 4); return q;",
           "lfd_stfs 7FF4000000000000")]


def the_option(tmp, all_on, lift, starts):
    """what is wrong with --keep-nan-bits off, for a file of functions and for a wrong address; "" if nothing"""
    def bodies(folder):
        with open(os.path.join(folder, "ppu_recomp_000.cpp"), encoding="utf-8") as f:
            return {int(m[1], 16): m[0] for m in re.finditer(r"^void func_([0-9A-F]{8})\(.*?^}$", f.read(), re.M | re.S)}

    def header(folder):
        with open(os.path.join(folder, "ppu_recomp.h"), encoding="utf-8") as f:
            return f.read()

    off, some, names = (os.path.join(tmp, n) for n in ("off", "some", "names.txt"))
    chosen = starts[1::3]
    with open(names, "w") as f:
        f.write("# made-up names\n\n" + "".join(f"{a:08X}  # one\n" for a in chosen))
    for folder, option in ((off, ()), (some, ("--keep-nan-bits", names))):
        if lift(folder, *option).returncode != 0:
            return f"no lift with {option}"
    a, b, c = bodies(all_on), bodies(off), bodies(some)
    if not set(starts) == set(a) == set(b) == set(c):
        return "the lifts do not hold the same functions"
    if "ppu_lfs" in header(off) or "ppu_lfs" not in header(some) or any("ppu_lfs(" in t or "ppu_stfs(" in t for t in b.values()):
        return "the rule is written although the option is off, or not written with it"
    if any("ftmp" in t for t in a.values()) or any(a[x] == b[x] for x in starts):
        return "all: a function still has a C conversion"
    if any(c[x] != (a if x in chosen else b)[x] for x in starts):
        return "a file: other functions changed than those it names"
    with open(names, "a") as f:
        f.write(f"{starts[0] + 4:X}\n")
    r = lift(os.path.join(tmp, "none"), "--keep-nan-bits", names)
    return "" if r.returncode and f"0x{starts[0] + 4:08X}" in r.stderr else "an address that is no function is taken"


def main():
    cxx = os.environ.get("CXX") or shutil.which("clang++")
    if not cxx:
        print("SINGLES FAIL no C++ compiler (set CXX or put clang++ on PATH)")
        return 1
    tmp = tempfile.mkdtemp(prefix="singles.")
    try:
        todo, words, funcs, calls = cases(), [], [], []
        for name, code, wide, lo, so, _, _ in todo:
            start = BASE + 4 * len(words)
            words += code + [BLR]
            funcs.append({"name": name, "start": hex(start), "end": hex(BASE + 4 * len(words))})
            calls.append(f'    run(func_{start:08X}, "{name}", {str(wide).lower()}, {lo}, {so});')
        with open(os.path.join(tmp, "s.bin"), "wb") as f:
            f.write(b"".join(struct.pack(">I", w) for w in words))
        with open(os.path.join(tmp, "s.json"), "w") as f:
            json.dump(funcs, f)
        out = os.path.join(tmp, "lift")

        def lift(to, *option):
            return subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py"),
                                   os.path.join(tmp, "s.bin"), "--raw", "--base", hex(BASE), "--jobs", "1", "--functions",
                                   os.path.join(tmp, "s.json"), "-o", to, *option], capture_output=True, text=True, timeout=300)

        r = lift(out, "--keep-nan-bits", "all")
        if r.returncode != 0:
            print(r.stdout + r.stderr)
            print("SINGLES FAIL lift")
            return 1
        wrong = the_option(tmp, out, lift, [int(f["start"], 16) for f in funcs])
        if wrong:
            print(f"SINGLES FAIL the option: {wrong}")
            return 1
        with open(os.path.join(tmp, "harness.cpp"), "w") as f:
            f.write(HARNESS % {"mem": MEM, "src": SRC, "dst": DST, "one": ONE, "calls": "\n".join(calls),
                               "words": ", ".join(f"0x{w:X}u" for w in WORDS), "doubles": ", ".join(f"0x{d:X}ull" for d in DOUBLES)})

        def built(name, option):
            exe = os.path.join(tmp, name)
            r = subprocess.run([cxx, "-std=gnu++17", option, "-ffp-contract=off", "-w", "-I", out, "-I",
                                os.path.join(HERE, "ps3recomp", "runtime", "ppu"), os.path.join(tmp, "harness.cpp"),
                                os.path.join(out, "ppu_recomp_000.cpp"), "-o", exe], capture_output=True, text=True)
            if r.returncode != 0:
                print(r.stdout + r.stderr)
                return None
            return subprocess.run([exe], capture_output=True, text=True, timeout=60).stdout.splitlines()

        want = [line for case in todo for line in expected(case)]
        checks = fails = 0
        for option in ("-O0", "-O2"):
            got = built("singles" + option, option)
            if got is None:
                print("SINGLES FAIL build")
                return 1
            checks += len(want)
            wrong = [(w, g) for w, g in zip(want, got + [""] * len(want)) if w != g]
            fails += len(wrong) + abs(len(got) - len(want))
            for w, g in wrong[:12]:
                print(f"FAIL {option} want {w}\n         got  {g}")
        if fails:
            print(f"SINGLES FAIL {fails}/{checks}")
            return 1
        header = os.path.join(out, "ppu_recomp.h")
        source = os.path.join(out, "ppu_recomp_000.cpp")
        for name, find, body, shows in PLANTS:
            where = next((p for p in (header, source) if re.search(find, open(p, encoding="utf-8").read())), None)
            if where is None:
                print(f"SINGLES FAIL plant {name}: its place is gone")
                return 1
            with open(where, encoding="utf-8") as f:
                text = f.read()
            with open(where, "w", encoding="utf-8") as f:
                f.write(re.sub(find, lambda m: m[0] + body, text, count=1))
            for option in ("-O0", "-O2"):
                got = built("plant", option)
                checks += 1
                seen = [w for w, g in zip(want, got or []) if w != g]
                if not any(w.startswith(shows + " ") for w in seen):
                    print(f"SINGLES FAIL plant {name} {option} was not found")
                    return 1
            with open(where, "w", encoding="utf-8") as f:
                f.write(text)
        print(f"SINGLES PASS checks={checks} cases={len(todo)}")
        return 0
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    sys.exit(main())
