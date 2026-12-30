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

    AUDIT_LOGS = {"match": "executable words decoded: 80\nGAP targets (outside any functions.json entry): 8\n"
                           "MID-FUNC targets (split candidates, inside an entry but != start): 5\n",
                  "mismatch": "executable words decoded: 99999\nGAP targets (outside any functions.json entry): 8\n"
                              "MID-FUNC targets (split candidates, inside an entry but != start): 5\n",
                  "empty": ""}

    def status_cases(self, folder, *extra):
        """Run each audit log with a passing baseline; write NAME.json and cases.json (exit code and last line)."""
        os.makedirs(folder, exist_ok=True)
        ok = self.baseline(max={"gap fixup:direct": 1, "mid cross:missing": 1}, min={"lifted functions": 5})
        cases = []
        for name, text in self.AUDIT_LOGS.items():
            log = os.path.join(self.dir, name + ".log")
            with open(log, "w") as f:
                f.write(text)
            rc, out = self.run_tool("--baseline", ok, "--audit-log", log, "--json", os.path.join(folder, name + ".json"),
                                    *extra)
            cases.append({"name": name, "rc": rc, "last": out.splitlines()[-1], "out": out})
        with open(os.path.join(folder, "cases.json"), "w") as f:
            json.dump([{k: c[k] for k in ("name", "rc", "last")} for c in cases], f)
        return cases

    def test_audit_verdicts_agree(self):
        # An engineering review: with a passing baseline, mismatched totals exited 1 but printed LIFT-COVERAGE OK last
        # and saved an empty gate.failures (the status dock showed pass), and an empty audit log passed.
        folder = os.path.join(self.dir, "cases")
        want = {"match": (0, "LIFT-COVERAGE OK", []),
                "mismatch": (1, "LIFT-COVERAGE FAIL audit words: audit 99999, here 80",
                             ["audit words: audit 99999, here 80"]),
                "empty": (1, "LIFT-COVERAGE FAIL audit words: missing from the audit log (and 2 more)",
                          ["audit words: missing from the audit log", "audit gap: missing from the audit log",
                           "audit mid: missing from the audit log"])}
        for case in self.status_cases(folder):
            rc, last, failures = want[case["name"]]
            with open(os.path.join(folder, case["name"] + ".json")) as f:
                gate = json.load(f)["gate"]
            self.assertEqual((case["rc"], case["last"], gate["failures"]), (rc, last, failures), case["out"])
            self.assertEqual(case["rc"] == 0, case["last"] == "LIFT-COVERAGE OK")
            self.assertEqual(case["rc"] == 0, gate["failures"] == [])
        self.assertIn("AUDIT INCOMPLETE mid: the audit log has no mid total", case["out"])

    def test_audit_alone_gives_a_verdict(self):
        out_json = os.path.join(self.dir, "audit-only.json")
        for name, rc_want in (("match", 0), ("empty", 1)):
            log = os.path.join(self.dir, name + ".log")
            with open(log, "w") as f:
                f.write(self.AUDIT_LOGS[name])
            rc, out = self.run_tool("--audit-log", log, "--json", out_json)
            with open(out_json) as f:
                failures = json.load(f)["gate"]["failures"]
            self.assertEqual((rc, out.splitlines()[-1].split()[:2], len(failures)),
                             (rc_want, ["LIFT-COVERAGE", "OK" if rc_want == 0 else "FAIL"], 3 * rc_want), out)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, _ = self.run_tool("--audit-log", os.path.join(self.dir, "no-such.log"))
        self.assertEqual(rc, 2)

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
        # The no-label same-function branch (F3 to F3) stays intra, counted apart as unverified; nothing is unresolved.
        self.assertEqual((c["mid intra"], c["mid intra unverified"], c["unresolved"], c["mid unresolved"]), (1, 1, 0, 0))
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


A, B, C = 0x10000, 0x10020, 0x10050
OWN_FUNCS = [(A, 0x10020), (B, 0x10040), (C, 0x10070)]
OWN_END = 0x10080
BCTR = 0x4E800420
LABEL_30 = "loc_00010030:"
SWITCH = ("    switch ((uint32_t)ctx->ctr) { case 0x00010010u: goto loc_00010010; case 0x00010014u: goto loc_00010014;"
          " default: ps3_indirect_call(ctx); return; } return;")
STRICT = {"max": {"mid cross:missing": 0, "gap fixup:direct": 0}}


class LabelOwnershipTest(unittest.TestCase):
    """Who owns a label decides whether a branch to it is local. A is [0x10000, 0x10020), B [0x10020, 0x10040) and
    C [0x10050, 0x10070); A emits loc_00010030, which extends A through 0x10033 into B's listed range, so 0x10030 is a
    MID-FUNC target of B. Only starts are callable unless a case adds an entry."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="lift-coverage-owners.")
        self.tools = os.path.join(self.dir, "tools")
        write_fake_disasm(self.tools)
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.dir)
        sys.modules.pop("ppu_disasm", None)

    def run_case(self, branches=(), bodies=None, entries=(), words=None, baseline=None):
        """branches: [(src, dst, link)]. Returns (exit code, output, counts, lists {name: [addr]}, edges {src: row})."""
        self.n += 1
        case = os.path.join(self.dir, f"case{self.n}")
        w = dict(words or {})
        for src, dst, link in branches:
            w[src] = b_to(src, dst, link)
        text = b"".join(struct.pack(">I", w.get(a, 0)) for a in range(A, OWN_END, 4))
        os.makedirs(case)
        elf = os.path.join(case, "synth.elf")
        make_elf(elf, [(A, text, PF_R | PF_X)])
        funcs = os.path.join(case, "functions.json")
        with open(funcs, "w") as f:
            json.dump([{"start": hex(s), "end": hex(e)} for s, e in OWN_FUNCS], f)
        if bodies is None:
            bodies = {A: [LABEL_30, "    return;"], B: ["    return;"], C: ["    return;"]}
        bodies = dict(bodies)
        table = [(a, f"func_{a:08X}") for a in (A, B, C)]
        for a in entries:                            # a real wrapper: a table entry and a body
            table.append((a, f"func_{a:08X}"))
            bodies.setdefault(a, ["    func_00010020(ctx);"])
        recomp = os.path.join(case, "recomp")
        write_lift(recomp, table, bodies)
        lists = os.path.join(case, "lists")
        out_json = os.path.join(case, "coverage.json")
        argv = ["--elf", elf, "--functions", funcs, "--recomp-dir", recomp, "--code-end", hex(OWN_END),
                "--toc", hex(TOC), "--lifter-tools", self.tools, "--lists", lists, "--json", out_json]
        if baseline is not None:
            path = os.path.join(case, "baseline.json")
            with open(path, "w") as f:
                json.dump(dict({"schema": "loom.lift-baseline/1"}, **baseline), f)
            argv += ["--baseline", path]
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = lift_coverage.main(argv)
        with open(out_json) as f:
            doc = json.load(f)
        found = {}
        for name in os.listdir(lists):
            with open(os.path.join(lists, name)) as f:
                found[name[:-4]] = f.read()
        edges = {}
        for line in found.pop("edges", "").splitlines():
            row = line.split()
            edges[int(row[1], 16)] = row
        found = {k: [int(x, 16) for x in v.split()] for k, v in found.items()}
        self.assertEqual(doc.get("classifier"), "label-ownership/1")
        return rc, buf.getvalue(), doc["counts"], found, edges

    def test_row1_label_owned_by_the_source_is_local(self):
        rc, out, c, lists, edges = self.run_case([(0x10004, 0x10030, False)], baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual(lists.get("mid_intra"), [0x10030], out)
        self.assertEqual(edges[0x10004][4], "intra:label")
        self.assertEqual((c["mid cross:missing"], c["mid intra unverified"], c["unresolved"]), (0, 0, 0))

    def test_row2_tail_jump_without_a_label_is_missing_until_a_wrapper(self):
        rc, out, c, lists, edges = self.run_case([(0x10054, 0x10030, False)], baseline=STRICT)
        self.assertEqual(rc, 1, out)
        self.assertEqual(lists.get("mid_cross_missing"), [0x10030], out)
        self.assertEqual(edges[0x10054][4], "cross:missing")
        rc, out, c, lists, edges = self.run_case([(0x10054, 0x10030, False)], entries=[0x10030], baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual(lists.get("mid_cross_lifted"), [0x10030], out)

    def test_row3_every_edge_is_classified(self):
        rc, out, c, lists, edges = self.run_case([(0x10004, 0x10030, False), (0x10054, 0x10030, False)])
        self.assertEqual((c["mid"], lists.get("mid_cross_missing")), (1, [0x10030]), out)
        self.assertEqual((edges[0x10004][4], edges[0x10054][4]), ("intra:label", "cross:missing"))
        self.assertIn("intra:label 1", out)
        self.assertIn("cross:missing 1", out)

    def test_row4_overlapping_source_is_ambiguous(self):
        rc, out, c, lists, edges = self.run_case([(0x10024, 0x10030, False)], baseline=STRICT)
        self.assertEqual(rc, 1, out)
        self.assertEqual(lists.get("mid_unresolved"), [0x10030], out)
        self.assertEqual(edges[0x10024][4:], ["ambiguous:owner", "S=00010000,00010020", "L=00010000",
                                              "T=00010000,00010020"])
        self.assertEqual(c["unresolved"], 1)
        self.assertIn("GATE FAIL unresolved: 1 > max 0", out)          # implied by the mid cross:missing bound
        both = {A: [LABEL_30, "    return;"], B: [LABEL_30, "    return;"], C: ["    return;"]}
        rc, out, c, lists, edges = self.run_case([(0x10024, 0x10030, False)], bodies=both, baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual(lists.get("mid_intra"), [0x10030], out)
        self.assertEqual(edges[0x10024][4:6], ["intra:label", "S=00010000,00010020"])
        self.assertEqual(edges[0x10024][6], "L=00010000,00010020")       # the shared label stays visible
        self.assertEqual((c["labels"], c["labels shared"], c["unresolved"]), (1, 1, 0))

    def test_row5_without_the_extension_a_label_in_b_does_not_rescue_it(self):
        plain = {A: ["    return;"], B: ["    return;"], C: ["    return;"]}
        rc, out, c, lists, edges = self.run_case([(0x10004, 0x10030, False)], bodies=plain, baseline=STRICT)
        self.assertEqual((rc, lists.get("mid_cross_missing")), (1, [0x10030]), out)
        in_b = {A: ["    return;"], B: [LABEL_30, "    return;"], C: ["    return;"]}
        rc, out, c, lists, edges = self.run_case([(0x10004, 0x10030, False)], bodies=in_b, baseline=STRICT)
        self.assertEqual((rc, lists.get("mid_cross_missing")), (1, [0x10030]), out)
        self.assertEqual(edges[0x10004][4], "cross:missing")

    LABELLED_GAP = {A: [LABEL_30, "    return;"], B: ["loc_00010044:", "    return;"], C: ["    return;"]}

    def gap_label_counts(self, c):
        return tuple(c[k] for k in ("gap label cross:missing", "gap label unresolved", "gap label intra unverified"))

    def test_gap_label_from_unlifted_code_stays_lifted(self):
        # B emits loc_00010044 in the gap [0x10040, 0x10050); the only source is gap code outside every extent.
        rc, out, c, lists, edges = self.run_case([(0x1004C, 0x10044, False)], bodies=self.LABELLED_GAP,
                                                 baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual(lists.get("gap_lifted_label"), [0x10044], out)
        self.assertNotIn("gap_unreachable_dead-block", lists, out)
        self.assertEqual(edges[0x1004C][4], "gap-source")
        self.assertEqual(self.gap_label_counts(c), (0, 0, 0))

    def test_gap_label_from_another_body_stays_lifted_and_is_counted(self):
        rc, out, c, lists, edges = self.run_case([(0x10054, 0x10044, False)], bodies=self.LABELLED_GAP,
                                                 baseline=STRICT)
        self.assertEqual(rc, 0, out)                     # a new visible count, not implied by STRICT
        self.assertEqual(lists.get("gap_lifted_label"), [0x10044], out)
        self.assertNotIn("gap_fixup_direct", lists, out)
        self.assertEqual(lists.get("gap_label_cross_missing"), [0x10044], out)
        self.assertEqual(edges[0x10054][4:], ["cross:missing", "S=00010050", "L=00010020", "T=00010020"])
        self.assertEqual(self.gap_label_counts(c), (1, 0, 0))
        self.assertEqual(c["unresolved"], 0)
        self.assertIn("labelled GAP targets by their edges: cross:missing 1, unresolved 0, intra unverified 0", out)
        named = {"max": dict(STRICT["max"], **{"gap label cross:missing": 0})}
        rc, out, c, lists, edges = self.run_case([(0x10054, 0x10044, False)], bodies=self.LABELLED_GAP,
                                                 baseline=named)
        self.assertEqual(rc, 1, out)
        self.assertIn("GATE FAIL gap label cross:missing: 1 > max 0", out)

    def test_gap_label_from_its_own_body_is_unchanged(self):
        # 0x10034 is in B only (A's extension ends at 0x10033), and B emitted the label.
        rc, out, c, lists, edges = self.run_case([(0x10034, 0x10044, False)], bodies=self.LABELLED_GAP,
                                                 baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual(lists.get("gap_lifted_label"), [0x10044], out)
        self.assertEqual(edges[0x10034][4], "intra:label")
        self.assertEqual(self.gap_label_counts(c), (0, 0, 0))

    def test_row6_jump_table_cases(self):
        cases = {A: [SWITCH, "loc_00010010:", "    return;", "loc_00010014:", "    return;"], B: ["    return;"],
                 C: ["    return;"]}
        rc, out, c, lists, edges = self.run_case(bodies=cases, words={0x10008: BCTR}, baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual((c["branch targets"], c["mid"], c["gap"]), (0, 0, 0))      # no invented direct edges
        self.assertEqual((c["jump-table cases"], c["jump-table cases unlabelled"], c["indirect jumps unknown"]),
                         (2, 0, 0))
        cases[A] = [SWITCH, "loc_00010010:", "    return;"]                          # planted: one case label gone
        rc, out, c, lists, edges = self.run_case(bodies=cases, words={0x10008: BCTR}, baseline=STRICT)
        self.assertEqual(rc, 1, out)
        self.assertEqual(c["jump-table cases unlabelled"], 1)
        self.assertIn("GATE FAIL jump-table cases unlabelled: 1 > max 0", out)
        cases[A] = ["loc_00010010:", "    return;", "loc_00010014:", "    return;"]  # no case evidence at all
        rc, out, c, lists, edges = self.run_case(bodies=cases, words={0x10008: BCTR}, baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual((c["jump-table cases"], c["indirect jumps unknown"], c["branch targets"]), (0, 1, 0))
        self.assertIn("indirect jumps without case evidence (unknown): 1", out)

    def test_row7_a_call_needs_an_entry(self):
        rc, out, c, lists, edges = self.run_case([(0x10004, 0x10030, True)], baseline=STRICT)
        self.assertEqual(rc, 1, out)
        self.assertEqual(lists.get("mid_unresolved"), [0x10030], out)
        self.assertEqual(edges[0x10004][4], "call:unverified")
        rc, out, c, lists, edges = self.run_case([(0x10004, 0x10030, True)], entries=[0x10030], baseline=STRICT)
        self.assertEqual(rc, 0, out)
        self.assertEqual(lists.get("mid_cross_lifted"), [0x10030], out)

    def test_baseline_may_bound_the_new_counts(self):
        rc, out, c, lists, edges = self.run_case([(0x10024, 0x10030, False)],
                                                 baseline={"max": {"mid cross:missing": 0, "unresolved": 1}})
        self.assertEqual(rc, 0, out)
        self.assertIn("gate ok   unresolved: 1 <= max 1", out)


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

    def lift_and_gate(self, funcs, name, options=(), env=()):
        out = os.path.join(self.dir, name)
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(lift_coverage.CARRIED_TOOLS, "ppu_lifter.py"),
                            os.path.join(self.dir, "synth.bin"), "--raw", "--base", hex(synth_ppc.BASE), "--jobs",
                            "1", "--functions", funcs, "-o", out, *options], capture_output=True, text=True,
                           timeout=300, env={**os.environ, **dict(env)})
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

    def test_every_function_header_the_lifter_writes_is_counted(self):
        """An option that changes the header of a function changes no count: the code is the same."""
        funcs = os.path.join(self.dir, "synth.functions.json")
        with open(funcs) as f:
            loop = next(e["start"] for e in json.load(f) if e["name"] == "loop_count")      # the one with labels
        table = os.path.join(self.dir, "overrides.txt")
        with open(table, "w") as f:
            f.write(loop[2:] + "\n")
        rc, out, plain = self.lift_and_gate(funcs, "plain")
        self.assertEqual((rc, plain["lifted functions"], plain["labels"] > 1), (0, 8, True), out)
        for name, options, env in (("weak", ("--weak",), ()), ("prefix", ("--symbol-prefix", "demo_"), ()),
                                   ("restrict", (), (("KZ3_PPU_CTX_RESTRICT", "1"),)),
                                   ("override", ("--overrides", table), ()), ("longjmp", ("--longjmp", loop), ())):
            with self.subTest(option=name):
                rc, out, c = self.lift_and_gate(funcs, name, options, env)
                self.assertEqual(rc, 0, out)
                self.assertEqual({k: v for k, v in c.items() if v != plain[k]}, {}, out)

    def test_a_lift_without_a_known_header_is_refused(self):
        """Bodies in a form this tool doesn't read must not count as a clean lift of nothing."""
        out = os.path.join(self.dir, "other")
        write_lift(out, [(synth_ppc.BASE, "f")], {})
        with open(os.path.join(out, "ppu_recomp_000.cpp"), "w") as f:
            f.write("int64_t func_00010000(ppu_context* ctx) {\n    return 0;\n}\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), redirect_stdout(io.StringIO()):
            rc = lift_coverage.main(["--elf", self.elf, "--functions", os.path.join(self.dir, "synth.functions.json"),
                                     "--recomp-dir", out, "--code-end", hex(synth_ppc.BASE + len(self.code)), "--toc",
                                     "0x00090000"])
        self.assertEqual(rc, 2, err.getvalue())
        self.assertIn("no lifted function", err.getvalue())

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
    if sys.argv[1:2] == ["--status-cases"] and len(sys.argv) == 3:
        # For port_kit's status check: the audit cases' reports, exit codes and last lines, written to a folder.
        case = LiftCoverageTest("test_audit_verdicts_agree")
        case.setUp()
        try:
            for c in case.status_cases(sys.argv[2]):
                print(f"{c['name']}: exit {c['rc']}, {c['last']}")
        finally:
            case.tearDown()
    else:
        unittest.main()
