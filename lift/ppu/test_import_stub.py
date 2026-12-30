"""Import stubs lifted with --hle-stubs keep the caller's TOC (no game code or data).

The original stub stores r2 at r1 + 0x28 before it jumps, and the caller reloads r2 from there after the call. Here a
made-up program is lifted from an ELF, built with clang++ (or $CXX) and run: its import handler leaves another module's
TOC in r2, as a real import does, and each caller then loads a word through its own TOC. One program has two TOCs, so
the lifter keeps every reload as a stack read. The other has one TOC, where a reload through r1 becomes a constant but
one through r31 (a frame of variable size) still reads the stack.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import synth_elf  # noqa: E402
from synth_ppc import (BASE, BLR, CTR, LR, addi, addis, ld, lwz, mfspr, mtspr, or_, std, stdu)  # noqa: E402
from synth_ppc import Program  # noqa: E402

LIFTER = os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py")
CXX = os.environ.get("CXX") or shutil.which("clang++")
DATA = 0x20000
TOCS = {"a": DATA + 0x1000, "b": DATA + 0x1100}         # each TOC's first word is the caller's own value
VALUES = {"a": 0xA1A1A1A1, "b": 0xB2B2B2B2}
STACK, MEM = 0x38000, 0x40000
NID = 0x12345678
BCTR = 0x4E800420


def stub(p):  # the shape of a firmware import stub: r2 saved at r1 + 0x28, the import's entry and TOC from a table
    p.emit(addi(12, 0, 0), addis(12, 12, DATA >> 16), lwz(12, 0, 12), std(2, 0x28, 1), lwz(0, 0, 12), lwz(2, 4, 12),
           mtspr(CTR, 0), BCTR)


def caller(p):  # calls the import, reloads r2 through r1 and returns the first word of its own TOC
    p.emit(mfspr(0, LR), std(0, 16, 1), stdu(1, -0x80, 1))
    p.branch("stub", link=True)
    p.emit(ld(2, 0x28, 1), lwz(3, 0, 2), addi(1, 1, 0x80), ld(0, 16, 1), mtspr(LR, 0), BLR)


def caller_r31(p):  # the same, with the reload through r31, as in a function with a frame of variable size
    p.emit(mfspr(0, LR), std(0, 16, 1), std(31, -8, 1), stdu(1, -0x80, 1), or_(31, 1, 1))
    p.branch("stub", link=True)
    p.emit(ld(2, 0x28, 31), lwz(3, 0, 2), addi(1, 31, 0x80), ld(31, -8, 1), ld(0, 16, 1), mtspr(LR, 0), BLR)


HARNESS = r'''
#include "ppu_recomp.h"
#include <cstdio>
#include <cstring>
#undef vm_read32
#undef vm_read64
#undef vm_write32
#undef vm_write64
static uint8_t mem[%(mem)d];
static unsigned saved_ok, calls, bad_nid;
extern "C" {
uint8_t* vm_base = mem;
uint32_t vm_read32(uint64_t a) { uint32_t v; memcpy(&v, mem + (uint32_t)a, 4); return __builtin_bswap32(v); }
uint64_t vm_read64(uint64_t a) { uint64_t v; memcpy(&v, mem + (uint32_t)a, 8); return __builtin_bswap64(v); }
void vm_write32(uint64_t a, uint32_t v) { v = __builtin_bswap32(v); memcpy(mem + (uint32_t)a, &v, 4); }
void vm_write64(uint64_t a, uint64_t v) { v = __builtin_bswap64(v); memcpy(mem + (uint32_t)a, &v, 8); }
void ps3_hle_call(unsigned int nid, ppu_context* ctx) {
    calls++;
    bad_nid += nid != %(nid)#xu;
    saved_ok += vm_read64(ctx->gpr[1] + 0x28) == ctx->gpr[2];
    ctx->gpr[2] = %(other)#x;   // the import's own module has another TOC
    ctx->gpr[3] = 0;
}
void ps3_indirect_call(ppu_context*) { printf("indirect call\n"); }
PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*);
}
const unsigned char* g_spu_coh_bits = nullptr;
int ppu_cost_on = 0;
unsigned long long ppu_acc_slow_ld, ppu_acc_slow_st, ppu_acc_coh_st;
int vm_inline_ok = 0, vm_inline_st_ok = 0;
uint32_t ppu_vm_size = sizeof mem, ppu_hle_inject_base = 0, g_barrier_sync_watch = 0, g_null_sweep_hi = 0;
unsigned char g_ppu_vm_page[65536];
static void run(void (*f)(ppu_context*), const char* name, uint32_t toc) {
    memset(mem, 0, sizeof mem);
    vm_write32(%(toc_a)#x, %(val_a)#xu);
    vm_write32(%(toc_b)#x, %(val_b)#xu);
    ppu_context c;
    memset(&c, 0, sizeof c);
    c.gpr[1] = %(stack)#x;
    c.gpr[2] = toc;
    calls = saved_ok = bad_nid = 0;
    f(&c);
    printf("%%s value=%%08X calls=%%u saved=%%u bad_nid=%%u\n", name, (unsigned)c.gpr[3], calls, saved_ok, bad_nid);
}
int main() {
%(calls)s
    return 0;
}
'''


def build(folder, callers, lifter=LIFTER):
    """callers: [(name, body, TOC name)]. Lifts, builds and runs the program; returns the lift's text and the run's
    output by caller."""
    p = Program()
    p.function("stub", stub)
    for name, body, _ in callers:
        p.function(name, body)
    text, funcs = p.assemble()
    data = bytearray(0x2000)
    entries = {f["name"]: int(f["start"], 16) for f in funcs}
    rows = [(entries[name], TOCS[toc]) for name, _, toc in callers]
    # The entry descriptor, then enough of each caller's to make its TOC a candidate, as in a real descriptor table.
    for i, row in enumerate(rows[:1] + [r for r in rows for _ in range(80)]):
        struct.pack_into(">II", data, 0x100 + 8 * i, *row)
    elf = os.path.join(folder, "t.elf")
    synth_elf.make_elf(elf, [(BASE, text, synth_elf.PF_R | synth_elf.PF_X),
                             (DATA, bytes(data), synth_elf.PF_R | synth_elf.PF_W)])
    with open(elf, "r+b") as f:
        f.seek(24)
        f.write(struct.pack(">Q", DATA + 0x100))
    with open(os.path.join(folder, "f.json"), "w") as f:
        json.dump(funcs, f)
    with open(os.path.join(folder, "imports.json"), "w") as f:
        json.dump([{"library": "lib", "nid": hex(NID), "stub": hex(entries["stub"])}], f)
    out = os.path.join(folder, "lift")
    r = subprocess.run([sys.executable, "-I", "-B", lifter, elf, "-o", out, "--jobs", "1", "--functions",
                        os.path.join(folder, "f.json"), "--code-end", hex(BASE + len(text)), "--hle-stubs",
                        os.path.join(folder, "imports.json")], capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise AssertionError(r.stdout + r.stderr)
    with open(os.path.join(out, "ppu_recomp_000.cpp"), encoding="utf-8") as f:
        lifted = f.read()
    calls = "\n".join(f'    run(func_{entries[name]:08X}, "{name}", {TOCS[toc]:#x});' for name, _, toc in callers)
    with open(os.path.join(folder, "harness.cpp"), "w") as f:
        f.write(HARNESS % {"mem": MEM, "nid": NID, "other": 0x3000, "toc_a": TOCS["a"], "toc_b": TOCS["b"],
                           "val_a": VALUES["a"], "val_b": VALUES["b"], "stack": STACK, "calls": calls})
    exe = os.path.join(folder, "run")
    r = subprocess.run([CXX, "-std=gnu++17", "-O1", "-Wno-macro-redefined", "-I", out, "-I",
                        os.path.join(HERE, "ps3recomp", "runtime", "ppu"), os.path.join(folder, "harness.cpp"),
                        os.path.join(out, "ppu_recomp_000.cpp"), "-o", exe], capture_output=True, text=True)
    if r.returncode:
        raise AssertionError("build: " + r.stdout + r.stderr)
    ran = subprocess.run([exe], capture_output=True, text=True, timeout=60)
    return lifted, dict(line.split(" ", 1) for line in ran.stdout.splitlines())


@unittest.skipUnless(CXX, "no C++ compiler (set CXX or put clang++ on PATH)")
class ImportStub(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="import-stub-test-")
        self.addCleanup(shutil.rmtree, self.tmp)

    def check(self, callers, ran):
        for name, _, toc in callers:
            with self.subTest(caller=name):
                self.assertEqual(ran.get(name), f"value={VALUES[toc]:08X} calls=1 saved=1 bad_nid=0")

    def test_two_tocs(self):
        callers = [("caller_a", caller, "a"), ("caller_b", caller, "b"), ("caller_b_r31", caller_r31, "b")]
        lifted, ran = build(self.tmp, callers)
        self.assertNotIn("TOCFIX", lifted)  # the premise: with two TOCs every reload is a stack read
        self.check(callers, ran)

    def test_one_toc(self):
        callers = [("caller_a", caller, "a"), ("caller_a_r31", caller_r31, "a")]
        lifted, ran = build(self.tmp, callers)
        self.assertEqual(lifted.count("TOCFIX"), 1)  # the premise: only the reload through r1 is a constant
        self.check(callers, ran)

    def test_a_missing_or_misplaced_save_is_caught(self):
        callers = [("caller_a", caller, "a"), ("caller_b", caller, "b")]
        with open(LIFTER, encoding="utf-8") as f:
            text = f.read()
        save = ('            func.body_lines.append(\n'
                '                "    vm_write64(ctx->gpr[1] + 0x28, ctx->gpr[2]);  /* std r2,0x28(r1) */")\n')
        self.assertEqual(text.count(save), 1)
        plants = {"missing": text.replace(save, ""), "misplaced": text.replace(save, save.replace("0x28, ", "0x20, "))}
        for name, planted in plants.items():
            with self.subTest(plant=name):
                folder = os.path.join(self.tmp, name)
                shutil.copytree(os.path.dirname(LIFTER), os.path.join(folder, "tools"))
                lifter = os.path.join(folder, "tools", "ppu_lifter.py")
                with open(lifter, "w", encoding="utf-8") as f:
                    f.write(planted)
                _, ran = build(folder, callers, lifter)
                for caller_name, _, _ in callers:
                    self.assertEqual(ran[caller_name], "value=00000000 calls=1 saved=0 bad_nid=0")

    def test_the_save_comes_before_the_call_and_only_in_the_stub(self):
        lifted, _ = build(self.tmp, [("caller_a", caller, "a")])
        stub_body = re.search(r"\nvoid func_%08X\(ppu_context\* ctx\) \{(.*?)\n\}" % BASE, lifted, re.S).group(1)
        save = "vm_write64(ctx->gpr[1] + 0x28, ctx->gpr[2]);"
        self.assertEqual(lifted.count(save), 1)
        self.assertIn(save, stub_body)
        self.assertLess(stub_body.index(save), stub_body.index("ps3_hle_call("))


if __name__ == "__main__":
    unittest.main()
