"""spu_carve on a synthetic executable (synth.py): what it finds, what it writes, and every refusal."""
import contextlib
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import spu_carve  # noqa: E402
import synth  # noqa: E402


class Carve(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.exe = self.write("exe.elf", synth.build())
        self.titles = self.write("titles.json", synth.TITLES)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, blob):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(blob if isinstance(blob, bytes) else json.dumps(blob).encode())
        return path

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = spu_carve.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def carve(self, layout=None, exe=None, out="out"):
        lay = self.write("layout.json", layout or synth.layout())
        dest = os.path.join(self.dir, out)
        return (*self.run_tool("carve", "--layout", lay, "--elf", exe or self.exe, "--out", dest,
                               "--titles", self.titles), dest)

    def index(self, dest):
        with open(os.path.join(dest, "index.json")) as f:
            return json.load(f)

    # ------------------------------------------------------------------------------------------ finding
    def test_propose_lists_every_image_in_file_order(self):
        lay = self.write("layout.json", synth.layout())
        rc, out, _ = self.run_tool("propose", "--layout", lay, "--elf", self.exe)
        self.assertEqual(rc, 0)
        rows = json.loads(out)["images"]
        self.assertEqual([(r["key"], r["kind"]) for r in rows],
                         [(30, "spu_elf"), (31, "spu_elf"), (32, "spu_elf"), (200, "job_wrapped"),
                          (201, "job"), (202, "job"), (203, "job")])
        self.assertEqual(rows[4]["va"], hex(synth.va(synth.JOB_A)))

    def test_carve_writes_images_index_and_consts(self):
        rc, out, err, dest = self.carve()
        self.assertEqual(rc, 0, err)
        self.assertIn("8 images (3 job, 1 job_wrapped, 1 pm, 3 spu_elf), 1 const blobs", out)
        idx = self.index(dest)
        by_key = {e["key"]: e for e in idx["images"]}
        self.assertEqual(sorted(by_key), [2, 30, 31, 32, 200, 201, 202, 203])
        exe = synth.build()
        sizes = {201: (0x100, "footprint"), 202: (0x200, "next_header"), 203: (synth.DATA_END - synth.JOB_C,
                 "segment_end"), 200: (synth.PAYLOAD_SIZE, "wrapper_load"), 2: (synth.PM_SIZE, "ea_size_pair")}
        for key, (size, rule) in sizes.items():
            self.assertEqual((by_key[key]["size"], by_key[key]["size_rule"]), (size, rule), key)
        for key, e in by_key.items():
            off = int(e["file_offset"], 16)
            with open(os.path.join(dest, e["file"]), "rb") as f:
                blob = f.read()
            self.assertEqual(blob, exe[off:off + e["size"]], key)
            self.assertEqual(e["sha256"], hashlib.sha256(blob).hexdigest())
            self.assertEqual(e["key32"], (0x20 << 24) | key)
            self.assertEqual(e["key_hex"], f"20:{key:06x}")
        self.assertEqual(by_key[201]["entry_ls"], "0x4010")
        self.assertEqual(by_key[203]["ls_base"], "0x4000")       # base word 0 loads at 0x4000 by default
        self.assertEqual(by_key[203]["extra_bases"], ["0x8000"])
        self.assertEqual(by_key[200]["entry_ls"], "0x4080")
        self.assertEqual((by_key[200]["wrapper"], by_key[32]["payload"]), (32, 200))
        self.assertEqual(by_key[2]["code_buffer_slot"], "0x1f00")
        self.assertEqual(by_key[31]["sections"], 0)
        self.assertEqual([s["exec"] for s in by_key[31]["segments"]], [True, True])
        self.assertEqual(by_key[201]["links"], [{"ptr_va": hex(synth.va(synth.PAIR + 8)),
                                                  "size_va": hex(synth.va(synth.PAIR + 12)), "what": "Job.A slot"}])
        with open(os.path.join(dest, "consts", "demo.a.table.bin"), "rb") as f:
            blob = f.read()
        a = synth.JOB_A
        self.assertEqual(blob, exe[a + 0x30:a + 0x40] + exe[a + 0x80:a + 0x88])
        self.assertEqual(idx["executable_sha256"], hashlib.sha256(exe).hexdigest())

    def test_spu_elf_size_covers_the_section_table_and_every_segment(self):
        rc, _, err, dest = self.carve()
        self.assertEqual(rc, 0, err)
        elf = synth.spu_elf(0x0, [(0x100, 0x0, 0x80, True)], sections=2, note=synth.ELF1_NOTE)
        e = {i["key"]: i for i in self.index(dest)["images"]}[30]
        self.assertEqual((e["size"], e["size_rule"]), (len(elf), "elf_extent"))
        # The trailing PT_NOTE ends after the section table: a PT_LOAD-only rule would cut its bytes off.
        no_note = synth.spu_elf(0x0, [(0x100, 0x0, 0x80, True)], sections=2)
        self.assertGreater(len(elf), len(no_note))
        with open(os.path.join(dest, e["file"]), "rb") as f:
            self.assertEqual(f.read()[-synth.ELF1_NOTE:], synth.filler(synth.ELF1_NOTE, 11))

    def test_policy_module_ids_reach_the_index(self):
        lay = synth.layout()
        lay["pm"][0]["xref"] = "pm-old-7"
        rc, _, err, dest = self.carve(lay)
        self.assertEqual(rc, 0, err)
        pm = {i["key"]: i for i in self.index(dest)["images"]}[2]
        self.assertEqual((pm["frozen_id"], pm["xref"]), (2, "pm-old-7"))

    def test_carve_is_repeatable(self):
        self.assertEqual(self.carve(out="one")[0], 0)
        self.assertEqual(self.carve(out="two")[0], 0)
        blobs = []
        for d in ("one", "two"):
            with open(os.path.join(self.dir, d, "index.json"), "rb") as f:
                blobs.append(f.read())
        self.assertEqual(blobs[0], blobs[1])

    def test_ignored_hit_and_layout_ls_base(self):
        lay = synth.layout()
        lay["images"] = [r for r in lay["images"] if r["key"] != 203]
        lay["ignore"] = [{"va": hex(synth.va(synth.JOB_C)), "why": "unused"}]
        lay["expect"]["job"] = 2
        for r in lay["images"]:
            if r["key"] == 202:
                r["ls_base"] = "0x8000"
        rc, _, err, dest = self.carve(lay)
        self.assertEqual(rc, 0, err)
        e = {i["key"]: i for i in self.index(dest)["images"]}
        self.assertNotIn(203, e)
        self.assertEqual((e[202]["ls_base"], e[202]["entry_ls"]), ("0x8000", "0x8020"))

    # ------------------------------------------------------------------------------------------ refusals
    def refused(self, layout=None, exe=None, expect=""):
        rc, _, err, dest = self.carve(layout, exe)
        self.assertEqual(rc, 1, err)
        self.assertIn(expect, err)
        self.assertFalse(os.path.exists(dest), "nothing is written when refused")
        return err

    def test_refuses_a_hit_the_layout_does_not_name(self):
        lay = synth.layout()
        lay["images"] = [r for r in lay["images"] if r["key"] != 202]
        lay["expect"]["job"] = 2
        self.refused(lay, expect=f"job at {hex(synth.va(synth.JOB_B))} is not in the layout")

    def test_refuses_a_row_that_is_not_found(self):
        lay = synth.layout()
        lay["images"].append({"key": 204, "frozen_id": 204, "kind": "job", "va": hex(synth.va(synth.JOB_B + 0x10)),
                              "name": "ghost"})
        self.refused(lay, expect="key 20:0000cc (ghost)")

    def test_refuses_a_count_mismatch(self):
        lay = synth.layout()
        lay["expect"]["spu_elf"] = 4
        self.refused(lay, expect="expected 4 spu_elf images, found 3")

    def test_refuses_a_broken_link(self):
        self.refused(exe=self.write("bad.elf", synth.build(link_target=synth.va(synth.JOB_B))),
                     expect="not key 20:0000c9's")

    def test_refuses_an_entry_outside_the_image(self):
        self.refused(exe=self.write("bad.elf", synth.build(job_a_entry=0x100)), expect="key 20:0000c9: entry 0x4100")

    def test_refuses_consts_outside_the_image(self):
        lay = synth.layout()
        lay["consts"][0]["pieces"].append({"ls": "0x40F8", "size": 16})
        self.refused(lay, expect="consts demo.a.table: LS 0x40f8")

    def test_refuses_a_layout_size_past_the_segment(self):
        lay = synth.layout()
        for r in lay["images"]:
            if r["key"] == 203:
                r["size"] = hex(0x2000)
        self.refused(lay, expect="key 20:0000cb: the layout's size 0x2000 runs past its segment")

    def test_refuses_a_size_that_runs_over_other_images(self):
        # planted, as in a real title: an SPU ELF's size override (0x1100 + 0xf10) runs over the next ELF, a wrapper,
        # its payload and 16 bytes of the policy module
        lay = synth.layout()
        lay["images"][0]["size"] = hex(0xF10)
        err = self.refused(lay, expect="keys 20:00001e (task.a) and 20:000002 (policy) overlap by 0x10 bytes")
        for other in ("20:00001f (task.b)", "20:000020 (wrapper.w)", "20:0000c8 (Job.W)"):
            self.assertIn(f"keys 20:00001e (task.a) and {other} overlap", err)
        self.assertNotIn("20:000020 (wrapper.w) and 20:0000c8 (Job.W)", err)    # a payload inside its own wrapper
        lay = synth.layout()                                                     # planted: a payload past its wrapper
        lay["images"][3]["size"] = hex(0x100 + 8)
        self.refused(lay, expect="keys 20:000020 (wrapper.w) and 20:0000c8 (Job.W) overlap by 0x100 bytes")

    def test_refuses_a_pm_pair_outside_the_executable(self):
        exe = bytearray(synth.build())
        struct.pack_into(">I", exe, synth.PAIR, 0x900000)
        self.refused(exe=self.write("bad.elf", bytes(exe)), expect="pm[0]: 0x900000")

    def test_reports_every_problem_at_once(self):
        lay = synth.layout()
        lay["expect"]["spu_elf"] = 4
        lay["consts"][0]["pieces"].append({"ls": "0x40F8", "size": 16})
        err = self.refused(lay)
        self.assertEqual(err.count("refused:"), 2)

    # ------------------------------------------------------------------------------------------ ids and titles
    def test_refuses_a_missing_or_moved_frozen_id(self):
        lay = synth.layout()
        del lay["images"][4]["frozen_id"]
        self.refused(lay, expect="key 20:0000c9: no frozen_id")
        lay = synth.layout()
        lay["images"][4]["frozen_id"] = 205
        self.refused(lay, expect="key 20:0000c9: frozen_id 205 differs")
        lay = synth.layout()
        del lay["pm"][0]["frozen_id"]
        self.refused(lay, expect="key 20:000002: the policy module's frozen_id")

    def test_refuses_an_id_given_twice(self):
        lay = synth.layout()
        lay["images"][5]["key"] = lay["images"][5]["frozen_id"] = 201
        self.refused(lay, expect="key 20:0000c9 is given to two images")

    def test_propose_keeps_frozen_ids_and_numbers_new_hits_after_them(self):
        lay = synth.layout()
        lay["images"] = [r for r in lay["images"] if r["key"] != 202]      # job B is new to this layout
        for r in lay["images"]:
            if r["key"] == 203:
                r["key"] = r["frozen_id"] = 260                            # an id frozen out of file order
        path = self.write("layout.json", lay)
        rc, out, _ = self.run_tool("propose", "--layout", path, "--elf", self.exe)
        self.assertEqual(rc, 0)
        rows = {r["va"]: r for r in json.loads(out)["images"]}
        self.assertEqual(rows[hex(synth.va(synth.JOB_C))]["frozen_id"], 260)
        self.assertEqual(rows[hex(synth.va(synth.JOB_A))]["frozen_id"], 201)
        self.assertEqual((rows[hex(synth.va(synth.JOB_B))]["frozen_id"], rows[hex(synth.va(synth.JOB_B))]["new"]),
                         (202, True))   # 200 and 201 are taken

    def test_title_tags_come_from_the_shared_table(self):
        self.assertEqual(self.carve(synth.layout(title="nosuch"))[0], 2)
        self.assertEqual(self.carve(synth.layout(title_tag=7))[0], 2)
        bad = dict(synth.TITLES, titles={"demo": 0x12})
        self.titles = self.write("titles-reserved.json", bad)
        self.assertEqual(self.carve()[0], 2)
        bad = dict(synth.TITLES, titles={"demo": 0})
        self.titles = self.write("titles-zero.json", bad)
        self.assertEqual(self.carve()[0], 2)

    def test_the_repository_table(self):
        with open(spu_carve.TITLES) as f:
            table = json.load(f)
        self.assertEqual(table["titles"], {"kz2": 1, "kz3": 2, "rc1": 0x10})
        for title in table["titles"]:
            spu_carve.title_tag(title, spu_carve.TITLES)

    # ------------------------------------------------------------------------------------------ usage
    def test_usage_errors(self):
        self.assertEqual(self.carve(exe=self.write("x.bin", b"not an elf" * 10))[0], 2)
        elf32 = bytearray(synth.build())
        elf32[4] = 1
        self.assertEqual(self.carve(exe=self.write("x32.elf", bytes(elf32)))[0], 2)
        self.assertEqual(self.carve(synth.layout(schema="other/1"))[0], 2)
        os.makedirs(os.path.join(self.dir, "full"))
        self.write("full/keep.txt", b"x")
        self.assertEqual(self.carve(out="full")[0], 2)


if __name__ == "__main__":
    unittest.main()
