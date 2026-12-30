#!/usr/bin/env python3
"""Tests for dropped_calls.py: a synthetic executable with an import table (no game data), lifted by the carried lifter.
Each fault is planted in what the lifter is given (its stub list, its function list) or in a copy of its output."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.join(HERE, "ps3recomp", "tools"))     # ppu_loader, for the mock
import dropped_calls  # noqa: E402
import synth_ppc as ppc  # noqa: E402
from synth_elf import PF_R, PF_W, PF_X, import_data, make_elf  # noqa: E402

DATA = 0x40000
FAR = 0x30000                # outside every segment: what a data word read as a branch would name
NIDS = {"one": 0x11111111, "two": 0x22222222, "tail": 0x33333333, "cond": 0x44444444}
LIBRARIES = (("libdemo", ("one", "two")), ("libother", ("tail", "cond")))


def program():
    """The program: calls to two imports, a tail call to a third, a conditional branch to a fourth and one call far
    outside; then the four import stubs. Returns the code, the function list, the stub addresses and the code end."""
    p = ppc.Program()

    def calls(p):
        p.emit(ppc.mfspr(0, ppc.LR), ppc.std(0, 16, 1), ppc.stdu(1, -112, 1), ppc.addi(3, 0, 0))
        p.branch("one", link=True)
        p.branch("two", link=True)
        p.branch("two", link=True)
        p.emit(ppc.addi(1, 1, 112), ppc.ld(0, 16, 1), ppc.mtspr(ppc.LR, 0), ppc.BLR)

    def tails(p):
        p.emit(ppc.cmpwi(0, 3, 0))
        p.bc(12, 2, "cond")
        p.branch("tail")

    def far(p):
        p.emit(ppc.mfspr(0, ppc.LR), ppc.std(0, 16, 1), ppc.stdu(1, -112, 1))
        p.branch("far", link=True)
        p.emit(ppc.addi(1, 1, 112), ppc.ld(0, 16, 1), ppc.mtspr(ppc.LR, 0), ppc.BLR)

    for name, body in (("calls", calls), ("tails", tails), ("far_call", far)):
        p.function(name, body)
    code_end = p.here()
    stubs = {}
    for name in NIDS:
        stubs[name] = p.here()
        p.label(name)
        p.emit(ppc.addi(12, 0, 0), ppc.addis(12, 12, DATA >> 16), ppc.lwz(12, 0x7F0, 12), ppc.std(2, 40, 1),
               ppc.lwz(0, 0, 12), ppc.lwz(2, 4, 12), ppc.mtctr(0), ppc.BCTR)
    p.labels["far"] = FAR
    code, funcs = p.assemble()
    return code, funcs, stubs, code_end


class DroppedCalls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="dropped-calls-test.")
        cls.addClassCleanup(shutil.rmtree, cls.dir)
        cls.code, cls.funcs, cls.stubs, cls.code_end = program()
        table = import_data(DATA, [(lib, [(NIDS[n], cls.stubs[n]) for n in names]) for lib, names in LIBRARIES])
        cls.elf = os.path.join(cls.dir, "synth.elf")
        make_elf(cls.elf, [(ppc.BASE, cls.code, PF_R | PF_X), (DATA, table, PF_R | PF_W)], prx_param=DATA)
        cls.lifts = {}

    def path(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def lift(self, *left_out, window=True, wrong=None, options=(), env=()):
        """The program lifted without the named imports in its stub list, once per variant. window: the code ends
        before the stubs; else they lie inside it and in the function list. options, env: more for the lifter."""
        key = (left_out, window, wrong, options, env)
        if key in self.lifts:
            return self.lifts[key]
        name = f"lift{len(self.lifts)}"
        stubs = [{"library": "x", "nid": hex(NIDS[wrong if wrong and n == "one" else n]), "stub": hex(a)}
                 for n, a in self.stubs.items() if n not in left_out]
        funcs = list(self.funcs)
        if not window:
            funcs += [{"name": n, "start": hex(a), "end": hex(a + 0x20)} for n, a in self.stubs.items()]
        out = os.path.join(self.dir, name)
        argv = [sys.executable, "-I", "-B", os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py"), self.elf,
                "--jobs", "1", "--functions", self.path(name + ".functions.json", json.dumps(funcs)), "--hle-stubs",
                self.path(name + ".stubs.json", json.dumps(stubs)), "-o", out]
        if window:
            argv += ["--code-end", hex(self.code_end)]
        r = subprocess.run(argv + list(options), capture_output=True, text=True, timeout=300,
                           env={**os.environ, **dict(env)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.lifts[key] = out
        return out

    def check(self, lift, allow=None, elf=None):
        argv = ["--elf", elf or self.elf, "--recomp-dir", lift]
        if allow is not None:
            argv += ["--allow", self.path("allow.txt", allow)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = dropped_calls.main(argv)
        return rc, out.getvalue()

    FAR_ROW = f"# reviewed\n0x{FAR:08X} a data word read as a branch\n"

    def test_a_full_stub_list_passes(self):
        rc, out = self.check(self.lift(), self.FAR_ROW)
        self.assertEqual(rc, 0, out)
        self.assertIn("DROPPED-CALLS OK imports=4 dispatched=4 dropped=1 bl=1 b=0 bc=0 allowed=1 gaps=0", out)

    def test_a_missing_stub_is_named(self):
        """The must-fail control: one import left out of the stub list, called twice."""
        rc, out = self.check(self.lift("two"), self.FAR_ROW)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"GAP 0x{self.stubs['two']:08X} import libdemo NID 0x22222222: no dispatch; dropped bl 2 in "
                      f"func_{ppc.BASE:08X}", out)
        self.assertIn("DROPPED-CALLS FAIL imports=4 dispatched=3 dropped=3 bl=3 b=0 bc=0 allowed=1 gaps=1", out)
        self.assertNotIn("0x11111111", out)

    def test_a_dropped_tail_call_and_conditional_branch_count(self):
        rc, out = self.check(self.lift("tail", "cond"), self.FAR_ROW)
        self.assertEqual(rc, 1, out)
        self.assertIn("import libother NID 0x33333333: no dispatch; dropped b 1 in", out)
        self.assertIn("import libother NID 0x44444444: no dispatch; dropped bc 1 in", out)
        self.assertIn("dropped=3 bl=1 b=1 bc=1 allowed=1 gaps=2", out)

    def test_a_missing_stub_inside_the_code_window_is_named(self):
        """Nothing is dropped there: the lifter lifts the stub's own code, a call through a table nobody fills."""
        rc, out = self.check(self.lift("two", window=False), self.FAR_ROW)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"GAP 0x{self.stubs['two']:08X} import libdemo NID 0x22222222: its own code was lifted, not a "
                      "dispatch\n", out)
        self.assertIn("dispatched=3 dropped=1 ", out)

    def test_every_function_header_the_lifter_writes_is_read(self):
        """Each option changes the header; the gap must still name the function that lost the call."""
        calls = f"func_{ppc.BASE:08X}"
        table = self.path("overrides.txt", f"{ppc.BASE:08X}\n")
        for name, kwargs, function in (
                ("weak", {"options": ("--weak",)}, calls),
                ("restrict", {"env": (("KZ3_PPU_CTX_RESTRICT", "1"),)}, calls),
                ("prefix", {"options": ("--symbol-prefix", "demo_")}, "demo_" + calls),
                ("override", {"options": ("--overrides", table)}, calls + "__lifted"),
                ("longjmp", {"options": ("--longjmp", hex(ppc.BASE))}, calls + "__ljbody"),
                ("all", {"options": ("--weak", "--symbol-prefix", "demo_", "--overrides", table),
                         "env": (("KZ3_PPU_CTX_RESTRICT", "1"),)}, f"demo_{calls}__lifted")):
            with self.subTest(option=name):
                rc, out = self.check(self.lift("two", **kwargs), self.FAR_ROW)
                self.assertEqual(rc, 1, out)
                self.assertIn(f"NID 0x22222222: no dispatch; dropped bl 2 in {function}\n", out)
                self.assertIn("imports=4 dispatched=3 dropped=3 bl=3 b=0 bc=0 allowed=1 gaps=1", out)
                self.assertEqual(self.check(self.lift(**kwargs), self.FAR_ROW)[0], 0)

    def test_a_stub_listed_with_another_nid_is_named(self):
        rc, out = self.check(self.lift(wrong="two"), self.FAR_ROW)
        self.assertEqual(rc, 1, out)
        self.assertIn("import libdemo NID 0x11111111: dispatches NID 0x22222222\n", out)

    def test_another_dropped_call_needs_a_row(self):
        rc, out = self.check(self.lift())
        self.assertEqual(rc, 1, out)
        self.assertIn(f"GAP 0x{FAR:08X} not an import: dropped bl 1 in func_", out)
        rc, out = self.check(self.lift(), self.FAR_ROW)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"allowed 0x{FAR:08X}: dropped bl 1 in func_", out)
        self.assertIn(": a data word read as a branch\n", out)

    def test_a_row_can_not_allow_an_import(self):
        row = f"0x{self.stubs['two']:08X} never called\n"
        rc, out = self.check(self.lift("two"), self.FAR_ROW + row)
        self.assertEqual(rc, 1, out)
        self.assertIn("NID 0x22222222: no dispatch", out)
        self.assertIn(f"BAD ROW 0x{self.stubs['two']:08X}: an import can't be allowed; add it to --hle-stubs", out)

    def test_a_row_nothing_uses_fails(self):
        rc, out = self.check(self.lift(), self.FAR_ROW + "0x00050000 gone\n")
        self.assertEqual(rc, 1, out)
        self.assertIn("BAD ROW 0x00050000: nothing drops this address any more; remove the row", out)
        self.assertIn("gaps=0", out)

    def test_bad_allow_lists_are_refused(self):
        for text, why in (("0x00030000\n", "no reason"), ("30000 why\n", "not 0x and 8 hex digits"),
                          (self.FAR_ROW + "0x00030000 again\n", "given twice")):
            with self.subTest(why=why):
                rc, out = self.check(self.lift(), text)
                self.assertEqual(rc, 2, out)
                self.assertIn(why, out)

    def test_a_marker_in_other_words_is_refused(self):
        """A lifter that words its marker differently must not make the check blind."""
        copy = os.path.join(self.dir, "reworded")
        shutil.copytree(self.lift("two"), copy)
        for name in os.listdir(copy):
            path = os.path.join(copy, name)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace("/* bl -> non-code 0x", "/* call -> non-code 0x"))
        rc, out = self.check(copy, self.FAR_ROW)
        self.assertEqual(rc, 2, out)
        self.assertIn("a dropped-branch marker this check doesn't know", out)

    def test_a_marker_outside_a_known_function_is_refused(self):
        """Before any header, or after a function's end: never counted for the function above it."""
        marker = "        /* bl -> non-code 0x00030000 */;\n"
        body = "void func_00010000(ppu_context* ctx) {\n}\n"
        for name, text in (("before", marker + body), ("between", body + "int other(void) {\n" + marker + "}\n")):
            with self.subTest(where=name):
                os.mkdir(os.path.join(self.dir, name))
                self.path(f"{name}/ppu_recomp_000.cpp", text)
                rc, out = self.check(os.path.join(self.dir, name))
                self.assertEqual(rc, 2, out)
                self.assertIn("a dropped-branch marker this check doesn't know", out)

    def test_any_failure_to_read_is_exit_2(self):
        """Exit 1 means a gap, so a reader that breaks in a way nobody thought of must not end in a traceback."""
        for error in (AttributeError("x"), KeyError("x"), OverflowError("x"), MemoryError(), RecursionError("x")):
            with self.subTest(error=type(error).__name__), mock.patch("ppu_loader.parse_imports", side_effect=error):
                rc, out = self.check(self.lift())
                self.assertEqual(rc, 2, out)
                self.assertIn(f"{self.elf}: {type(error).__name__}", out)
        for name, rows in (("stub", [{"library": "x", "nid": "0x1", "stub": "zz"}] * 4),
                           ("key", [{"library": "x"}] * 4), ("row", [None] * 4)):
            with self.subTest(bad=name), mock.patch("ppu_loader.parse_imports", return_value=rows):
                rc, out = self.check(self.lift())
                self.assertEqual(rc, 2, out)
                self.assertIn(self.elf + ": ", out)

        def uncountable(elf):
            elf.imports = [None]
            return []
        with self.subTest(bad="declared count"), mock.patch("ppu_loader.parse_imports", side_effect=uncountable):
            rc, out = self.check(self.lift())
            self.assertEqual(rc, 2, out)
            self.assertIn(f"{self.elf}: AttributeError", out)
        with self.subTest(bad="no loader"), mock.patch.dict(sys.modules, {"ppu_loader": None}):
            rc, out = self.check(self.lift())
            self.assertEqual(rc, 2, out)
            self.assertIn("ppu_loader", out)
        with self.subTest(bad="lift"), mock.patch("dropped_calls.read_lift", side_effect=RecursionError("x")):
            rc, out = self.check(self.lift())
            self.assertEqual(rc, 2, out)
            self.assertIn("RecursionError", out)
        closed = os.path.join(self.dir, "closed")
        os.makedirs(os.path.join(closed, "ppu_recomp_000.cpp"))      # a folder where a file should be
        rc, out = self.check(closed)
        self.assertEqual(rc, 2, out)
        self.assertIn("ppu_recomp_000.cpp", out)

    def test_the_synthetic_elf_refuses_a_header_outside_it(self):
        with self.assertRaisesRegex(ValueError, "outside every segment"):
            make_elf(os.path.join(self.dir, "stray.elf"), [(ppc.BASE, self.code, PF_R | PF_X)], prx_param=DATA)

    def test_inputs_that_prove_nothing_are_refused(self):
        bare = os.path.join(self.dir, "bare.elf")
        make_elf(bare, [(ppc.BASE, self.code, PF_R | PF_X)])
        short = os.path.join(self.dir, "short.elf")
        table = import_data(DATA, [("libdemo", [(NIDS["one"], self.stubs["one"])])])
        make_elf(short, [(ppc.BASE, self.code, PF_R | PF_X), (DATA, table[:-12], PF_R | PF_W)], prx_param=DATA)
        empty = os.path.join(self.dir, "empty")
        os.mkdir(empty)
        cut = os.path.join(self.dir, "cut")
        os.mkdir(cut)
        self.path("cut/ppu_recomp_000.cpp", "// nothing lifted\n")
        for kwargs, why in ((dict(lift=self.lift(), elf=bare), "no import table"),
                            (dict(lift=self.lift(), elf=short), "declares 1 function(s), 0 could be read"),
                            (dict(lift=empty), "no ppu_recomp_NNN.cpp"),
                            (dict(lift=cut), "no lifted function"),
                            (dict(lift=self.lift(), elf=os.path.join(self.dir, "none.elf")), "none.elf")):
            with self.subTest(why=why):
                rc, out = self.check(**kwargs)
                self.assertEqual(rc, 2, out)
                self.assertIn(why, out)


if __name__ == "__main__":
    unittest.main()
