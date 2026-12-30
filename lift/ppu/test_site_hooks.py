"""--site-hooks: a native function called at a guest address inside a lifted function (no game code or data).

A port replaces whole functions with --overrides, but some large functions write a few words inline, in the middle
of their code. --site-hooks FILE lists sites: {addr, handler, mode, code, ppu_pin}; mode "before" calls
`void handler(ppu_context*)` before the instruction at addr and goes on, mode "instead" (with "end") calls it in place
of the straight-line range [addr, end) and goes on at end. `code` pins the input's bytes there (SHA-256) and `ppu_pin`
the lifter (pinned.py --print-pin).

Here made-up programs are lifted from ELFs, built with clang++ (or $CXX) and run with the handlers as test doubles:
both modes, values computed in registers, memory written by the handler and read by the lifted code, a site that is
a loop's branch target, CR, CTR, LR and XER set by a handler and read after it, a site in two bodies (a function and
a tail entry into it). Each refusal is checked with its message: a branch target inside a range, a branch, call,
return, system call or trap in it, a range past the end of the body, a body that begins inside a range, an entry
placed in no body, a wrong pin (bytes or lifter), overlapping or malformed entries. With --jobs 2 the lift is the
same as with one. The planted faults are in PLANTS and each must be caught by the test named there.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lift_coverage  # noqa: E402
import pinned  # noqa: E402
import synth_elf  # noqa: E402
from synth_ppc import (BASE, BCTR, BLR, CTR, LR, NOP, SC, add, addi, addis, cmpwi, crxor, ld, lwz, mfspr,  # noqa: E402
                       mtspr, std, stdu, stw, Program)

sys.path.insert(0, os.path.join(HERE, "..", "diff"))
import lift_diff  # noqa: E402

LIFTER = os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py")
PINNED = os.path.join(HERE, "PINNED.txt")
PIN = pinned.lifter_pin(PINNED)
CXX = os.environ.get("CXX") or shutil.which("clang++")
XER = 1
FCMPU_CR0_F1_F2 = (63 << 26) | (1 << 16) | (2 << 11)
MEM_ADDR = 0x30000


# ---------------------------------------------------------------- programs

def build_main():
    """One program, one function per case; returns (text, funcs, labels)."""
    p = Program()

    def f_before(p):        # r3 = 1; [site] r3 += 10; r3 += 1
        p.emit(addi(3, 0, 1))
        p.label("before.site")
        p.emit(addi(3, 3, 10), addi(3, 3, 1), BLR)

    def f_instead(p):       # a word of computed data stored through r4, then the pointer is bumped
        p.emit(addis(4, 0, 3), addi(5, 0, 0x1234))
        p.label("instead.site")
        p.emit(stw(5, 0, 4), addi(4, 4, 4), addi(6, 0, 9))     # stw r5,0(r4); r4 += 4; r6 = 9
        p.label("instead.end")
        p.emit(lwz(3, -4, 4), BLR)

    def f_loop(p):          # the site is the loop's branch target
        p.emit(addi(5, 0, 4), addi(3, 0, 0))
        p.label("loop.top")
        p.label("loop.site")
        p.emit(add(3, 3, 5), addi(5, 5, -1), cmpwi(0, 5, 0))
        p.bc(4, 2, "loop.top")                               # bne
        p.emit(BLR)

    def f_cr(p):            # a float compare, a forward branch over one instruction, the site after its target
        p.emit(FCMPU_CR0_F1_F2)          # the lifter fuses a float compare with a branch on its unordered bit
        p.bc(12, 3, "cr.skip")                               # bso: branch if unordered (the fused shape)
        p.emit(addi(7, 0, 5))
        p.label("cr.skip")
        p.label("cr.site")
        p.emit(addi(8, 0, 1), BLR)

    def f_regs(p):
        p.label("regs.site")
        p.emit(addi(10, 0, 0), mfspr(3, CTR), mfspr(4, LR), mfspr(11, XER), BLR)

    def f_multi(p):         # a tail entry (from f_jump) starts at multi.mid, so multi.site is in two bodies
        p.emit(addi(3, 0, 1))
        p.label("multi.mid")
        p.emit(addi(3, 3, 2))
        p.label("multi.site")
        p.emit(addi(3, 3, 4), BLR)

    def f_jump(p):
        p.emit(addi(3, 0, 100))
        p.branch("multi.mid")

    for name, body in (("f_before", f_before), ("f_instead", f_instead), ("f_loop", f_loop), ("f_cr", f_cr),
                       ("f_regs", f_regs), ("f_multi", f_multi), ("f_jump", f_jump)):
        p.function(name, body)
    text, funcs = p.assemble()
    return text, funcs, dict(p.labels)


MAIN_HOOKS = [("before", "before.site", None, "h_before"), ("instead", "instead.site", "instead.end", "h_instead"),
              ("before", "loop.site", None, "h_loop"), ("before", "cr.site", None, "h_cr"),
              ("before", "regs.site", None, "h_regs"), ("before", "multi.site", None, "h_multi")]

HANDLERS = r'''
void h_before(ppu_context* c) { c->gpr[4] = c->gpr[3] + 100; c->gpr[3] *= 2; }
void h_instead(ppu_context* c) { vm_write32(c->gpr[4], 0xC0000000u | (uint32_t)c->gpr[5]); c->gpr[4] += 4; c->gpr[6] = 77; }
void h_loop(ppu_context* c) { c->gpr[9] += 1; c->gpr[3] += 100; }
void h_cr(ppu_context* c) { c->gpr[9] = (c->cr >> 28) & 0xF; }
void h_regs(ppu_context* c) { c->ctr = 0x55; c->lr = 0x66; c->xer = 0x20000000; }
void h_multi(ppu_context* c) { c->gpr[3] += 1000; }
'''

HARNESS = r'''
#include "ppu_recomp.h"
#include <cstdio>
#include <cstring>
#undef vm_read32
#undef vm_write32
#undef vm_read64
#undef vm_write64
static uint8_t mem[0x50000];
extern "C" {
uint8_t* vm_base = mem;
uint64_t vm_read64(uint64_t a) { uint64_t v; memcpy(&v, mem + a %% sizeof mem, 8); return __builtin_bswap64(v); }
void vm_write64(uint64_t a, uint64_t v) { v = __builtin_bswap64(v); memcpy(mem + a %% sizeof mem, &v, 8); }
uint32_t vm_read32(uint64_t a) { uint32_t v; memcpy(&v, mem + a %% sizeof mem, 4); return __builtin_bswap32(v); }
void vm_write32(uint64_t a, uint32_t v) { v = __builtin_bswap32(v); memcpy(mem + a %% sizeof mem, &v, 4); }
void ps3_hle_call(unsigned int, ppu_context*) {}
void ps3_indirect_call(ppu_context*) {}
PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*);
%(handlers)s
}
const unsigned char* g_spu_coh_bits = nullptr;
int ppu_cost_on = 0;
unsigned long long ppu_acc_slow_ld, ppu_acc_slow_st, ppu_acc_coh_st;
int vm_inline_ok = 0, vm_inline_st_ok = 0;
uint32_t ppu_vm_size = sizeof mem, ppu_hle_inject_base = 0, g_barrier_sync_watch = 0, g_null_sweep_hi = 0;
unsigned char g_ppu_vm_page[65536];
static void run(void (*f)(ppu_context*), const char* name) {
    memset(mem, 0, sizeof mem);
    ppu_context c;
    memset(&c, 0, sizeof c);
    c.gpr[1] = 0x38000;
    f(&c);
    while (g_trampoline_fn) { void (*t)(void*) = g_trampoline_fn; g_trampoline_fn = 0; t(&c); }
    printf("%%s r3=%%llX r4=%%llX r6=%%llX r9=%%llX r11=%%llX mem=%%X\n", name, (unsigned long long)c.gpr[3],
           (unsigned long long)c.gpr[4], (unsigned long long)c.gpr[6], (unsigned long long)c.gpr[9],
           (unsigned long long)c.gpr[11], vm_read32(%(mem)d));
}
int main() {
%(calls)s
    return 0;
}
'''

HOOKED = {"f_before": "r3=D r4=65 r6=0 r9=0 r11=0 mem=0",
          "f_instead": "r3=C0001234 r4=30004 r6=4D r9=0 r11=0 mem=C0001234",
          "f_loop": "r3=19A r4=0 r6=0 r9=4 r11=0 mem=0",
          "f_cr": "r3=0 r4=0 r6=0 r9=2 r11=0 mem=0",
          "f_regs": "r3=55 r4=66 r6=0 r9=0 r11=20000000 mem=0",
          "f_multi": "r3=3EF r4=0 r6=0 r9=0 r11=0 mem=0",
          "f_jump": "r3=452 r4=0 r6=0 r9=0 r11=0 mem=0",
          "tail_mid": "r3=3EE r4=0 r6=0 r9=0 r11=0 mem=0"}
PLAIN = {"f_before": "r3=C r4=0 r6=0 r9=0 r11=0 mem=0",
         "f_instead": "r3=1234 r4=30004 r6=9 r9=0 r11=0 mem=1234",
         "f_loop": "r3=A r4=0 r6=0 r9=0 r11=0 mem=0",
         "f_cr": "r3=0 r4=0 r6=0 r9=0 r11=0 mem=0",
         "f_regs": "r3=0 r4=0 r6=0 r9=0 r11=0 mem=0",
         "f_multi": "r3=7 r4=0 r6=0 r9=0 r11=0 mem=0",
         "f_jump": "r3=6A r4=0 r6=0 r9=0 r11=0 mem=0",
         "tail_mid": "r3=6 r4=0 r6=0 r9=0 r11=0 mem=0"}


# ---------------------------------------------------------------- helpers

def entry(text, mode, addr, end, handler, drop=(), **over):
    """One hooks-file entry for the bytes of text, with its pins."""
    stop = addr + 4 if end is None else end
    e = {"addr": hex(addr), "handler": handler, "mode": mode,
         "code": hashlib.sha256(text[addr - BASE:stop - BASE]).hexdigest(), "ppu_pin": PIN}
    if end is not None:
        e["end"] = hex(end)
    e.update(over)
    for key in drop:
        e.pop(key)
    return e


def build_spill():
    """Three functions that spill r30 after a hook set it, use r30 for something else, and reload it."""
    p = Program()

    def spill(p, name, slot, frame, instead):
        if frame:
            p.emit(stdu(1, -0x80, 1))
        p.label(name + ".site")
        if instead:
            p.emit(addi(30, 0, 5))
            p.label(name + ".end")
        p.emit(std(30, slot, 1), addi(30, 0, 1), ld(30, slot, 1), addi(3, 30, 0))
        if frame:
            p.emit(addi(1, 1, 0x80))
        p.emit(BLR)

    p.function("s_before", lambda p: spill(p, "s_before", 0x70, True, False))
    p.function("s_instead", lambda p: spill(p, "s_instead", 0x70, True, True))
    p.function("s_leaf", lambda p: spill(p, "s_leaf", -0x10, False, False))      # no stdu: the slot is below r1
    text, funcs = p.assemble()
    return text, funcs, dict(p.labels)


def main_entries(text, labels):
    return [entry(text, mode, labels[a], None if b is None else labels[b], h) for mode, a, b, h in MAIN_HOOKS]


def lift(folder, text, funcs, entries, jobs=1, lifter=None, extra=(), name="lift", schema=None, pinned_arg=PINNED,
         insn_patches=None):
    """Lifts the program; returns (the finished process, the lift folder)."""
    lifter = lifter or LIFTER      # at call time: the planted-fault tests swap the module's LIFTER
    elf = os.path.join(folder, "t.elf")
    synth_elf.make_elf(elf, [(BASE, text, synth_elf.PF_R | synth_elf.PF_X)])
    with open(os.path.join(folder, "f.json"), "w") as f:
        json.dump(funcs, f)
    out = os.path.join(folder, name)
    cmd = [sys.executable, "-I", "-B", lifter, elf, "-o", out, "--jobs", str(jobs), "--functions",
           os.path.join(folder, "f.json"), "--code-end", hex(BASE + len(text))]
    if entries is not None:
        doc = {"hooks": entries}
        if schema:
            doc["schema"] = schema
        with open(os.path.join(folder, "hooks.json"), "w") as f:
            json.dump(doc, f)
        cmd += ["--site-hooks", os.path.join(folder, "hooks.json")]
        if pinned_arg:
            cmd += ["--site-hooks-pinned", pinned_arg]
    if insn_patches:
        with open(os.path.join(folder, "insn.json"), "w") as f:
            json.dump({"patches": insn_patches}, f)
        cmd += ["--insn-patches", os.path.join(folder, "insn.json")]
    return subprocess.run(cmd + list(extra), capture_output=True, text=True, timeout=300), out


def files(out):
    got = {}
    for n in sorted(os.listdir(out)):
        with open(os.path.join(out, n), "rb") as f:
            got[n] = f.read()
    return got


def source(out):
    got = []
    for n in sorted(os.listdir(out)):
        if n.endswith(".cpp"):
            with open(os.path.join(out, n), encoding="utf-8") as f:
                got.append(f.read())
    return "".join(got)


def build_and_run(folder, out, names, handlers):
    """Builds the lift with the harness and runs it; returns {name: result text}."""
    if not CXX:
        raise unittest.SkipTest("no C++ compiler (set CXX or put clang++ on PATH)")
    calls = "\n".join(f'    run({sym}, "{name}");' for name, sym in names)
    with open(os.path.join(folder, "harness.cpp"), "w") as f:
        f.write(HARNESS % {"handlers": handlers, "calls": calls, "mem": MEM_ADDR})
    exe = os.path.join(folder, "run")
    chunks = [os.path.join(out, n) for n in sorted(os.listdir(out)) if n.endswith(".cpp")]
    r = subprocess.run([CXX, "-std=gnu++17", "-O1", "-Wno-macro-redefined", "-I", out, "-I",
                        os.path.join(HERE, "ps3recomp", "runtime", "ppu"), os.path.join(folder, "harness.cpp")]
                       + chunks + ["-o", exe], capture_output=True, text=True)
    if r.returncode:
        raise AssertionError("build: " + r.stdout + r.stderr)
    lines = subprocess.run([exe], capture_output=True, text=True, timeout=60).stdout.splitlines()
    return {ln.split(" ", 1)[0]: ln.split(" ", 1)[1] for ln in lines}


def plant(folder, old, new, old2=None, new2=None):
    """A copy of the carried lifter with one text replaced (two for a fault that needs both); returns its path."""
    with open(LIFTER, encoding="utf-8") as f:
        text = f.read()
    for a, b in ((old, new), (old2, new2)):
        if a is None:
            continue
        if text.count(a) != 1:
            raise AssertionError(f"the plant's place is gone: {a!r} x{text.count(a)}")
        text = text.replace(a, b)
    tools = os.path.join(folder, "tools")
    shutil.copytree(os.path.dirname(LIFTER), tools)
    path = os.path.join(tools, "ppu_lifter.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


# PLANTS: name -> (the test that must catch it, text, replacement[, second text, replacement]); one lifter each.
PLANTS = {
    "fusion-kept": ("test_cr_field_is_written_before_a_handler_reads_it",
                    "if any(_SITE_HOOK_MARK in ln for ln in body_lines):", "if False:"),
    "range-not-skipped": ("test_both_modes_run", "if insn.addr < replaced_to:", "if False:"),
    "label-in-range": ("test_a_branch_target_inside_a_range_is_refused",
                       "inside = sorted(t for t in internal_targets if addr < t < stop)", "inside = []"),
    "body-inside-range": ("test_a_body_that_begins_inside_a_range_is_refused",
                          'if mode == "instead" and prev < start < stop:', "if False:"),
    "past-the-end": ("test_a_range_past_the_end_of_the_body_is_refused", "if stop > end:", "if False:",
                     "gone = [a for a in range(addr, stop, 4) if a not in by_addr]", "gone = []"),
    "bytes-not-pinned": ("test_pins_are_checked", 'if have != str(e["code"]).lower():', "if False:"),
    "lifter-not-pinned": ("test_pins_are_checked", 'if str(e["ppu_pin"]) != lifter_pin:', "if False:"),
    "branch-allowed": ("test_a_range_must_be_straight_line", "            if what:\n", "            if False:\n"),
    "unplaced-ignored": ("test_an_entry_placed_in_no_body_is_refused", "        if _hm:\n", "        if False:\n"),
    "count-one": ("test_every_entry_reports_its_bodies", "bodies[a] = bodies.get(a, 0) + 1", "bodies[a] = 1"),
    "reload-rewritten": ("test_a_register_a_handler_set_survives_a_spill",
                         "_hooked = any(_SITE_HOOK_MARK in _l for _l in func.body_lines)", "_hooked = False"),
    "name-ends-the-body": ("test_a_handler_name_does_not_end_the_body", "        if _SITE_HOOK_RE.match(s):", "        if False:"),
    "no-drain": ("test_a_trampoline_a_handler_leaves_is_drained",
                 'plan[addr] = (f"{handler}(ctx); DRAIN_TRAMPOLINE(ctx);  /* site hook 0x{addr:08X} before */", 0)',
                 'plan[addr] = (f"{handler}(ctx); /* no drain */  /* site hook 0x{addr:08X} before */", 0)',
                 'r"^(?P<h>[A-Za-z_]\\w*)\\(ctx\\); DRAIN_TRAMPOLINE\\(ctx\\);  "',
                 'r"^(?P<h>[A-Za-z_]\\w*)\\(ctx\\); .{18}"'),
    "unknown-key-ignored": ("test_malformed_files_are_refused",
                            'for key in sorted(set(e) - {"addr", "end", "handler", "mode", "code", "ppu_pin"}):', "for key in ():"),
    "workers-lose-hooks": ("test_two_jobs_lift_the_same",
                           'lifter.set_site_hooks(_WORKER_STATE.get("site_hooks", {}))', "pass"),
}


# The plants only a built program shows: without a C++ compiler their tests are skipped, so the plants are too.
NEED_CXX = {"range-not-skipped", "reload-rewritten", "no-drain"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="site-hooks-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.n = 0

    def folder(self, name=None):
        self.n += 1
        path = os.path.join(self.tmp, name or f"w{self.n}")
        os.mkdir(path)
        return path

    def refused(self, text, funcs, entries, needles, jobs=1, lifter=None, **kw):
        """Lifts and expects a refusal that says each needle; no traceback and no output folder."""
        folder = self.folder()
        r, out = lift(folder, text, funcs, entries, jobs=jobs, lifter=lifter, **kw)
        self.assertNotEqual(r.returncode, 0, "the lift went through: " + r.stdout[-400:])
        err = r.stderr + r.stdout
        self.assertNotIn("Traceback", err)
        for needle in needles:
            self.assertIn(needle, err)
        self.assertFalse(os.path.exists(out), "a refused lift wrote output")
        return err


class Main(Base):
    def setUp(self):
        super().setUp()
        self.text, self.funcs, self.labels = build_main()
        self.entries = main_entries(self.text, self.labels)
        self.names = [(f["name"], f"func_{int(f['start'], 16):08X}") for f in self.funcs]
        self.names.append(("tail_mid", f"func_{self.labels['multi.mid']:08X}"))

    def lifted(self, name="lift", **kw):
        r, out = lift(self.folder(), self.text, self.funcs, self.entries, name=name, **kw)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r, out

    def test_both_modes_run(self):
        """Every case runs as the handler says: registers it computed, memory it wrote, both read by the lifted code."""
        folder = self.folder("run")
        r, out = lift(folder, self.text, self.funcs, self.entries)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = build_and_run(folder, out, self.names, HANDLERS)
        self.assertEqual(got, HOOKED)

    def test_a_register_a_handler_set_survives_a_spill(self):
        """r30 set by a handler, spilled and reloaded, is the handler's value, not the one from the function's entry."""
        text, funcs, at = build_spill()
        entries = [entry(text, "before", at["s_before.site"], None, "h_r30"),
                   entry(text, "instead", at["s_instead.site"], at["s_instead.end"], "h_r30"),
                   entry(text, "before", at["s_leaf.site"], None, "h_r30")]
        folder = self.folder("spill")
        r, out = lift(folder, text, funcs, entries)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        names = [(f["name"], f"func_{int(f['start'], 16):08X}") for f in funcs]
        got = build_and_run(folder, out, names, "void h_r30(ppu_context* c) { c->gpr[30] = 0x777; }")
        self.assertEqual({n: v.split()[0] for n, v in got.items()}, {n: "r3=777" for n, _ in names})
        # the premise: without hooks the same reload is rewritten to the value from the function's entry
        r, plain = lift(folder, text, funcs, None, name="plain")
        self.assertIn("ctx->gpr[30] = _cs_30;", source(plain))

    def test_a_trampoline_a_handler_leaves_is_drained(self):
        """A handler that leaves a tail call pending: it runs before the instruction at the site."""
        text, funcs, at = self.text, self.funcs, self.labels
        folder = self.folder("drain")
        r, out = lift(folder, text, funcs, [entry(text, "before", at["before.site"], None, "h_tail")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        handlers = ("static void later(void* p) { ((ppu_context*)p)->gpr[3] *= 16; }\n"
                    "void h_tail(ppu_context*) { g_trampoline_fn = later; }")
        got = build_and_run(folder, out, [n for n in self.names if n[0] == "f_before"], handlers)
        self.assertEqual(got["f_before"].split()[0], "r3=1B")      # 1 * 16 + 10 + 1

    def test_a_handler_name_does_not_end_the_body(self):
        """A range that ends its body goes on into the next one, also when the handler's name looks like a terminator."""
        p = Program()
        p.function("f", lambda p: (p.emit(addi(3, 0, 1)), p.label("s"), p.emit(addi(3, 3, 1))))
        p.function("g", lambda p: p.emit(addi(3, 3, 2), BLR))
        text, funcs = p.assemble()
        for handler in ("h_x", "return_x", "func_x"):
            with self.subTest(handler=handler):
                r, out = lift(self.folder(), text, funcs, [entry(text, "instead", p.labels["s"], p.labels["g"], handler)])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f"g_trampoline_fn = (void(*)(void*))func_{p.labels['g']:08X}", source(out))

    def test_options_without_a_file_are_refused(self):
        for extra, needle in ((("--site-hooks", ""), "no such file"), (("--site-hooks-pinned", PINNED), "without --site-hooks")):
            with self.subTest(option=extra[0]):
                self.refused(self.text, self.funcs, None, [needle], extra=extra)

    def test_off_means_no_hook_and_the_programs_run_as_before(self):
        folder = self.folder("off")
        r, out = lift(folder, self.text, self.funcs, None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        src = source(out)
        self.assertNotIn("site hook", src)
        self.assertNotIn("h_before", src)
        self.assertNotIn("site hook", r.stdout)
        # no handler is defined: the build would not link if the lift called one
        self.assertEqual(build_and_run(folder, out, self.names, ""), PLAIN)

    def test_every_entry_reports_its_bodies(self):
        r, _ = self.lifted()
        for mode, a, b, h in MAIN_HOOKS:
            want = 2 if a == "multi.site" else 1
            span = "" if b is None else f"-0x{self.labels[b]:08X}"
            line = f"0x{self.labels[a]:08X}{span} {mode} {h}: {want} bod{'y' if want == 1 else 'ies'}"
            self.assertIn(line, r.stdout)

    def test_cr_field_is_written_before_a_handler_reads_it(self):
        """The lifter fuses a compare into its branch and leaves out the CR write; a handler in the body must see it."""
        folder = self.folder("cr")
        r0, plain = lift(folder, self.text, self.funcs, None, name="plain")
        self.assertIn("CR fusion", source(plain))       # the premise: this program is fused without hooks
        r, out = lift(folder, self.text, self.funcs, self.entries)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("CR fusion", source(out))

    def test_two_jobs_lift_the_same(self):
        for extra in ((), ("--chunks", "3")):
            with self.subTest(extra=extra):
                _, one = self.lifted("one", jobs=1, extra=extra)
                _, two = self.lifted("two", jobs=2, extra=extra)
                a, b = files(one), files(two)
                self.assertEqual(sorted(a), sorted(b))
                for n in a:
                    self.assertEqual(a[n], b[n], f"{n} differs between --jobs 1 and --jobs 2")
                self.assertIn("/* site hook 0x", source(one))

    def test_the_other_tools_read_the_output(self):
        folder = self.folder("tools")
        r0, plain = lift(folder, self.text, self.funcs, None, name="plain")
        r1, hooked = lift(folder, self.text, self.funcs, self.entries)
        self.assertEqual((r0.returncode, r1.returncode), (0, 0))
        counts = {}
        for name, out in (("plain", plain), ("hooked", hooked)):
            j = os.path.join(folder, name + ".json")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = lift_coverage.main(["--elf", os.path.join(folder, "t.elf"), "--functions",
                                         os.path.join(folder, "f.json"), "--recomp-dir", out, "--code-end",
                                         hex(BASE + len(self.text)), "--toc", "0x00090000", "--json", j])
            self.assertEqual(rc, 0, buf.getvalue())
            with open(j) as f:
                counts[name] = json.load(f)["counts"]
        self.assertEqual(counts["plain"]["lifted functions"], counts["hooked"]["lifted functions"])
        self.assertEqual(counts["plain"]["gap"], counts["hooked"]["gap"])
        j = os.path.join(folder, "diff.json")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = lift_diff.main([plain, hooked, "--json", j])
        self.assertEqual(rc, 0)
        with open(j) as f:
            doc = json.load(f)
        changed = sorted(u["name"] for u in doc["units"] if u["kind"] == "function" and u["change"] == "changed")
        want = [f"func_{int(f['start'], 16):08X}" for f in self.funcs if f["name"] != "f_jump"]
        want.append(f"func_{self.labels['multi.mid']:08X}")       # the tail entry holds a site too
        self.assertEqual(changed, sorted(want))
        self.assertEqual((doc["counts"]["added"], doc["counts"]["removed"]), (0, 0))

    def test_pins_are_checked(self):
        before = self.entries[0]
        a = before["addr"]
        cases = {
            "bytes": ([entry(self.text, "before", int(a, 16), None, "h_before", code="00" * 32)], "different executable"),
            "bytes of another word": ([entry(self.text, "before", int(a, 16), None, "h_before",
                                             code=hashlib.sha256(b"\0\0\0\0").hexdigest())], "different executable"),
            "lifter": ([dict(before, ppu_pin="0" * 12)], "was reviewed against lifter pin"),
            "no code": ([{k: v for k, v in before.items() if k != "code"}], 'no "code"'),
            "no pin": ([{k: v for k, v in before.items() if k != "ppu_pin"}], 'no "ppu_pin"'),
        }
        for name, (entries, needle) in cases.items():
            with self.subTest(pin=name):
                self.refused(self.text, self.funcs, entries, [needle, "h_before", a])
        with self.subTest(pin="no PINNED.txt"):
            self.refused(self.text, self.funcs, [before], ["no such file"], pinned_arg=os.path.join(self.tmp, "none.txt"))
        with self.subTest(pin="another executable"):
            other = bytearray(self.text)
            i = int(a, 16) - BASE
            other[i:i + 4] = (NOP).to_bytes(4, "big")
            self.refused(bytes(other), self.funcs, [before], ["different executable"])

    def test_the_default_pinned_file_is_the_carried_one(self):
        r, out = lift(self.folder(), self.text, self.funcs, [self.entries[0]], pinned_arg=None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_changed_lifter_is_refused(self):
        """The id is the lifter's: a PINNED.txt with another carried file hash gives another id."""
        folder = self.folder("pinned")
        with open(PINNED, encoding="utf-8") as f:
            lines = f.read().split("\n")
        lines = [ln.replace("file tools/ppu_lifter.py sha256=", "file tools/ppu_lifter.py sha256=0") for ln in lines]
        other = os.path.join(folder, "PINNED.txt")
        with open(other, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        self.assertNotEqual(pinned.lifter_pin(other), PIN)
        self.refused(self.text, self.funcs, self.entries[:1], ["was reviewed against lifter pin"], pinned_arg=other)
        # and the lifter computes the id as pinned.py does
        self.refused(self.text, self.funcs, [dict(self.entries[0], ppu_pin=pinned.lifter_pin(other))], ["lifter pin"])

    def test_malformed_files_are_refused(self):
        e = self.entries[0]
        addr = int(e["addr"], 16)
        rng = self.entries[1]
        cases = {
            "duplicate address": ([e, dict(e)], ["same address"]),
            "a before inside a replaced range": (
                [rng, entry(self.text, "before", int(rng["addr"], 16) + 4, None, "h_x")], ["lies inside the range"]),
            "mode": ([dict(e, mode="after")], ["is not \"before\" or \"instead\""]),
            "handler is a lifted name": ([dict(e, handler="func_00010000")], ["not a lifted function's name"]),
            "handler is not an identifier": ([dict(e, handler="a b")], ["not a lifted function's name"]),
            "before with end": ([dict(e, end=hex(addr + 8))], ["no \"end\""]),
            "instead without end": ([dict(rng, end=None)], []),
            "end below addr": ([dict(rng, end=rng["addr"])], ["above addr"]),
            "unknown key": ([dict(e, adr="0x0")], ["unknown key 'adr'"]),
            "unaligned": ([dict(e, addr=hex(addr + 2))], ["aligned"]),
            "outside the input": ([dict(e, addr=hex(BASE + len(self.text)))], ["not inside one segment"]),
            "empty": ([], ['no "hooks" list']),
        }
        for name, (entries, needles) in cases.items():
            with self.subTest(case=name):
                if name == "instead without end":
                    entries = [{k: v for k, v in rng.items() if k != "end"}]
                    needles = ['needs "end"']
                self.refused(self.text, self.funcs, entries, needles)
        with self.subTest(case="schema"):
            self.refused(self.text, self.funcs, [e], ["loom.site-hooks/1"], schema="other/2")
        with self.subTest(case="an insn patch inside a replaced range"):
            patch = {"addr": rng["addr"], "orig": hex(int.from_bytes(self.text[addr_off(rng):addr_off(rng) + 4], "big")),
                     "new": "0x60000000", "guard": "g_x"}
            self.refused(self.text, self.funcs, [rng], ["--insn-patches", "inside the range"], insn_patches=[patch])

    def test_insn_patch_beside_a_before_hook_is_kept(self):
        e = self.entries[0]
        word = int.from_bytes(self.text[addr_off(e):addr_off(e) + 4], "big")
        patch = {"addr": e["addr"], "orig": hex(word), "new": "0x60000000", "guard": "g_x"}
        r, out = lift(self.folder(), self.text, self.funcs, [e], insn_patches=[patch])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        src = source(out)
        self.assertLess(src.index("h_before(ctx)"), src.index("insn patch 0x"))

    def test_a_range_must_be_straight_line(self):
        words = [("a branch", 0x48000008), ("a call", 0x48000009), ("a branch", 0x41820008),
                 ("a return or indirect branch", BLR), ("a return or indirect branch", BCTR),
                 ("a system call", SC), ("a trap", 0x7C800008)]
        for what, word in words:
            with self.subTest(range=what, word=hex(word)):
                p = Program()
                p.function("f", lambda p: (p.emit(addi(3, 0, 1)), p.label("s"), p.emit(addi(3, 3, 1), word, addi(3, 3, 2)),
                                           p.label("e"), p.emit(BLR)))
                text, funcs = p.assemble()
                self.refused(text, funcs, [entry(text, "instead", p.labels["s"], p.labels["e"], "h_x")],
                             [what, f"0x{p.labels['s'] + 4:08X}", "h_x"])
        with self.subTest(range="CR logic and a move to CTR are straight-line"):
            p = Program()
            p.function("f", lambda p: (p.emit(addi(3, 0, 1)), p.label("s"), p.emit(crxor(6, 6, 6), mtspr(CTR, 3)),
                                       p.label("e"), p.emit(BLR)))
            text, funcs = p.assemble()
            r, _ = lift(self.folder(), text, funcs, [entry(text, "instead", p.labels["s"], p.labels["e"], "h_x")])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_branch_target_inside_a_range_is_refused(self):
        p = Program()

        def f(p):
            p.emit(cmpwi(0, 4, 0))
            p.bc(12, 2, "mid")
            p.emit(addi(3, 0, 0))
            p.label("s")
            p.emit(addi(3, 3, 1))
            p.label("mid")
            p.emit(addi(3, 3, 2), addi(3, 3, 3))
            p.label("e")
            p.emit(BLR)
        p.function("f", f)
        text, funcs = p.assemble()
        e = entry(text, "instead", p.labels["s"], p.labels["e"], "h_x")
        for jobs in (1, 2):
            self.refused(text, funcs, [e], ["h_x", f"0x{p.labels['mid']:08X}", "is a branch target"], jobs=jobs)
        # a branch to the range's first word or its end is fine: the label stays outside the replaced code
        p2 = Program()

        def g(p):
            p.emit(cmpwi(0, 4, 0))
            p.bc(12, 2, "s")
            p.emit(addi(3, 0, 0))
            p.label("s")
            p.emit(addi(3, 3, 1), addi(3, 3, 2))
            p.label("e")
            p.emit(BLR)
        p2.function("g", g)
        text2, funcs2 = p2.assemble()
        r, out = lift(self.folder(), text2, funcs2, [entry(text2, "instead", p2.labels["s"], p2.labels["e"], "h_x")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        src = source(out)
        self.assertLess(src.index(f"loc_{p2.labels['s']:08X}:"), src.index("h_x(ctx)"))

    def test_a_range_past_the_end_of_the_body_is_refused(self):
        p = Program()
        p.function("f", lambda p: (p.emit(addi(3, 0, 1)), p.label("s"), p.emit(addi(3, 3, 1))))
        p.function("g", lambda p: (p.emit(addi(3, 3, 2)), p.label("e"), p.emit(BLR)))
        text, funcs = p.assemble()
        e = entry(text, "instead", p.labels["s"], p.labels["e"], "h_x")
        self.refused(text, funcs, [e], ["h_x", f"0x{p.labels['s']:08X}", "past the end of the body"])
        # the same range, ending at the body's end, is placed and the body goes on into the next
        e = entry(text, "instead", p.labels["s"], p.labels["g"], "h_x")
        r, out = lift(self.folder(), text, funcs, [e])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("g_trampoline_fn = (void(*)(void*))func_", source(out))

    def test_a_body_that_begins_inside_a_range_is_refused(self):
        p = Program()
        p.function("big", lambda p: (p.emit(addi(3, 0, 0)), p.label("s"), p.emit(addi(3, 3, 1)), p.label("mid"),
                                     p.emit(addi(3, 3, 2), addi(3, 3, 3)), p.label("e"), p.emit(BLR)))
        p.function("jumper", lambda p: p.branch("mid"))
        text, funcs = p.assemble()
        e = entry(text, "instead", p.labels["s"], p.labels["e"], "h_x")
        for jobs in (1, 2):
            self.refused(text, funcs, [e], ["h_x", f"0x{p.labels['mid']:08X}", "begins inside the replaced range"],
                         jobs=jobs)

    def test_an_entry_placed_in_no_body_is_refused(self):
        p = Program()
        p.function("f", lambda p: p.emit(addi(3, 0, 1), BLR))
        p.label("gap")
        p.emit(NOP, NOP)
        p.function("g", lambda p: p.emit(addi(3, 0, 2), BLR))
        text, funcs = p.assemble()
        e = entry(text, "before", p.labels["gap"], None, "h_gap")
        self.refused(text, funcs, [e, entry(text, "before", p.labels["f"], None, "h_f")],
                     ["placed in no lifted body", f"0x{p.labels['gap']:08X} before h_gap"])
        r, _ = lift(self.folder(), text, funcs, [entry(text, "before", p.labels["f"], None, "h_f")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_sites_at_a_functions_first_and_last_instruction(self):
        """A site at a function's first instruction and one at its return are placed."""
        for where in ("first", "last"):
            with self.subTest(site=where):
                p = Program()
                p.function("f", lambda p: (p.label("a"), p.emit(addi(3, 0, 1)), p.label("b"), p.emit(BLR)))
                text, funcs = p.assemble()
                e = entry(text, "before", p.labels["a" if where == "first" else "b"], None, "h_x")
                r, out = lift(self.folder(), text, funcs, [e])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("1 body", r.stdout)


def addr_off(e):
    return int(e["addr"], 16) - BASE


class Planted(Base):
    """Each planted fault must be caught by the test named in PLANTS: the test, run on the planted lifter, fails."""

    def test_every_plant_is_caught(self):
        for name, (test, *edits) in PLANTS.items():
            with self.subTest(plant=name, caught_by=test):
                if name in NEED_CXX and not CXX:
                    self.skipTest("no C++ compiler: the test that catches it is skipped")
                folder = self.folder("plant-" + name)
                path = plant(folder, *edits)
                case = Main(test)
                global LIFTER
                saved, LIFTER = LIFTER, path
                try:
                    result = unittest.TestResult()
                    case.run(result)
                finally:
                    LIFTER = saved
                self.assertTrue(result.failures or result.errors,
                                f"{name}: {test} passed on a lifter with the fault planted")


if __name__ == "__main__":
    unittest.main()
