#!/usr/bin/env python3
"""Run code lifted by the carried SPU lifter and check its results: a synthetic SPU program (hand-encoded here, no
game code) is wrapped as an SPU ELF, lifted with --auto-functions, built with clang (or $CC) and a small harness, run,
and every checked register is compared with its expected value. No game code or data.

    python3 lift/spu/exec_spu_lift.py

The program covers a counted loop (brnz), a call (brsl) and return through a saved link register, word adds,
fa and fm, frsqest refined by fi (compared bit for bit with Loom's native pk_spu_frsqest / pk_spu_fi), a byte shuffle
(shufb), and the SPU's normalise idiom on zero (0 * fi(0, frsqest(0)) is 0 on the SPU, where host floats give NaN;
patch 1071). It runs twice, with direct hops and with every hop through the drain, and both runs must agree. A
planted wrong expectation and a planted helper fault (spu_a adding one, in a copy) must be detected. Prints
"SPULIFT PASS checks=N" or "SPULIFT FAIL ..."; exit 0 only on PASS.
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TOOLS = os.path.join(HERE, "ps3recomp", "tools")
SPU_RT = os.path.join(ROOT, "addons", "port_kit", "native", "spu_rt")
BASE = 0x4000
F1 = BASE + 9 * 4

# SPU instruction forms (SPU ISA v1.2): RR op11, RRR op4, RI10 op8, RI16 op9.
def rr(op, rt, ra=0, rb=0):
    return (op << 21) | (rb << 14) | (ra << 7) | rt


def rrr(op, rt, ra, rb, rc):
    return (op << 28) | (rt << 21) | (rb << 14) | (ra << 7) | rc


def ri10(op, rt, ra, imm):
    return (op << 24) | ((imm & 0x3FF) << 14) | (ra << 7) | rt


def ri16(op, rt, imm):
    return (op << 23) | ((imm & 0xFFFF) << 7) | rt


NOP = 0x40200000


def program():
    """f0 (BASE): r3 = 10 + 9 + ... + 1, then calls f1 and returns. f1 (F1): floats, estimates, shufb."""
    words = [
        ri10(0x04, 10, 0, 0),        # ori   r10, r0, 0      save the link
        ri16(0x081, 3, 0),           # il    r3, 0
        ri16(0x081, 4, 10),          # il    r4, 10
        rr(0x0C0, 3, 3, 4),          # a     r3, r3, r4      (loop)
        ri10(0x1C, 4, 4, -1),        # ai    r4, r4, -1
        ri16(0x042, 4, -2),          # brnz  r4, loop
        ri16(0x066, 0, 3),           # brsl  r0, f1
        ri10(0x04, 0, 10, 0),        # ori   r0, r10, 0
        rr(0x1A8, 0, 0),             # bi    r0              return
        ri16(0x082, 5, 0x4000),      # f1: ilhu r5, 0x4000   2.0f
        ri16(0x082, 6, 0x4040),      # ilhu  r6, 0x4040      3.0f
        rr(0x2C4, 7, 5, 6),          # fa    r7, r5, r6
        rr(0x2C6, 8, 5, 6),          # fm    r8, r5, r6
        rr(0x1B9, 9, 6),             # frsqest r9, r6
        rr(0x3D4, 9, 6, 9),          # fi    r9, r6, r9
        ri16(0x082, 12, 0x0302),     # ilhu  r12, 0x0302
        ri16(0x0C1, 12, 0x0100),     # iohl  r12, 0x0100     shufb control: bytes 3,2,1,0 of each word
        rrr(0xB, 11, 3, 3, 12),      # shufb r11, r3, r3, r12
        ri16(0x081, 13, 0),          # il    r13, 0
        rr(0x1B9, 14, 13),           # frsqest r14, r13      exponent 255
        rr(0x3D4, 14, 13, 14),       # fi    r14, r13, r14
        rr(0x2C6, 15, 13, 14),       # fm    r15, r13, r14   0 on the SPU
        rr(0x1A8, 0, 0),             # bi    r0
    ]
    words += [NOP] * (-len(words) % 4)
    return struct.pack(">%dI" % len(words), *words)


# register -> expected word (all four lanes), or "pk" for the native estimate model
EXPECT = {3: 55, 7: 0x40A00000, 8: 0x40C00000, 9: "pk", 11: 0x37000000, 15: 0}

HARNESS = r"""
/* The smallest runtime the lifted program needs: a function table, a drain for pending transfers, and the runtime's
 * gate variables at their defaults. The port's SPU runtime does this for real jobs (channels, DMA, images). */
#include "spu_recomp.h"
#include "pk_spu_float.h"
#include <stdio.h>
int g_kz3_spu_xr = 1;               /* exact exponent-255 lanes on (the runtime's default) */
int g_kz3_spu_xrq = 1;
int g_kz3_xr_stats = 0;
void kz3_spu_xr_note(int op, unsigned m, const uint32_t* a, const uint32_t* b, const uint32_t* c, const uint32_t* r,
                     void* ra) { (void)op; (void)m; (void)a; (void)b; (void)c; (void)r; (void)ra; }
void* volatile g_pm_flow_ctx = 0;
volatile unsigned g_spu_stack_reset_n = 0;
uint32_t g_spu_depth_max = 1024;
int g_spu_hop_on = 1;               /* direct hops (the default); argv[1] "0" sends every hop through the drain */
volatile int g_yz_lockstep_on = 0;
int g_spu_launch_diag = 0;
#define EXIT_PC 0x3FF00u
static struct { uint32_t addr; void (SPU_ABI *fn)(spu_context*); } s_fns[64];
static int s_nfns;
void spu_register_function(uint32_t addr, void (SPU_ABI *fn)(spu_context*)) {
    if (s_nfns < 64) { s_fns[s_nfns].addr = addr; s_fns[s_nfns].fn = fn; s_nfns++; }
}
SPU_ABI void spu_indirect_branch(spu_context* ctx) {
    for (int i = 0; i < s_nfns; i++)
        if (s_fns[i].addr == (ctx->pc & SPU_LS_MASK)) { s_fns[i].fn(ctx); return; }
    fprintf(stderr, "no lifted function at 0x%x\n", ctx->pc);
    abort();
}
static void drain(spu_context* ctx, uint32_t stop_pc) {
    for (long n = 0; ctx->tramp_fn; n++) {
        void (SPU_ABI *fn)(spu_context*) = ctx->tramp_fn;
        if (fn == spu_indirect_branch && (ctx->pc & SPU_LS_MASK) == stop_pc) { ctx->tramp_fn = 0; break; }
        if (n > 1000000) { fprintf(stderr, "drain did not end\n"); abort(); }
        ctx->tramp_fn = 0;
        fn(ctx);
    }
}
void spu_drain_call_full(spu_context* ctx, uint32_t return_pc) {
    drain(ctx, return_pc & SPU_LS_MASK);
    ctx->drain_ret_pc = 0;
}
static spu_context c;
int main(int argc, char** argv) {
    g_spu_hop_on = !(argc > 1 && argv[1][0] == '0');
    spu_recomp_register();
    memset(&c, 0, sizeof c);
    c.gpr[0]._u32[0] = EXIT_PC;
    spu_func_@BASE@(&c);
    drain(&c, EXIT_PC);
    if ((c.pc & SPU_LS_MASK) != EXIT_PC) { fprintf(stderr, "ended at 0x%x, not the exit\n", c.pc); return 3; }
    const uint32_t pk = pk_spu_fi(0x40400000u, pk_spu_frsqest(0x40400000u));
    for (int r = 0; r < 16; r++)
        printf("r%d %08x %08x %08x %08x\n", r, c.gpr[r]._u32[0], c.gpr[r]._u32[1], c.gpr[r]._u32[2], c.gpr[r]._u32[3]);
    printf("pk %08x\n", pk);
    return 0;
}
"""


def lift(out):
    """Wrap and lift program() into OUT (spu_recomp.c/.h); returns the lifter's output text."""
    os.makedirs(out, exist_ok=True)
    raw, elf = os.path.join(out, "synth.bin"), os.path.join(out, "synth.elf")
    with open(raw, "wb") as f:
        f.write(program())
    log = []
    for argv in ([os.path.join(TOOLS, "wrap_spu_elf.py"), raw, "-o", elf, "--base", hex(BASE)],
                 [os.path.join(TOOLS, "spu_lifter.py"), "--auto-functions", elf, elf, "-o", out]):
        p = subprocess.run([sys.executable, "-I", "-B"] + argv, capture_output=True, text=True)
        log.append(p.stdout + p.stderr)
        if p.returncode != 0:
            raise RuntimeError(f"{os.path.basename(argv[0])} failed ({p.returncode}): {p.stderr.strip()[-400:]}")
    return "".join(log)


# The planted helper fault: spu_a adds one more to every word.
SPU_A = ("static inline u128 spu_a(u128 a, u128 b)  { u128 r; "
         "for(int i=0;i<4;i++) r._u32[i]=a._u32[i]+b._u32[i]; return r; }")
SPU_A_BROKEN = SPU_A.replace("+b._u32[i];", "+b._u32[i]+1;")


def build_and_run(tmp, plant=False):
    # The lifted source includes ../../runtime/spu/*.h: lay it out two folders below a copy of the carried tree.
    tree = os.path.join(tmp, "tree")
    shutil.copytree(os.path.join(HERE, "ps3recomp", "runtime"), os.path.join(tree, "runtime"))
    shutil.copytree(os.path.join(HERE, "ps3recomp", "include"), os.path.join(tree, "include"))
    if plant:
        helpers = os.path.join(tree, "runtime", "spu", "spu_helpers.h")
        with open(helpers, encoding="utf-8") as f:
            text = f.read()
        if text.count(SPU_A) != 1:
            raise RuntimeError("the planted fault's spu_a line is not in spu_helpers.h once")
        with open(helpers, "w", encoding="utf-8") as f:
            f.write(text.replace(SPU_A, SPU_A_BROKEN))
    out = os.path.join(tree, "lift", "synth")
    lift(out)
    with open(os.path.join(out, "harness.c"), "w") as f:
        f.write(HARNESS.replace("@BASE@", f"{BASE:08X}"))
    exe = os.path.join(tmp, "spulift")
    cc = os.environ.get("CC") or "clang"
    cmd = [cc, "-std=gnu11", "-O2", "-msse4.1", "-I", out, "-I", SPU_RT, "-o", exe,
           os.path.join(out, "spu_recomp.c"), os.path.join(out, "harness.c"), "-lm"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"build failed: {p.stderr.strip()[-1200:]}")
    runs = []
    for hops in ("1", "0"):
        p = subprocess.run([exe, hops], capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            raise RuntimeError(f"run with hops {hops} failed ({p.returncode}): {p.stderr.strip()[-400:]}")
        regs = {}
        for line in p.stdout.splitlines():
            name, *vals = line.split()
            regs[name] = [int(v, 16) for v in vals]
        runs.append(regs)
    if runs[0] != runs[1]:
        raise RuntimeError("direct hops and hops through the drain gave different registers")
    return runs[0]


def compare(regs, expect):
    bad = []
    for r, want in expect.items():
        if want == "pk":
            want = regs["pk"][0]
        got = regs[f"r{r}"]
        if got != [want] * 4:
            bad.append(f"r{r} = {' '.join(f'{v:08x}' for v in got)}, expected {want:08x} in every word")
    return bad


def main():
    bad = []
    tmp = tempfile.mkdtemp(prefix="loom-spulift-")
    try:
        regs = build_and_run(os.path.join(tmp, "real"))
        broken = build_and_run(os.path.join(tmp, "plant"), plant=True)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        print(f"SPULIFT FAIL {e}")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    bad = compare(regs, EXPECT)
    planted = dict(EXPECT)
    planted[3] = 54
    if not compare(regs, planted):
        bad.append("the planted wrong expectation (r3 = 54) was not detected")
    if not any(b.startswith("r3 ") for b in compare(broken, EXPECT)):
        bad.append("the planted helper fault (spu_a adds one) was not detected")
    for b in bad:
        print(f"SPULIFT FAIL {b}")
    if bad:
        return 1
    print(f"SPULIFT PASS checks={len(EXPECT) * 4 + 2}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
