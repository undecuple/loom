"""--trap-dropped: a branch the lifter drops calls the port's trap when it is reached (no game code or data).

The lifter drops a branch whose target lies outside the code window: a `bl` becomes a comment (the program goes on as
if the call had returned), a `b` becomes a return, and a taken `bc` a return. In a real lift such a branch is data read
as code, or code that never runs, and a list made from the lift's markers names each one. With --trap-dropped the lifter writes a call to
the port's ps3_dropped_branch(ctx, site, target, kind) before what it does today, so a dropped branch that is reached
after all stops with a report instead of going on quietly. Off by default, and then the lift has no trap at all.

Here a made-up program with one dropped branch of each kind is lifted from an ELF with and without the option, built
with clang++ (or $CXX) and run, with one job and with two (the lifter's worker processes). The comment markers stay the
same, so a list made from them counts the same lift either way.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import synth_elf  # noqa: E402
from synth_ppc import BASE, BLR, addi, cmpwi  # noqa: E402
from synth_ppc import Program  # noqa: E402

LIFTER = os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py")
CXX = os.environ.get("CXX") or shutil.which("clang++")
NOCODE = BASE + 0x4000          # past the code window, and in reach of a bc
MARKER = re.compile(r"/\* (bl|b|bc) -> non-code 0x([0-9A-F]{8}) \*/")
TRAP = "ps3_dropped_branch("
BO_TRUE, CR0_EQ = 12, 2         # beq cr0


def f_bl(p):        # r3 = 1; bl NOCODE; r3 += 1; return: the call is dropped, so 2
    p.emit(addi(3, 0, 1))
    p.branch("nocode", link=True)
    p.emit(addi(3, 3, 1), BLR)


def f_b(p):         # r3 = 5; b NOCODE: a tail call, dropped, so the function returns 5
    p.emit(addi(3, 0, 5))
    p.branch("nocode")


def f_bc_taken(p):  # r3 = 0; beq NOCODE (taken); r3 = 7; return: returns 0 at the dropped branch
    p.emit(addi(3, 0, 0), cmpwi(0, 3, 0))
    p.bc(BO_TRUE, CR0_EQ, "nocode")
    p.emit(addi(3, 0, 7), BLR)


def f_bc_not(p):    # r3 = 1; beq NOCODE (not taken); r3 = 7; return: 7, and no trap
    p.emit(addi(3, 0, 1), cmpwi(0, 3, 0))
    p.bc(BO_TRUE, CR0_EQ, "nocode")
    p.emit(addi(3, 0, 7), BLR)


FUNCS = [("f_bl", f_bl), ("f_b", f_b), ("f_bc_taken", f_bc_taken), ("f_bc_not", f_bc_not)]

HARNESS = r'''
#include "ppu_recomp.h"
#include <cstdio>
#include <cstring>
static uint8_t mem[0x50000];
extern "C" {
uint8_t* vm_base = mem;
void ps3_hle_call(unsigned int, ppu_context*) {}
void ps3_indirect_call(ppu_context*) { printf("indirect call\n"); }
PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*);
%(trap)s
}
const unsigned char* g_spu_coh_bits = nullptr;
int ppu_cost_on = 0;
unsigned long long ppu_acc_slow_ld, ppu_acc_slow_st, ppu_acc_coh_st;
int vm_inline_ok = 0, vm_inline_st_ok = 0;
uint32_t ppu_vm_size = sizeof mem, ppu_hle_inject_base = 0, g_barrier_sync_watch = 0, g_null_sweep_hi = 0;
unsigned char g_ppu_vm_page[65536];
static void run(void (*f)(ppu_context*), const char* name) {
    ppu_context c;
    memset(&c, 0, sizeof c);
    c.gpr[1] = 0x38000;
    f(&c);
    printf("%%s r3=%%u\n", name, (unsigned)c.gpr[3]);
}
int main() {
%(calls)s
    return 0;
}
'''
# The port's trap as a test double: it records the call and returns, so the run goes on and every site is seen.
TRAP_DOUBLE = ('void ps3_dropped_branch(ppu_context*, uint32_t site, uint32_t target, const char* kind) '
               '{ printf("trap %s site=%08X target=%08X\\n", kind, (unsigned)site, (unsigned)target); }')


def lift(folder, option, lifter=LIFTER, jobs=1):
    """Lifts the program; returns (the lift folder, its source text, its header text, {name: entry})."""
    p = Program()
    for name, body in FUNCS:
        p.function(name, body)
    p.labels["nocode"] = NOCODE
    text, funcs = p.assemble()
    elf = os.path.join(folder, "t.elf")
    synth_elf.make_elf(elf, [(BASE, text, synth_elf.PF_R | synth_elf.PF_X)])
    with open(os.path.join(folder, "f.json"), "w") as f:
        json.dump(funcs, f)
    out = os.path.join(folder, "lift")
    cmd = [sys.executable, "-I", "-B", lifter, elf, "-o", out, "--jobs", str(jobs), "--functions",
           os.path.join(folder, "f.json"), "--code-end", hex(BASE + len(text))] + (["--trap-dropped"] if option else [])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise AssertionError(r.stdout + r.stderr)
    with open(os.path.join(out, "ppu_recomp_000.cpp"), encoding="utf-8") as f:
        source = f.read()
    with open(os.path.join(out, "ppu_recomp.h"), encoding="utf-8") as f:
        header = f.read()
    return out, source, header, {f["name"]: int(f["start"], 16) for f in funcs}


def run(folder, out, entries, trap):
    """Builds the lift with the harness and runs it; returns its output lines. Without a C++ compiler the test stops
    here as skipped, after the checks on the lift's text before this call have run."""
    if not CXX:
        raise unittest.SkipTest("no C++ compiler (set CXX or put clang++ on PATH)")
    calls = "\n".join(f'    run(func_{entries[name]:08X}, "{name}");' for name, _ in FUNCS)
    with open(os.path.join(folder, "harness.cpp"), "w") as f:
        f.write(HARNESS % {"trap": TRAP_DOUBLE if trap else "", "calls": calls})
    exe = os.path.join(folder, "run")
    r = subprocess.run([CXX, "-std=gnu++17", "-O1", "-Wno-macro-redefined", "-I", out, "-I",
                        os.path.join(HERE, "ps3recomp", "runtime", "ppu"), os.path.join(folder, "harness.cpp"),
                        os.path.join(out, "ppu_recomp_000.cpp"), "-o", exe], capture_output=True, text=True)
    if r.returncode:
        raise AssertionError("build: " + r.stdout + r.stderr)
    return subprocess.run([exe], capture_output=True, text=True, timeout=60).stdout.splitlines()


CALL = r'ps3_dropped_branch\(ctx, 0x[0-9A-F]{8}u, 0x[0-9A-F]{8}u, "(?:bl|b|bc)"\)'
UNDO = [(re.compile(r"^(\s*)" + CALL + r"; (/\* bl -> non-code 0x[0-9A-F]{8} \*/)$"), r"\1\2;"),
        (re.compile(r"^(\s*)return " + CALL + r"; (/\* b -> non-code 0x[0-9A-F]{8} \*/)$"), r"\1return; \2"),
        (re.compile(r"^(\s*)if \(\((.*)\) && \(" + CALL + r", 1\)\) return; (/\* bc -> non-code 0x[0-9A-F]{8} \*/)$"),
         r"\1if (\2) return; \3")]


def undo(line):
    """A trapped line with its call taken out again, by the one form each kind may have."""
    for pattern, repl in UNDO:
        if pattern.match(line):
            return pattern.sub(repl, line)
    return line


class TrapDropped(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="trap-dropped-test-")
        self.addCleanup(shutil.rmtree, self.tmp)

    def folder(self, name):
        path = os.path.join(self.tmp, name)
        os.mkdir(path)
        return path

    def test_off_by_default_no_trap_anywhere(self):
        folder = self.folder("off")
        out, source, header, entries = lift(folder, False)
        self.assertNotIn("ps3_dropped_branch", source + header)
        self.assertEqual(sorted(k for k, _ in MARKER.findall(source)), ["b", "bc", "bc", "bl"])
        # The build defines no trap: it would not link if the lift called one.
        ran = run(folder, out, entries, trap=False)
        self.assertEqual(ran, ["f_bl r3=2", "f_b r3=5", "f_bc_taken r3=0", "f_bc_not r3=7"])

    def test_on_traps_each_reached_branch_once(self):
        folder = self.folder("on")
        out, source, _, entries = lift(folder, True)
        ran = run(folder, out, entries, trap=True)
        bl_site, b_site = entries["f_bl"] + 4, entries["f_b"] + 4
        taken_site = entries["f_bc_taken"] + 8
        self.assertEqual(ran, [f"trap bl site={bl_site:08X} target={NOCODE:08X}", "f_bl r3=2",
                               f"trap b site={b_site:08X} target={NOCODE:08X}", "f_b r3=5",
                               f"trap bc site={taken_site:08X} target={NOCODE:08X}", "f_bc_taken r3=0",
                               "f_bc_not r3=7"])

    def test_on_with_two_jobs_traps_each_reached_branch_once(self):
        folder = self.folder("on-j2")
        out, source, _, entries = lift(folder, True, jobs=2)
        self.assertEqual(source.count(TRAP), 4)
        ran = run(folder, out, entries, trap=True)
        self.assertEqual(sum(line.startswith("trap ") for line in ran), 3)
        self.assertEqual([line.split()[1] for line in ran if line.startswith("trap ")], ["bl", "b", "bc"])

    def test_markers_and_everything_else_unchanged(self):
        off_dir, on_dir = self.folder("off"), self.folder("on")
        _, off, off_h, _ = lift(off_dir, False)
        _, on, on_h, _ = lift(on_dir, True)
        self.assertEqual(MARKER.findall(off), MARKER.findall(on))   # a marker-based list counts the same lift
        off_lines, on_lines = off.splitlines(), on.splitlines()
        self.assertEqual(len(off_lines), len(on_lines))
        changed = [(a, b) for a, b in zip(off_lines, on_lines) if a != b]
        self.assertEqual(len(changed), 4)                           # the four dropped branches, nothing else
        for a, b in changed:
            self.assertEqual(undo(b), a)  # taking the call out gives the line without the option exactly
            self.assertIsNotNone(MARKER.search(a))
            self.assertEqual(MARKER.search(a).group(0), MARKER.search(b).group(0))
            self.assertIn(TRAP, b)
            self.assertNotIn(TRAP, a)
        # The header only gains the trap's declaration, in one place.
        ops = [op for op in difflib.SequenceMatcher(None, off_h.splitlines(), on_h.splitlines(), autojunk=False)
               .get_opcodes() if op[0] != "equal"]
        self.assertEqual([op[0] for op in ops], ["insert"])
        self.assertIn("void ps3_dropped_branch(", "\n".join(on_h.splitlines()[ops[0][3]:ops[0][4]]))
        self.assertNotIn("ps3_dropped_branch", off_h)

    def test_a_lifter_that_misses_a_kind_is_caught(self):
        with open(LIFTER, encoding="utf-8") as f:
            text = f.read()
        for kind in ("bl", "b", "bc"):
            with self.subTest(plant=kind):
                tag = f"self._trap_dropped(insn, tgt, \"{kind}\")"
                self.assertEqual(text.count(tag), 1, f"the {kind} trap's place is gone")
                folder = self.folder("plant-" + kind)
                shutil.copytree(os.path.dirname(LIFTER), os.path.join(folder, "tools"))
                planted = os.path.join(folder, "tools", "ppu_lifter.py")
                with open(planted, "w", encoding="utf-8") as f:
                    f.write(text.replace(tag, '""'))
                out, _, _, entries = lift(folder, True, planted)
                ran = run(folder, out, entries, trap=True)
                self.assertEqual(sum(line.startswith(f"trap {kind} ") for line in ran), 0)
                self.assertEqual(sum(line.startswith("trap ") for line in ran), 2)


if __name__ == "__main__":
    unittest.main()
