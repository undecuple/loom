"""Tests for elf_imports.py and import_status.py on synthetic executables and registries (no game data)."""
import contextlib
import io
import json
import os
import struct
import tempfile
import unittest

import elf_imports
import import_status

BASE = 0x10000


def make_elf(modules, *, magic=0x1B434CEC, machine=21, nid_shift=0, entry_size=0x2C, prx=True):
    """modules: [(name, [nid, ...], num_var)]. One PT_LOAD maps the whole file at BASE."""
    data = bytearray(0x1000)
    data[0:4] = b"\x7fELF"
    data[4], data[5], data[6] = 2, 2, 1
    struct.pack_into(">HHIQQ", data, 16, 2, machine, 1, BASE + 0x100, 64)
    struct.pack_into(">HHH", data, 54, 56, 2 if prx else 1, 0)
    struct.pack_into(">IIQQQQQQ", data, 64, 1, 7, 0, BASE, BASE, len(data), len(data), 0x10000)
    if prx:
        struct.pack_into(">IIQQQQQQ", data, 120, 0x60000002, 4, 0x100, BASE + 0x100, BASE + 0x100, 0x20, 0x20, 4)
    stub_start = BASE + 0x200
    struct.pack_into(">IIIIIIII", data, 0x100, 0x20, magic, 1, 0, 0, 0, stub_start,
                     stub_start + entry_size * len(modules))
    name_at, nid_at = 0x400, 0x600
    for i, (name, nids, num_var) in enumerate(modules):
        e = 0x200 + entry_size * i
        data[e] = entry_size
        struct.pack_into(">HHHHH", data, e + 2, 1, 0, len(nids), num_var, 0)
        data[name_at:name_at + len(name)] = name.encode()
        struct.pack_into(">III", data, e + 0x10, BASE + name_at, BASE + nid_at + nid_shift, BASE + 0x900)
        for j, nid in enumerate(nids):
            struct.pack_into(">I", data, nid_at + 4 * j, nid)
        name_at += len(name) + 1
        nid_at += 4 * len(nids)
    return bytes(data)


MODULES = [("sysPrxForUser", [0x11111111, 0x22222222], 0), ("cellFs", [0x33333333], 0)]


def registry(imports=(), syscalls=(), title="demo"):
    return {"schema": "loom.import-registry/1", "title": title,
            "imports": [{"nid": n, "module": m, "name": f"f{n[-2:]}", "status": s} for n, m, s in imports],
            "syscalls": [{"number": n, "name": f"sys{n}", "status": s} for n, s in syscalls]}


FULL = registry([("0x11111111", "sysPrxForUser", "native"), ("0x22222222", "sysPrxForUser", "reviewed-stub"),
                 ("0x33333333", "cellFs", "native"), ("0x44444444", "cellFs", "native")],
                [(141, "native"), (402, "reviewed-stub")])


class ElfImports(unittest.TestCase):
    def test_reads_modules_and_nids_in_order(self):
        t = elf_imports.read_imports(make_elf(MODULES))
        self.assertEqual([m["name"] for m in t["modules"]], ["sysPrxForUser", "cellFs"])
        self.assertEqual([(i["module"], i["nid"]) for i in t["imports"]],
                         [("sysPrxForUser", "0x11111111"), ("sysPrxForUser", "0x22222222"), ("cellFs", "0x33333333")])
        self.assertNotIn("stub", json.dumps(t))  # no addresses in the output

    def test_refusals(self):
        cases = {"encrypted": b"SCE\0" + make_elf(MODULES)[4:], "not elf": b"nope" * 20,
                 "machine": make_elf(MODULES, machine=3), "magic": make_elf(MODULES, magic=1),
                 "nids outside": make_elf(MODULES, nid_shift=0x10000), "entry size": make_elf(MODULES, entry_size=8)}
        for what, data in cases.items():
            with self.subTest(what=what), self.assertRaises(elf_imports.ElfError):
                elf_imports.read_imports(data)

    def test_no_prx_param_is_an_empty_table(self):
        t = elf_imports.read_imports(make_elf(MODULES, prx=False))
        self.assertEqual((t["modules"], t["imports"]), ([], []))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            elf, out = os.path.join(d, "EBOOT.ELF"), os.path.join(d, "elf.json")
            with open(elf, "wb") as f:
                f.write(make_elf(MODULES))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(elf_imports.main([elf, "--out", out]), 0)
            with open(out) as f:
                self.assertEqual(len(json.load(f)["imports"]), 3)
            with open(elf, "wb") as f:
                f.write(b"SCE\0" + b"\0" * 100)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(elf_imports.main([elf]), 1)


class ImportStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.elf = self.put("EBOOT.ELF", make_elf(MODULES))

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, content):
        path = os.path.join(self.d, name)
        mode = "wb" if isinstance(content, bytes) else "w"
        with open(path, mode) as f:
            f.write(content if isinstance(content, (bytes, str)) else json.dumps(content))
        return path

    def run_status(self, reg, *extra, elf=None):
        argv = ["--registry", self.put("registry.json", reg), "--elf", elf or self.elf, *extra]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = import_status.main(argv)
        return rc, out.getvalue()

    def test_full_coverage_passes(self):
        rc, out = self.run_status(FULL)
        self.assertEqual(rc, 0, out)
        self.assertIn("imports=3 native=2 reviewed_stub=1 missing=0", out)
        self.assertIn("unused_rows=1", out)
        self.assertTrue(out.rstrip().endswith("IMPORTS PASS"))

    def test_imports_file_input(self):
        table = elf_imports.read_imports(make_elf(MODULES))
        argv = ["--registry", self.put("registry.json", FULL), "--imports", self.put("elf.json", table), "--quiet"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(import_status.main(argv), 0)

    def test_missing_import_fails(self):
        reg = registry([("0x11111111", "sysPrxForUser", "native"), ("0x33333333", "cellFs", "native")])
        rc, out = self.run_status(reg)
        self.assertEqual(rc, 1)
        self.assertIn("sysPrxForUser 0x22222222: missing", out)
        self.assertIn("missing=1", out)

    def test_variable_imports_fail(self):
        rc, out = self.run_status(FULL, elf=self.put("var.ELF", make_elf([("cellFs", [0x33333333], 2)])))
        self.assertEqual(rc, 1)
        self.assertIn("2 variable", out)

    def test_registry_errors_fail(self):
        dup = registry([("0x11111111", "a", "native"), ("0x11111111", "b", "native"),
                        ("0x22222222", "a", "native"), ("0x33333333", "c", "native")])
        rc, out = self.run_status(dup)
        self.assertEqual(rc, 1)
        self.assertIn("given twice", out)
        bad = registry([("0x11111111", "a", "native"), ("0x22222222", "a", "stub"), ("0x33333333", "c", "native")])
        rc, out = self.run_status(bad)
        self.assertEqual(rc, 1)
        self.assertIn("status 'stub'", out)

    def test_syscalls(self):
        used = self.put("syscalls.json", {"schema": "loom.syscalls-used/1", "syscalls": [141, 402, 141]})
        rc, out = self.run_status(FULL, "--syscalls", used)
        self.assertEqual(rc, 0, out)
        self.assertIn("syscalls=2 syscall_native=1 syscall_reviewed_stub=1 syscall_missing=0", out)
        used = self.put("syscalls.json", {"schema": "loom.syscalls-used/1", "syscalls": [141, 988]})
        rc, out = self.run_status(FULL, "--syscalls", used)
        self.assertEqual(rc, 1)
        self.assertIn("syscall 988: missing", out)

    def test_first_fatal(self):
        fatal = self.put("fatal.txt", "Godot started\nERROR: something else\n"
                                      "FATAL import-unresolved: cellFs 0x33333333 called with no row\n"
                                      "FATAL syscall-unimplemented: 988\n")
        rc, out = self.run_status(FULL, "--fatal", fatal)
        self.assertEqual(rc, 0, out)
        self.assertIn("FIRST FATAL import-unresolved: FATAL import-unresolved: cellFs 0x33333333", out)
        self.assertIn("0x33333333 native        f33  <- in the first fatal", out)
        rc, out = self.run_status(FULL, "--fatal", self.put("clean.txt", "booking x, Godot status 0\n"))
        self.assertIn("FIRST FATAL none", out)

    def marked(self, text, *extra):
        rc, out = self.run_status(FULL, "--fatal", self.put("fatal.txt", text), *extra)
        return rc, out, [line.split()[2] for line in out.splitlines() if line.endswith("<- in the first fatal")]

    RUNTIME = ("[port] FATAL import-unresolved on guest thread 'main': unresolved import: NID 0x{nid} has no "
               "implementation (12 registered). Guest registers: lr=0x{lr} ctr=0x00000000 r1=0xD0001F00.\n")

    def test_fatal_address_is_not_an_nid(self):
        # The registers on the line hold 0x22222222, another import's NID: only the named NID is marked.
        rc, out, ids = self.marked(self.RUNTIME.format(nid="33333333", lr="22222222"))
        self.assertEqual(ids, ["0x33333333"], out)
        self.assertNotIn("FIRST FATAL unparsed", out)

    def test_fatal_order_wins_over_table_order(self):
        # The table lists 0x11111111 first; the first fatal line names 0x33333333 and carries 0x11111111 as an
        # address, and a later fatal line names 0x11111111.
        text = (self.RUNTIME.format(nid="33333333", lr="11111111")
                + self.RUNTIME.format(nid="11111111", lr="00010000"))
        rc, out, ids = self.marked(text)
        self.assertEqual(ids, ["0x33333333"], out)

    def test_unimplemented_syscall_is_marked(self):
        used = self.put("syscalls.json", {"schema": "loom.syscalls-used/1", "syscalls": [141, 402]})
        text = ("[port] FATAL syscall-unimplemented on guest thread 'main': unimplemented lv2 syscall 402 (9 "
                "registered); nothing answers CELL_OK by default Guest registers: lr=0x00000141 r3=0x0000018D.\n")
        rc, out, ids = self.marked(text, "--syscalls", used)
        self.assertEqual(ids, ["402"], out)
        rc, out, ids = self.marked("FATAL syscall-unimplemented: 141\n", "--syscalls", used)    # the older form
        self.assertEqual(ids, ["141"], out)

    def test_ambiguous_fatal_is_refused(self):
        text = "[port] FATAL import-unresolved: NID 0x11111111 then NID 0x33333333\n"
        rc, out, ids = self.marked(text)
        self.assertEqual(ids, [], out)
        self.assertIn("FIRST FATAL unparsed: 2 different values where the line names an NID", out)
        # A load-time report listing every missing NID has no single typed field either.
        load = "[port] FATAL import-unresolved while loading the ELF: cellFs (2 of 9 missing): 0x33333333 0x44444444\n"
        rc, out, ids = self.marked(load)
        self.assertEqual(ids, [], out)
        self.assertIn("FIRST FATAL unparsed: no typed field with an NID after import-unresolved", out)
        out_json = os.path.join(self.d, "status.json")
        self.marked(text, "--json", out_json)
        with open(out_json) as f:
            fatal = json.load(f)["fatal"]
        self.assertEqual((fatal["nids"], fatal["kind"]), ([], "import-unresolved"))
        self.assertTrue(fatal["unparsed"].startswith("2 different values"))

    def test_older_fatal_forms_still_parse(self):
        for text in ("FATAL import-unresolved: cellFs 0x33333333 called with no row\n",
                     "import-unresolved cellFoo 0x33333333\n", "import-unresolved: 0x33333333\n"):
            rc, out, ids = self.marked(text)
            self.assertEqual(ids, ["0x33333333"], (text, out))

    def test_bad_inputs_exit_2(self):
        self.assertEqual(self.run_status({"schema": "other"})[0], 2)
        self.assertEqual(self.run_status(registry([("1234", "a", "native")]))[0], 2)
        self.assertEqual(self.run_status(FULL, elf=self.put("bad.ELF", b"SCE\0" + b"\0" * 80))[0], 2)

    def test_json_report(self):
        out = os.path.join(self.d, "status.json")
        rc, _ = self.run_status(FULL, "--json", out, "--quiet")
        self.assertEqual(rc, 0)
        with open(out) as f:
            data = json.load(f)
        self.assertEqual(data["schema"], "loom.import-status/1")
        self.assertEqual(data["counts"]["reviewed_stub"], 1)


if __name__ == "__main__":
    unittest.main()
