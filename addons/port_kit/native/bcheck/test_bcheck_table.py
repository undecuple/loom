"""Tests for bcheck_table.py: the loom.behaviour-checks/1 validator, its compiled loom.bcheck-rows/1 form and the
harness function table it writes. Synthetic tables only."""
import contextlib
import io
import json
import os
import tempfile
import unittest

import bcheck_table

NATIVE = "ab" * 32


def table(**over):
    t = {"schema": "loom.behaviour-checks/1", "ctx_layout": "loom.ppu-ctx/1",
         "rows": [{"addr": "0x00010040", "name": "leaf", "class": "gameplay", "exit": "abi", "returns": ["r3"],
                   "native_sha256": NATIVE},
                  {"addr": "0x00010080", "name": "mix", "class": "presentation", "exit": "abi",
                   "presentation_reason": "only the mixer's output buffer reads f1",
                   "tolerance": [{"where": "f1", "as": "f64", "ulps": 2, "why": "rounding"}], "native_sha256": NATIVE}],
         "signatures": {"sys:100": {"args": ["r3", "r4", "r5"], "results": ["r3"],
                                    "in": [{"ptr": "r4", "len": "r5"}], "out": [{"ptr": "r3", "len": 16}]},
                        "fn:0x00010100": {"args": ["r3"], "results": ["r3"]}}}
    t.update(over)
    return t


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = bcheck_table.main(argv)
    return rc, out.getvalue() + err.getvalue()


class Validate(unittest.TestCase):
    def refused(self, t, what):
        with self.assertRaises(bcheck_table.TableError) as e:
            bcheck_table.validate(t)
        self.assertIn(what, str(e.exception))

    def test_good_table(self):
        rows, sigs = bcheck_table.validate(table())
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(sigs), ["fn:0x00010100", "sys:100"])

    def test_tolerance_on_gameplay_row(self):
        t = table()
        t["rows"][1]["class"] = "gameplay"
        self.refused(t, "tolerance")

    def test_presentation_row_needs_a_reason(self):
        t = table()
        del t["rows"][1]["presentation_reason"]
        self.refused(t, "presentation_reason")
        t["rows"][1]["presentation_reason"] = "  "
        self.refused(t, "presentation_reason")

    def test_reason_only_on_presentation(self):
        t = table()
        t["rows"][0]["presentation_reason"] = "x"
        self.refused(t, "presentation_reason")

    def test_duplicate_row(self):
        t = table()
        t["rows"].append(dict(t["rows"][0]))
        self.refused(t, "duplicate row 0x00010040")

    def test_duplicate_signature_key_in_the_json(self):
        text = json.dumps(table()).replace('"fn:0x00010100"', '"sys:100"')
        with self.assertRaises(bcheck_table.TableError) as e:
            bcheck_table.loads(text)
        self.assertIn("duplicate key sys:100", str(e.exception))

    def test_unknown_class_policy_and_key(self):
        for key, value, what in (("class", "audio", "class"), ("exit", "loose", "exit"), ("colour", 1, "unknown key"),
                                 ("write_set", "some", "write_set"), ("stack_slack", -1, "stack_slack"),
                                 ("native_sha256", "xyz", "native_sha256"), ("returns", ["r9"], "returns")):
            t = table()
            t["rows"][0][key] = value
            self.refused(t, what)

    def test_later_step_keys_are_refused(self):
        for key in ("capture", "quality", "opaque", "may_write"):
            t = table()
            t["rows"][0][key] = True
            self.refused(t, f"{key} is a key of a later step")

    def test_live_is_not_built_yet(self):
        t = table()
        t["rows"][0]["exit"] = "live"
        self.refused(t, "live")

    def test_custom_needs_fields(self):
        t = table()
        t["rows"][0]["exit"] = "custom"
        self.refused(t, "custom")
        t["rows"][0]["custom"] = ["r3", "r31", "cr2", "fpscr"]
        bcheck_table.validate(t)
        t["rows"][0]["custom"] = ["r3", "q7"]
        self.refused(t, "custom")

    def test_signature_forms(self):
        for key, sig, what in (("sys:x", {}, "signature key"), ("nid:0x1234", {}, "signature key"),
                               ("sys:5", {"args": ["r40"]}, "args"),
                               ("sys:5", {"in": [{"ptr": "r4"}]}, "in"),
                               ("sys:5", {"walker": "desc"}, "walker"),
                               ("sys:5", {"opaque": True}, "opaque"),
                               ("sys:5", {"exhaustive": "yes"}, "exhaustive")):
            t = table()
            t["signatures"][key] = sig
            self.refused(t, what)

    def test_tolerance_forms(self):
        for tol, what in (({"where": "f1", "as": "f64"}, "ulps"), ({"where": "r3", "as": "f64", "ulps": 1}, "where"),
                          ({"where": "f1", "as": "f16", "ulps": 1}, "as"),
                          ({"where": "f1", "as": "f64", "ulps": 1, "abs": 0.5}, "unknown key")):
            t = table()
            t["rows"][1]["tolerance"] = [tol]
            self.refused(t, what)

    def test_schema(self):
        self.refused(table(schema="loom.behaviour-checks/2"), "schema")
        self.refused(table(ctx_layout="other"), "ctx_layout")


class Compile(unittest.TestCase):
    def test_lines(self):
        lines = bcheck_table.compile_rows(*bcheck_table.validate(table()))
        self.assertEqual(lines[0], "loom.bcheck-rows/1")
        self.assertIn("row addr=0x00010040 class=gameplay exit=abi slack=4096 writeset=final fpscr_status=0 vscr_sat=0 "
                      f"native={NATIVE} returns=r3 custom=-", lines)
        self.assertIn("tol addr=0x00010080 where=f1 as=f64 ulps=2", lines)
        self.assertIn("sig key=sys:100 args=r3,r4,r5 results=r3 in=r4:r5 out=r3:16 exhaustive=0 kind=-", lines)
        self.assertIn("sig key=fn:0x00010100 args=r3 results=r3 in=- out=- exhaustive=0 kind=host", lines)
        for line in lines:
            for word in line.split(" ")[1:]:
                self.assertRegex(word, r"^[a-z_]+=\S+$")

    def test_native_auto(self):
        t = table()
        t["rows"][0]["native_sha256"] = "auto"
        with self.assertRaises(bcheck_table.TableError):
            bcheck_table.validate(t)
        lines = bcheck_table.compile_rows(*bcheck_table.validate(t, native="cd" * 32))
        self.assertTrue(any("native=" + "cd" * 32 in line for line in lines))
        # the CLI: `check` accepts the "auto" row, `compile` without --native refuses it
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "t.json")
            with open(src, "w") as f:
                json.dump(t, f)
            self.assertEqual(run(["check", src])[0], 0)
            rc, out = run(["compile", src, "-o", os.path.join(d, "rows.txt")])
            self.assertEqual(rc, 2)
            self.assertIn("TABLE FAIL bcheck.table", out)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            src, rows = os.path.join(d, "t.json"), os.path.join(d, "rows.txt")
            with open(src, "w") as f:
                json.dump(table(), f)
            rc, out = run(["compile", src, "-o", rows])
            self.assertEqual(rc, 0, out)
            self.assertIn("TABLE PASS rows=2 signatures=2", out)
            with open(rows) as f:
                self.assertEqual(f.readline().strip(), "loom.bcheck-rows/1")
            bad = table()
            bad["rows"][1]["class"] = "gameplay"
            with open(src, "w") as f:
                json.dump(bad, f)
            rc, out = run(["compile", src, "-o", rows])
            self.assertEqual(rc, 2)
            self.assertIn("TABLE FAIL bcheck.table", out)
            rc, out = run(["nonsense"])
            self.assertEqual(rc, 2)


class Harness(unittest.TestCase):
    def test_function_table(self):
        funcs = [{"name": "leaf", "start": "0x10040", "end": "0x10050"},
                 {"name": "mix", "start": "0x10080", "end": "0x10090"},
                 {"name": "helper", "start": "0x100c0", "end": "0x100d0"},
                 {"name": "host_fn", "start": "0x10100", "end": "0x10104"}]
        cpp, names = bcheck_table.harness_sources(funcs, *bcheck_table.validate(table()))
        self.assertIn("void func_00010040(ppu_context* ctx) { pkbc::bound_call(0x00010040u, ctx); }", cpp)
        self.assertIn("{0x00010040u, (void*)func_00010040, pkbc::FN_LIFTED, (pkbc::Body)func_00010040__lifted, "
                      "(pkbc::Body)twin_leaf}", cpp)
        self.assertIn("{0x000100C0u, (void*)func_000100C0, pkbc::FN_LIFTED, (pkbc::Body)func_000100C0, nullptr}", cpp)
        self.assertIn("{0x00010100u, (void*)func_00010100, pkbc::FN_HOST, nullptr, nullptr}", cpp)
        self.assertIn("#define BC_A_leaf 0x00010040u", names)
        self.assertIn("#define BC_F_helper func_000100C0", names)
        self.assertIn("#define BC_L_leaf func_00010040__lifted", names)
        self.assertNotIn("BC_L_helper", names)
        # the switch set the result names, and the harness's main
        self.assertIn('extern "C" const char* const pkbc_lift_switches = PKBC_SWITCHES;', cpp)
        self.assertIn("int main(int argc, char** argv) { return pkbc::gate_main(argc, argv); }", cpp)

    def test_row_without_function(self):
        with self.assertRaises(bcheck_table.TableError):
            bcheck_table.harness_sources([], *bcheck_table.validate(table()))


if __name__ == "__main__":
    unittest.main()
