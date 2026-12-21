"""Tests for lift_diff.py on synthetic lift outputs (no game code)."""
import contextlib
import io
import json
import os
import re
import tempfile
import unittest

import lift_diff

HEADER = '#include "ppu_recomp.h"\n#define DRAIN(c) do { if (g) { g(c); } } while (0)\n'


def fn(addr, body, prefix="", comment=""):
    return f"{comment}void {prefix}func_{addr:08X}(ppu_context* ctx) {{\n{body}}}\n\n"


A = fn(0x10000, "    ctx->gpr[3] = 1;\n    if (ctx->gpr[4]) { return; }\n")
B = fn(0x10040, '    const char* s = "{ not a brace";  /* } nor this */\n    char c = \'}\';\n    // }\n    return;\n')
C = fn(0x10080, "    ps3_hle_call(0x11111111u, ctx); return;  /* import stub */\n")
TABLE = "const func_entry function_table[] = {\n    { 0x10000ULL, func_00010000, \"func_00010000\" },\n};\n"


class LiftDiff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.path.join(self.tmp.name, "old")
        self.new = os.path.join(self.tmp.name, "new")

    def tearDown(self):
        self.tmp.cleanup()

    def tree(self, root, files):
        os.makedirs(root, exist_ok=True)
        for name, text in files.items():
            with open(os.path.join(root, name), "w") as f:
                f.write(text)

    def run_diff(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = lift_diff.main([self.old, self.new, *extra])
        return rc, out.getvalue()

    def test_split_units_skips_comments_strings_and_macros(self):
        units = lift_diff.split_units(HEADER + A + B + C + TABLE, re.compile(lift_diff.DEFAULT_NAME))
        self.assertEqual([u[0] for u in units], ["func_00010000", "func_00010040", "func_00010080"])

    def test_identical_lifts(self):
        files = {"ppu_recomp_0.cpp": HEADER + A + B, "ppu_recomp_1.cpp": HEADER + C + TABLE}
        self.tree(self.old, files)
        self.tree(self.new, files)
        rc, out = self.run_diff("--expect-same")
        self.assertEqual(rc, 0, out)
        self.assertIn("functions_old=3 functions_new=3 changed=0 added=0 removed=0 same=3", out)
        self.assertIn("LIFTDIFF SAME", out)

    def test_moving_a_function_between_chunks_is_not_a_change(self):
        self.tree(self.old, {"a.cpp": HEADER + A + B, "b.cpp": HEADER + C})
        self.tree(self.new, {"a.cpp": HEADER + A, "b.cpp": HEADER + B + C})
        rc, out = self.run_diff()
        self.assertIn("changed=0 added=0 removed=0 same=3", out)

    def test_changed_added_removed(self):
        self.tree(self.old, {"a.cpp": HEADER + A + B + C})
        a2 = A.replace("gpr[3] = 1", "gpr[3] = 2")
        d = fn(0x100C0, "    return;\n")
        self.tree(self.new, {"a.cpp": HEADER + a2 + B + d})
        diffs = os.path.join(self.tmp.name, "diffs")
        rc, out = self.run_diff("--diff-dir", diffs, "--json", os.path.join(self.tmp.name, "r.json"), "--expect-same")
        self.assertEqual(rc, 1)
        self.assertIn("changed=1 added=1 removed=1 same=1", out)
        self.assertIn("changed_lines=2", out)
        self.assertIn("LIFTDIFF DIFFERENT", out)
        with open(os.path.join(diffs, "function-func_00010000.diff")) as f:
            text = f.read()
        self.assertIn("-    ctx->gpr[3] = 1;", text)
        self.assertIn("+    ctx->gpr[3] = 2;", text)
        with open(os.path.join(self.tmp.name, "r.json")) as f:
            report = json.load(f)
        self.assertEqual(report["schema"], "loom.lift-diff/1")
        self.assertEqual(sorted(u["change"] for u in report["units"]), ["added", "changed", "removed"])

    def test_comment_only_changes(self):
        self.tree(self.old, {"a.cpp": HEADER + A})
        self.tree(self.new, {"a.cpp": HEADER + A.replace("return; }", "return; /* new note */ }")})
        self.assertIn("changed=1", self.run_diff()[1])
        rc, out = self.run_diff("--ignore-comments", "--expect-same")
        self.assertEqual(rc, 0, out)

    def test_outside_text_is_compared_per_file(self):
        self.tree(self.old, {"a.cpp": HEADER + A + TABLE})
        self.tree(self.new, {"a.cpp": HEADER + A + TABLE.replace("0x10000ULL", "0x10004ULL")})
        rc, out = self.run_diff("--expect-same")
        self.assertEqual(rc, 1)
        self.assertIn("outside_changed=1", out)
        self.assertIn("changed=0", out)

    def test_prefix_and_duplicate_names(self):
        self.tree(self.old, {"a.cpp": HEADER + fn(0x10000, "    return;\n", prefix="kz_") * 2})
        self.tree(self.new, {"a.cpp": HEADER + fn(0x10000, "    return;\n", prefix="kz_") * 2})
        rc, out = self.run_diff("--expect-same")
        self.assertEqual(rc, 0, out)
        self.assertIn("functions_old=2", out)

    def test_macro_before_a_brace_is_fast(self):
        # A regression: in a generated header, a macro such as "#define LD(i) _mm_loadu_si128(...)" before a brace
        # made the function-head pattern's "[qualifiers]" part split the long word every possible way (exponential).
        import time
        text = HEADER + "#define VR_LD(i) " + "a" * 40 + "((const void*)&vr[i])\nstruct big {\n    int x;\n};\n" + A
        start = time.monotonic()
        units = lift_diff.split_units(text, re.compile(lift_diff.DEFAULT_NAME))
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertEqual([u[0] for u in units], ["func_00010000"])

    def test_bad_inputs_exit_2(self):
        self.tree(self.old, {"a.cpp": HEADER + A})
        self.tree(self.new, {"a.cpp": HEADER + A + "void func_1(void) {\n"})
        self.assertEqual(self.run_diff()[0], 2)
        self.tree(self.new, {"notes.txt": "x"})
        os.remove(os.path.join(self.new, "a.cpp"))
        self.assertEqual(self.run_diff()[0], 2)
        self.assertEqual(lift_diff.main([self.old, os.path.join(self.tmp.name, "nowhere")]), 2)


if __name__ == "__main__":
    unittest.main()
