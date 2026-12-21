#!/usr/bin/env python3
"""Tests for lift_coverage.py on a synthetic image (no game data): one branch per class, a fake decoder,
lift output in the lifter's text shapes. The audit-mismatch and gate-failure cases are planted faults. RealLift runs
the carried lifter on synth_ppc.py and gates the result."""
import contextlib
import io
import json
import subprocess
import os
import shutil
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lift_coverage  # noqa: E402
import synth_ppc  # noqa: E402
from synth_elf import PF_R, PF_W, PF_X, b_to, make_elf, write_fake_disasm, write_lift  # noqa: E402

TOC = 0x00090000
CODE_END = 0x10100
DATA_WORD = 0xDEAD0001       # the fake decoder calls 0xDEADxxxx ".word"
LSWI = 0x7C0004AA            # opcode 31, XO 597


def build_image():
    w = {}

    def br(src, dst):
        w[src] = b_to(src, dst)
    # GAP targets
    br(0x10104, 0x20000)                  # data:out-of-text (source past the code end, target outside the text)
    w[0x100CC] = DATA_WORD
    br(0x100D0, 0x100E0)                  # data:source-is-data (next to a .word)
    br(0x10004, 0x100C0)                  # lifted:entry (a case function in the table)
    br(0x10008, 0x10030)                  # lifted:label (F1 extended past its listed end)
    br(0x10044, 0x10070)                  # fixup:direct (from F2, no entry, no label)
    br(0x100E8, 0x100F0)                  # fixup:pointer (from gap code; a descriptor names the target)
    w[0x100F8] = 0x48000000               # unreachable:b-self
    br(0x10064, 0x1006C)                  # unreachable:dead-block
    # MID-FUNC targets
    br(0x10084, 0x10090)                  # intra (F3 to F3)
    br(0x1000C, 0x10048)                  # cross:lifted (F1 into F2 at a table entry)
    br(0x10010, 0x10050)                  # cross:missing (F1 into F2, no entry)
    br(0x10108, 0x10094)                  # data (source past the code end)
    br(0x100E4, 0x10098)                  # gap-source (from gap code into F3)
    w[0x1009C] = LSWI                     # one string op inside F3
    text = b"".join(struct.pack(">I", w.get(a, 0)) for a in range(0x10000, 0x10140, 4))
    data = struct.pack(">IIII", 0x100F0, TOC, 0x10000, TOC)
    return text, data


FUNCS = [(0x10000, 0x10020), (0x10040, 0x10060), (0x10080, 0x100A0)]
TABLE = [(0x10000, "func_00010000"), (0x10040, "func_00010040"), (0x10080, "func_00010080"),
         (0x100C0, "func_000100C0"), (0x10048, "func_00010048")]
CHUNK = {
    0x10000: ["    ctx->lr = 0x00010008; func_00010040(ctx);", "loc_00010030:", "    return;"],
    0x10040: ["    return;"],
    0x10048: ["    func_00010040(ctx);"],
    0x10080: ["    /* TODO: .word 0x00010203 */;", "    /* TODO: vmx_x531 v0, v17, v2 */;",
              "    /* TODO: .word 0x00010203 */;", "    ctx->gpr[3] = 0;", "    /* TODO: op31_x1023 r27, r31, r31 */;",
              "    return;"],
    0x100C0: ["    return;"],
}


class LiftCoverageTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="lift-coverage-test.")
        text, data = build_image()
        self.elf = os.path.join(self.dir, "synth.elf")
        make_elf(self.elf, [(0x10000, text, PF_R | PF_X), (0x90000 - 0x10, data, PF_R | PF_W)])
        self.funcs = os.path.join(self.dir, "functions.json")
        with open(self.funcs, "w") as f:
            json.dump([{"start": hex(s), "end": hex(e)} for s, e in FUNCS], f)
        self.recomp = os.path.join(self.dir, "recomp")
        write_lift(self.recomp, TABLE, CHUNK)
        self.tools = os.path.join(self.dir, "tools")
        write_fake_disasm(self.tools)
        self.lists = os.path.join(self.dir, "lists")

    def tearDown(self):
        shutil.rmtree(self.dir)
        sys.modules.pop("ppu_disasm", None)

    def run_tool(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = lift_coverage.main(["--elf", self.elf, "--functions", self.funcs, "--recomp-dir", self.recomp,
                                     "--code-end", hex(CODE_END), "--toc", hex(TOC), "--lifter-tools", self.tools,
                                     "--lists", self.lists] + list(extra))
        return rc, buf.getvalue()

    def listed(self, name):
        p = os.path.join(self.lists, name + ".txt")
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [int(x, 16) for x in f.read().split()]

    def test_every_class(self):
        rc, out = self.run_tool()
        self.assertEqual(rc, 0, out)
        want = {"gap_data_out-of-text": [0x20000], "gap_data_source-is-data": [0x100E0],
                "gap_lifted_entry": [0x100C0], "gap_lifted_label": [0x10030], "gap_fixup_direct": [0x10070],
                "gap_fixup_pointer": [0x100F0], "gap_unreachable_b-self": [0x100F8],
                "gap_unreachable_dead-block": [0x1006C], "mid_intra": [0x10090], "mid_cross_lifted": [0x10048],
                "mid_cross_missing": [0x10050], "mid_data": [0x10094], "mid_gap-source": [0x10098]}
        for name, addrs in want.items():
            self.assertEqual(self.listed(name), addrs, name + "\n" + out)
        self.assertIn("GAP targets: 8", out)
        self.assertIn("MID-FUNC targets: 5", out)
        self.assertIn("data-in-text vmx_x531", out)
        self.assertIn("code op31_x1023", out)
        self.assertIn("(lswi, stswi, lswx, stswx): 1", out)

    def test_audit_cross_check(self):
        log = os.path.join(self.dir, "lift_audit.log")
        with open(log, "w") as f:
            f.write("executable words decoded: 80\nGAP targets (outside any functions.json entry): 8\n"
                    "MID-FUNC targets (split candidates, inside an entry but != start): 5\n")
        rc, out = self.run_tool("--audit-log", log)
        self.assertEqual(rc, 0, out)
        with open(log, "w") as f:                                   # planted fault: the audit saw another lift
            f.write("executable words decoded: 80\nGAP targets (outside any functions.json entry): 9\n")
        rc, out = self.run_tool("--audit-log", log)
        self.assertEqual(rc, 1, out)
        self.assertIn("AUDIT MISMATCH gap", out)

    def baseline(self, **sides):
        path = os.path.join(self.dir, "baseline.json")
        with open(path, "w") as f:
            json.dump(dict({"schema": "loom.lift-baseline/1"}, **sides), f)
        return path

    def test_json_counts(self):
        out_json = os.path.join(self.dir, "coverage.json")
        rc, out = self.run_tool("--json", out_json)
        self.assertEqual(rc, 0, out)
        with open(out_json) as f:
            doc = json.load(f)
        self.assertEqual(doc["schema"], "loom.lift-coverage/1")
        c = doc["counts"]
        self.assertEqual((c["gap"], c["mid"], c["gap fixup:direct"], c["mid cross:missing"]), (8, 5, 1, 1))
        self.assertEqual((c["markers code"], c["markers data-in-text"], c["string ops"]), (1, 1, 1))
        self.assertEqual((c["table entries"], c["lifted functions"]), (5, 5))
        self.assertNotIn("gate", doc)                     # no baseline, no gate result

    def test_gate(self):
        ok = self.baseline(max={"gap fixup:direct": 1, "mid cross:missing": 2}, min={"lifted functions": 5})
        rc, out = self.run_tool("--baseline", ok)
        self.assertEqual(rc, 0, out)
        self.assertIn("LIFT-COVERAGE OK", out)
        self.assertIn("better than the baseline: lower it", out)
        bad = self.baseline(max={"gap fixup:direct": 0}, min={"lifted functions": 6})   # planted: a stricter title
        rc, out = self.run_tool("--baseline", bad)
        self.assertEqual(rc, 1, out)
        self.assertIn("GATE FAIL gap fixup:direct: 1 > max 0", out)
        self.assertIn("GATE FAIL lifted functions: 5 < min 6", out)
        self.assertIn("LIFT-COVERAGE FAIL", out)
        out_json = os.path.join(self.dir, "gated.json")
        rc, out = self.run_tool("--baseline", bad, "--json", out_json)
        with open(out_json) as f:
            gate = json.load(f)["gate"]                   # the status dock reads the gate from here
        self.assertEqual(gate["failures"], ["gap fixup:direct: 1 > max 0", "lifted functions: 5 < min 6"])
        ok = self.baseline(max={"gap fixup:direct": 1, "mid cross:missing": 2}, min={"lifted functions": 5})
        rc, out = self.run_tool("--baseline", ok, "--json", out_json)
        with open(out_json) as f:
            self.assertEqual(json.load(f)["gate"], {"failures": []})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, _ = self.run_tool("--baseline", self.baseline(max={"gap fixups": 0}))
        self.assertEqual(rc, 2)
        self.assertIn("unknown count", err.getvalue())

    def test_table_in_the_last_chunk(self):
        # Without --chunks the lifter writes the table into its last chunk; the result must not change.
        with open(os.path.join(self.recomp, "ppu_recomp_table.cpp")) as f:
            table = f.read()
        os.remove(os.path.join(self.recomp, "ppu_recomp_table.cpp"))
        with open(os.path.join(self.recomp, "ppu_recomp_000.cpp"), "a") as f:
            f.write("/* Function table */\n" + table.split("\n", 1)[1])
        rc, out = self.run_tool()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.listed("gap_lifted_entry"), [0x100C0])
        self.assertEqual(self.listed("mid_cross_lifted"), [0x10048])

    def test_missing_lift_is_a_usage_error(self):
        shutil.rmtree(self.recomp)
        os.makedirs(self.recomp)
        rc, _ = self.run_tool()
        self.assertEqual(rc, 2)


class RealLift(unittest.TestCase):
    """The carried lifter on synth_ppc.py, wrapped in an ELF: the clean program passes a strict gate, and the same
    program lifted without one function in its list (a planted fault) fails it."""

    BASELINE = {"schema": "loom.lift-baseline/1",
                "max": {"gap fixup:direct": 0, "gap fixup:pointer": 0, "mid cross:missing": 0, "markers code": 0},
                "min": {"lifted functions": 8, "table entries": 8}}

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="lift-coverage-real.")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(synth_ppc.main([self.dir]), 0)
        with open(os.path.join(self.dir, "synth.bin"), "rb") as f:
            self.code = f.read()
        self.elf = os.path.join(self.dir, "synth.elf")
        make_elf(self.elf, [(synth_ppc.BASE, self.code, PF_R | PF_X)])
        self.base = os.path.join(self.dir, "baseline.json")
        with open(self.base, "w") as f:
            json.dump(self.BASELINE, f)

    def tearDown(self):
        shutil.rmtree(self.dir)
        sys.modules.pop("ppu_disasm", None)

    def lift_and_gate(self, funcs, name):
        out = os.path.join(self.dir, name)
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(lift_coverage.CARRIED_TOOLS, "ppu_lifter.py"),
                            os.path.join(self.dir, "synth.bin"), "--raw", "--base", hex(synth_ppc.BASE), "--jobs",
                            "1", "--functions", funcs, "-o", out], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out_json = out + ".json"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = lift_coverage.main(["--elf", self.elf, "--functions", funcs, "--recomp-dir", out, "--code-end",
                                     hex(synth_ppc.BASE + len(self.code)), "--toc", "0x00090000", "--json", out_json,
                                     "--baseline", self.base])
        with open(out_json) as f:
            return rc, buf.getvalue(), json.load(f)["counts"]

    def test_clean_program_passes_a_strict_gate(self):
        rc, out, c = self.lift_and_gate(os.path.join(self.dir, "synth.functions.json"), "clean")
        self.assertEqual(rc, 0, out)
        self.assertIn("LIFT-COVERAGE OK", out)
        self.assertEqual((c["gap"], c["executable words"]), (0, len(self.code) // 4), out)

    def test_a_function_missing_from_the_list_fails_it(self):
        with open(os.path.join(self.dir, "synth.functions.json")) as f:
            funcs = [e for e in json.load(f) if e["name"] != "leaf_sum"]
        dropped = os.path.join(self.dir, "dropped.json")
        with open(dropped, "w") as f:
            json.dump(funcs, f)
        rc, out, c = self.lift_and_gate(dropped, "dropped")
        self.assertEqual(rc, 1, out)
        self.assertIn("GATE FAIL gap fixup:direct: 1 > max 0", out)
        self.assertIn("GATE FAIL lifted functions: 7 < min 8", out)

if __name__ == "__main__":
    unittest.main()
