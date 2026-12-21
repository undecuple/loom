"""Tests for crash_map.py and hot_funcs.py (no game data). crash_map runs on a small library compiled here from a
file in the lifter's shape (func_XXXXXXXX functions, loc_XXXXXXXX labels, one line per instruction); llvm-objdump's
line listing is the independent record of which address belongs to which line. hot_funcs runs on synthetic samples."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crash_map  # noqa: E402
import hot_funcs  # noqa: E402

CHUNK = """#include <cstdint>
struct ppu_context { uint64_t gpr[32]; };
void func_00010000(ppu_context* ctx) {
    ctx->gpr[3] = 1;
    ctx->gpr[4] = 2;
    if (ctx->gpr[3]) goto loc_00010010;
    ctx->gpr[5] = 3;
loc_00010010:
    ctx->gpr[6] = 4;
    ctx->gpr[7] = 5;
    ctx->gpr[8] = 6;  // TARGET: block 0x00010010, +2, about 0x00010018
}
void func_00010100(ppu_context* ctx) {
    ctx->gpr[9] = 7;  // START: block 0x00010100, +0
}
int native_helper(int x) { return x * 3 + 1; }
"""
TOOLS = ("clang++", "llvm-nm", "llvm-symbolizer", "llvm-objdump")


def run(module, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = module.main(list(argv))
    return rc, out.getvalue()


@unittest.skipUnless(all(shutil.which(t) for t in TOOLS), "needs clang++ and the LLVM tools (the flake's tests have them)")
class CrashMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="crash-test.")
        cls.lift = os.path.join(cls.dir, "lift")
        os.makedirs(cls.lift)
        src = os.path.join(cls.lift, "ppu_recomp_0.cpp")
        with open(src, "w") as f:
            f.write(CHUNK)
        cls.lib = os.path.join(cls.dir, "libport.so")
        cls.bare = os.path.join(cls.dir, "libbare.so")
        for out, extra in ((cls.lib, ["-gline-tables-only", f"-ffile-prefix-map={cls.lift}=lift"]), (cls.bare, [])):
            subprocess.run(["clang++", "-shared", "-fPIC", "-O0", *extra, "-o", out, src], check=True)
        cls.lines = {}                                           # line -> first address (llvm-objdump -l)
        dump = subprocess.run(["llvm-objdump", "-d", "-l", "--no-show-raw-insn", cls.lib], capture_output=True,
                              text=True, check=True).stdout
        line = None
        for text in dump.splitlines():
            m = re.match(r"^; .*ppu_recomp_0\.cpp:(\d+)", text)
            if m:
                line = int(m.group(1))
                continue
            m = re.match(r"^\s+([0-9a-f]+):", text)
            if m and line is not None:
                cls.lines.setdefault(line, int(m.group(1), 16))
                line = None

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def addr(self, marker):
        n = next(i for i, t in enumerate(CHUNK.splitlines(), 1) if marker in t)
        return self.lines[n]

    def test_block_and_instruction(self):
        target, start = self.addr("TARGET"), self.addr("START")
        rc, text = run(crash_map, "--lib", self.lib, "--lift", self.lift,
                       f"libport.so+0x{target:x}", f"/some/where/libport.so(+0x{start:x}) [0x7f0000001234]",
                       "/usr/lib/libc.so.6(+0x2a1b0) [0x7f00000aa1b0]")
        self.assertEqual(rc, 0, text)
        self.assertRegex(text, r"#0 func_00010000\(ppu_context\*\)\+0x[0-9a-f]+ -> guest function 0x00010000, block "
                               r"0x00010010 \(\+2 instructions, about 0x00010018; ppu_recomp_0.cpp:11\)")
        self.assertIn("-> guest function 0x00010100, block 0x00010100 (+0 instructions, about 0x00010100;", text)
        self.assertIn("#2 libc.so.6+0x2a1b0 (other module)", text)
        self.assertIn("CRASH MAP 3 frames, 2 in lifted code, 2 with a guest block", text)
        self.assertNotIn(self.dir, text)                         # no paths

    def test_function_only_without_line_tables_and_native_frames(self):
        out = os.path.join(self.dir, "map.json")
        with open(os.path.join(self.dir, "crash.txt"), "w") as f:
            f.write("Godot crashed\n[1] libbare.so(+0x%x) [0x7f]\n[2] some text\n" % self.native_offset())
            f.write("[3] libbare.so(+0x%x) [0x7f]\n" % self.func_offset("func_00010100"))
        rc, text = run(crash_map, "--lib", self.bare, "--lift", self.lift, "--log",
                       os.path.join(self.dir, "crash.txt"), "--json", out)
        self.assertEqual(rc, 0, text)
        self.assertIn("#0 native_helper(int)+0x", text)
        self.assertIn("(native)", text)
        self.assertRegex(text, r"#1 func_00010100\(ppu_context\*\)\+0x1 -> guest function 0x00010100\n")
        with open(out) as f:
            doc = json.load(f)
        self.assertEqual(doc["schema"], "loom.crash-map/1")
        self.assertEqual(doc["library"], "libbare.so")
        self.assertEqual([r["kind"] for r in doc["frames"]], ["native", "lifted"])

    def native_offset(self):
        return self.func_offset("native_helper") + 1

    def func_offset(self, name):
        nm = subprocess.run(["llvm-nm", "--defined-only", "--demangle", self.bare], capture_output=True, text=True,
                            check=True).stdout
        return next(int(l.split()[0], 16) for l in nm.splitlines() if l.split(" ", 2)[2].startswith(name)) + (
            0 if name == "native_helper" else 1)

    def test_usage(self):
        self.assertEqual(run(crash_map, "--lib", self.lib)[0], 2)               # no frames
        self.assertEqual(run(crash_map, "--lib", self.lib, "nothing here")[0], 2)
        rc, text = run(crash_map, "--lib", self.lib, "--nm", os.path.join(self.dir, "no-such-nm"), "0x10")
        self.assertEqual(rc, 2, text)


PERF_STACKS = """port 1201 100.000001:     250000 cycles:u:
\t    7f0000011234 func_00010000(ppu_context*)+0x14 (/opt/x/libport.so)
\t    7f0000012000 func_00020000(ppu_context*)+0x40 (/opt/x/libport.so)
\t    7f0000000100 main+0x10 (/opt/x/godot)

port 1201 100.000002:     250000 cycles:u:
\t    7f0000011238 func_00010000(ppu_context*)+0x18 (/opt/x/libport.so)
\t    7f0000012000 func_00020000(ppu_context*)+0x40 (/opt/x/libport.so)

port 1201 100.000003:     250000 cycles:u:
\t    7f0000013000 memcpy+0x20 (/usr/lib/libc.so.6)
\t    7f0000012004 func_00020000(ppu_context*)+0x44 (/opt/x/libport.so)

port 1201 100.000004:     250000 cycles:u:
\t    7f00000ffff0 [unknown] (/opt/x/libport.so)
"""
PERF_FLAT = """port 1201 [000] 100.000001:     250000 cycles:u:  7f0000011234 func_00010000+0x14 (/opt/x/libport.so)
port 1201 [000] 100.000002:     250000 cycles:u:  7f0000011238 func_00010000+0x18 (/opt/x/libport.so)
port 1201 [000] 100.000003:     250000 cycles:u:  7f0000013000 memcpy+0x20 (/usr/lib/libc.so.6)
"""
COLLAPSED = "main;func_00020000;func_00010000 6\nmain;func_00020000 2\nmain;memcpy 2\n"


class HotFuncs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="hot-test.")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def put(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_perf_with_stacks(self):
        out = os.path.join(self.dir, "a.json")
        rc, text = run(hot_funcs, "rank", self.put("s.txt", PERF_STACKS), "--frames", "2", "--hz", "1000",
                       "--json", out)
        self.assertEqual(rc, 0, text)
        with open(out) as f:
            doc = json.load(f)
        rows = {r["name"]: r for r in doc["functions"]}
        self.assertEqual(doc["samples"], 4)
        self.assertEqual(rows["func_00010000(ppu_context*)"]["self_share"], 50.0)
        self.assertEqual(rows["func_00010000(ppu_context*)"]["guest"], "0x00010000")
        self.assertEqual(rows["func_00020000(ppu_context*)"]["incl_share"], 75.0)
        self.assertEqual(rows["func_00010000(ppu_context*)"]["ms_per_frame"], 1.0)
        self.assertIn("[unknown] (libport.so)", rows)
        self.assertEqual(doc["lifted_share"], 50.0)
        self.assertEqual(rows["func_00020000(ppu_context*)"]["self"], 0)
        self.assertEqual(rows["main"]["incl_share"], 25.0)
        self.assertIn("HOT 4 samples, 5 functions, 50.0% in lifted code, 2 frames", text)
        self.assertNotIn("/opt/x", text)

    def test_flat_perf_and_collapsed_agree(self):
        rc, text = run(hot_funcs, "rank", self.put("flat.txt", PERF_FLAT), "--json", os.path.join(self.dir, "f.json"))
        self.assertEqual(rc, 0, text)
        self.assertIn("66.67    0.00     0.00     0.000  guest 0x00010000", text)
        rc, text = run(hot_funcs, "rank", self.put("c.txt", COLLAPSED), "--json", os.path.join(self.dir, "c.json"))
        self.assertEqual(rc, 0, text)
        with open(os.path.join(self.dir, "c.json")) as f:
            rows = {r["name"]: r for r in json.load(f)["functions"]}
        self.assertEqual(rows["func_00010000"]["self_share"], 60.0)
        self.assertEqual(rows["func_00020000"]["incl_share"], 80.0)

    def test_diff_and_its_gate(self):
        a, b = os.path.join(self.dir, "a.json"), os.path.join(self.dir, "b.json")
        run(hot_funcs, "rank", self.put("a.txt", COLLAPSED), "--json", a)
        slower = COLLAPSED.replace("main;memcpy 2", "main;memcpy 6")          # planted: memcpy's share rises
        run(hot_funcs, "rank", self.put("b.txt", slower), "--json", b)
        rc, text = run(hot_funcs, "diff", a, b)
        self.assertEqual(rc, 0, text)
        self.assertRegex(text, r"20\.00\s+42\.86\s+\+22\.86\s+memcpy \(native\)")
        rc, text = run(hot_funcs, "diff", a, b, "--max-rise", "10")
        self.assertEqual(rc, 1, text)
        self.assertIn("HOT DIFF FAIL 1 functions rose by more than 10.0 points", text)
        self.assertEqual(run(hot_funcs, "diff", a, a, "--max-rise", "0.1")[0], 0)

    def test_usage(self):
        self.assertEqual(run(hot_funcs, "rank", self.put("e.txt", "nothing\n"))[0], 2)
        self.assertEqual(run(hot_funcs, "rank", self.put("s.txt", COLLAPSED), "--frames", "0")[0], 2)
        self.assertEqual(run(hot_funcs, "diff", self.put("x.json", "{}"), self.put("y.json", "{}"))[0], 2)


if __name__ == "__main__":
    unittest.main()
