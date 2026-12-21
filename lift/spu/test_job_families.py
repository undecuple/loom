"""Tests for job_families.py on synthetic SPU code (made-up instruction streams in synth.py's job modules and SPU
ELFs, and one run on spu_carve's output of synth.build()). Nothing here comes from a game."""
import contextlib
import hashlib
import io
import json
import os
import random
import struct
import tempfile
import unittest

import job_families as jf
import spu_carve
import synth

RR_OPS = [0x0C0, 0x0C8, 0x040, 0x0C1, 0x041, 0x241, 0x2C4, 0x2C6, 0x05B, 0x1DC, 0x240, 0x3C0]


def rr(op, rb, ra, rt):
    return (op << 21) | (rb << 14) | (ra << 7) | rt


def rrr(op, rt, rb, ra, rc):
    return (op << 28) | (rt << 21) | (rb << 14) | (ra << 7) | rc


def ri10(op, imm, ra, rt):
    return (op << 24) | ((imm & 0x3FF) << 14) | (ra << 7) | rt


def ri16(op, imm, rt):
    return (op << 23) | ((imm & 0xFFFF) << 7) | rt


def ri18(op, imm, rt):
    return (op << 25) | ((imm & 0x3FFFF) << 7) | rt


def program(seed, n):
    """n made-up instructions of every format, as (format, fields) so they can be re-encoded with changes."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        form = rng.choice(["rr", "rr", "rrr", "ri10", "ri10", "ri16", "ri18"])
        regs = [rng.randrange(128) for _ in range(4)]
        if form == "rr":
            out.append(("rr", rng.choice(RR_OPS), regs[0], regs[1], regs[2]))
        elif form == "rrr":
            out.append(("rrr", rng.choice(sorted(jf.RRR)), *regs))
        elif form == "ri10":
            out.append(("ri10", rng.choice(sorted(jf.RI10)), rng.randrange(1024), regs[0], regs[1]))
        elif form == "ri16":
            out.append(("ri16", rng.choice(sorted(jf.RI16)), rng.randrange(65536), regs[0]))
        else:
            out.append(("ri18", rng.choice(sorted(jf.RI18)), rng.randrange(1 << 18), regs[0]))
    return out


def encode(prog):
    enc = {"rr": rr, "rrr": rrr, "ri10": ri10, "ri16": ri16, "ri18": ri18}
    return struct.pack(f">{len(prog)}I", *(enc[i[0]](*i[1:]) for i in prog))


def relocate(prog, delta):
    """Every RI16 and RI18 immediate moved: the same code at another address."""
    return [(i[0], i[1], i[2] + delta, *i[3:]) if i[0] in ("ri16", "ri18") else i for i in prog]


def renumber(prog):
    """Every register changed, opcodes kept: the same work with other register allocation."""
    def r(x):
        return (x + 1) % 128
    out = []
    for i in prog:
        if i[0] == "rr":
            out.append(("rr", i[1], r(i[2]), r(i[3]), r(i[4])))
        elif i[0] == "rrr":
            out.append(("rrr", i[1], *map(r, i[2:])))
        elif i[0] == "ri10":
            out.append(("ri10", i[1], i[2], r(i[3]), r(i[4])))
        else:
            out.append((i[0], i[1], i[2], r(i[3])))
    return out


def edit(prog, positions, seed):
    """Instructions at `positions` replaced by others with a different opcode."""
    other = program(seed, len(positions))
    out = list(prog)
    for p, new in zip(positions, other):
        out[p] = new if new[:2] != prog[p][:2] else ("rr", 0x3C0 if prog[p][1] != 0x3C0 else 0x240, 1, 2, 3)
    return out


class CarveDir:
    """A folder shaped like spu_carve's output: index.json and images/."""
    def __init__(self, path, title="demo", tag=0x20):
        self.path, self.title, self.tag, self.entries = path, title, tag, []
        os.makedirs(os.path.join(path, "images"))

    def add(self, key, kind, blob, name, **fields):
        file = f"images/{self.title}-{key}.bin"
        with open(os.path.join(self.path, file), "wb") as f:
            f.write(blob)
        e = {"key": key, "key_hex": spu_carve.key_hex(self.tag, key), "kind": kind, "name": name, "file": file,
             "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(), "ls_base": "0x4000"}
        e.update(fields)
        self.entries.append(e)
        return e

    def job(self, key, code, name, base=0x4000, tail=b"", **fields):
        blob = synth.job_header(0x30, jf.HEADER + len(code) + len(tail), base) + code + tail
        return self.add(key, "job", blob, name, **fields)

    def elf(self, key, code, name, data=b"\x11" * 64, **fields):
        blob = bytearray(synth.spu_elf(0, [(0x80, 0x0, len(code), True), (0x80 + len(code), 0x8000, len(data), False)], 0))
        blob[0x80:0x80 + len(code)] = code
        blob[0x80 + len(code):0x80 + len(code) + len(data)] = data
        segs = [{"file_off": 0x80, "ls": 0, "filesz": len(code), "memsz": len(code), "exec": True},
                {"file_off": 0x80 + len(code), "ls": 0x8000, "filesz": len(data), "memsz": len(data), "exec": False}]
        return self.add(key, "spu_elf", bytes(blob), name, segments=segs, **fields)

    def write(self):
        with open(os.path.join(self.path, "index.json"), "w") as f:
            json.dump({"schema": "loom.spu-carve.index/1", "title": self.title, "title_tag": self.tag,
                       "images": self.entries, "consts": []}, f)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = jf.main(argv)
    return code, out.getvalue(), err.getvalue()


class Classify(unittest.TestCase):
    def test_formats_and_masks(self):
        self.assertEqual(jf.classify(ri18(0x21, 0x1234, 3)), ("ri18", 0x21, ri18(0x21, 0, 3)))
        self.assertEqual(jf.classify(ri16(0x0C1, 0xBEEF, 9)), ("ri16", 0x0C1, ri16(0x0C1, 0, 9)))
        self.assertEqual(jf.classify(ri10(0x34, 0x155, 1, 2)), ("ri10", 0x34, ri10(0x34, 0, 1, 2)))
        self.assertEqual(jf.classify(rrr(0xB, 4, 5, 6, 7)), ("rrr", 0xB, rrr(0xB, 4, 5, 6, 7)))
        for op in RR_OPS:
            self.assertEqual(jf.classify(rr(op, 1, 2, 3))[:2], ("rr", op))

    def test_tables_do_not_overlap(self):
        prefixes = [(op, 4) for op in jf.RRR] + [(op, 7) for op in jf.RI18] + [(op, 9) for op in jf.RI16] + \
                   [(op, 8) for op in jf.RI10]
        for a, la in prefixes:
            for b, lb in prefixes:
                if (a, la) != (b, lb):
                    short, long_ = sorted(((a, la), (b, lb)), key=lambda p: p[1])
                    self.assertNotEqual(long_[0] >> (long_[1] - short[1]), short[0], (a, la, b, lb))


class Families(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "carve")
        self.carve = CarveDir(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def build_set(self):
        p, q = program(1, 200), program(2, 150)
        c = self.carve
        c.elf(30, encode(p), "task.p")                                    # P as a SPURS task
        c.add(31, "spu_elf", b"\x7fELF" + bytes(60), "wrapper.w", payload=205, segments=[])  # never matched itself
        c.job(201, encode(p), "Job.P")                                    # P as a job module
        c.job(202, encode(p), "Job.P2", base=0)                           # the same bytes, another header
        c.job(203, encode(relocate(p, 0x40)), "Job.P.moved")              # P at another address
        c.job(204, encode(edit(p, [20, 90, 170], 7)), "Job.P.edited")    # P with three instructions changed
        c.job(206, encode(q), "Job.Q")
        c.add(205, "job_wrapped", synth.job_header(0x30, 0, 0x4000) + encode(renumber(q)), "Job.Q.wrapped")
        tiny = [("ri16", 0x081, 5, 3)] + program(3, 7)                   # il: an immediate to move
        c.job(207, encode(tiny), "Job.T")
        c.job(208, encode(relocate(tiny, 3)), "Job.T.moved")              # tiny: same code still counts
        c.job(209, encode(renumber(tiny)), "Job.T.renamed")               # tiny: too small to call similar
        c.add(2, "pm", bytes(64), "policy")
        c.write()

    def test_families(self):
        self.build_set()
        title, images = jf.load(self.dir, 4)
        self.assertEqual((title, sorted(i.key for i in images)), ("demo", [30, 201, 202, 203, 204, 205, 206, 207, 208, 209]))
        found = jf.families(images)
        got = [[(img.key, rel) for img, rel, _ in rows] for rows in found]
        self.assertEqual(got, [
            [(30, "reference"), (201, "identical"), (202, "identical"), (203, "same_code"), (204, "similar")],
            [(205, "reference"), (206, "similar")],
            [(207, "reference"), (208, "same_code")]])
        sims = {img.key: sim for rows in found for img, _, sim in rows}
        self.assertGreaterEqual(sims[204], 0.8)
        self.assertLess(sims[204], 1.0)
        self.assertEqual(sims[206], 1.0)                                  # registers ignored by the shape tier

    def test_threshold(self):
        p = program(4, 200)
        self.carve.job(201, encode(p), "Job.P")
        self.carve.job(202, encode(edit(p, list(range(0, 200, 10)), 9)), "Job.P.reworked")
        self.carve.write()
        _, images = jf.load(self.dir, 4)
        self.assertEqual(jf.families(images, threshold=0.8), [])
        rows = jf.families(images, threshold=0.3)
        self.assertEqual([(i.key, rel) for i, rel, _ in rows[0]], [(201, "reference"), (202, "similar")])
        self.assertLess(rows[0][1][2], 0.8)

    def test_code_end_and_elf_data(self):
        p = program(5, 64)
        code = encode(p)
        self.carve.job(201, code, "Job.P", tail=b"\x01" * 32, code_end=hex(0x4000 + jf.HEADER + len(code)))
        self.carve.job(202, code, "Job.P.other.data", tail=b"\x02" * 64, code_end=hex(0x4000 + jf.HEADER + len(code)))
        self.carve.elf(30, code, "task.p", data=b"\x33" * 128)            # only executable segments count
        self.carve.job(203, code, "Job.P.no.code_end", tail=b"\x04" * 16)  # its tail counts as code: not identical
        self.carve.write()
        _, images = jf.load(self.dir, 4)
        rows = jf.families(images)[0]
        self.assertEqual([(i.key, rel) for i, rel, _ in rows],
                         [(30, "reference"), (201, "identical"), (202, "identical"), (203, "similar")])

    def test_cli_and_json(self):
        self.build_set()
        report = os.path.join(self.tmp.name, "families.json")
        code, out, _ = run([self.dir, "--json", report])
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[-1], "FAMILIES demo images=10 families=3 grouped=9 alone=1")
        self.assertIn("same code, other immediates  Job.P.moved", out)
        with open(report) as f:
            data = json.load(f)
        self.assertEqual(data["schema"], "loom.job-families/1")
        self.assertEqual([m["key"] for m in data["families"][0]], ["20:00001e", "20:0000c9", "20:0000ca", "20:0000cb", "20:0000cc"])
        code, out, _ = run([self.dir, "--quiet"])
        self.assertEqual(out.splitlines(), ["FAMILIES demo images=10 families=3 grouped=9 alone=1"])

    def test_bad_input(self):
        self.assertEqual(run([os.path.join(self.tmp.name, "missing")])[0], 2)
        self.carve.job(201, encode(program(6, 20)), "Job.P")
        self.carve.write()
        self.assertEqual(run([self.dir, "--threshold", "0"])[0], 2)
        self.assertEqual(run([self.dir, "--bogus"])[0], 2)
        with open(os.path.join(self.dir, "images", "demo-201.bin"), "r+b") as f:
            f.seek(0x40)
            f.write(b"\xff")
        code, _, err = run([self.dir])
        self.assertEqual(code, 2)
        self.assertIn("doesn't match the index", err)
        with open(os.path.join(self.dir, "index.json"), "w") as f:
            json.dump({"schema": "loom.other/1"}, f)
        self.assertEqual(run([self.dir])[0], 2)


class OnCarveOutput(unittest.TestCase):
    def test_reads_spu_carve_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            elf = os.path.join(tmp, "DEMO.ELF")
            with open(elf, "wb") as f:
                f.write(synth.build())
            layout = os.path.join(tmp, "layout.json")
            titles = os.path.join(tmp, "titles.json")
            with open(layout, "w") as f:
                json.dump(synth.layout(), f)
            with open(titles, "w") as f:
                json.dump(synth.TITLES, f)
            out = os.path.join(tmp, "carve")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(spu_carve.main(["carve", "--layout", layout, "--elf", elf, "--out", out,
                                                 "--titles", titles]), 0)
            title, images = jf.load(out, 4)
            # every job image but the policy module and the wrapper ELF (its payload Job.W is matched instead)
            self.assertEqual((title, sorted(i.key for i in images)), ("demo", [30, 31, 200, 201, 202, 203]))
            code, text, _ = run([out, "--quiet"])
            self.assertEqual(code, 0)
            self.assertTrue(text.startswith("FAMILIES demo images=6 "), text)


if __name__ == "__main__":
    unittest.main()
