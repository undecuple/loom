"""Tests for capture.py's collect and shrink on synthetic records, with a stand-in for the devjobs gate (no game data,
no native build). The flake's jobcapture check runs the whole tool against real native bodies."""
import contextlib
import io
import os
import struct
import tempfile
import unittest

import capture
import pkjr


def record(unit="job:1", pad=b"", note=True):
    """A record whose stand-in body reads 8 bytes at 0x2010 and needs in.consts."""
    mem = bytearray(pad or bytes(64))
    mem[0x10:0x18] = b"ABCDEFGH"
    r = pkjr.Record(unit).add("in.params", struct.pack(">I", 1)).add("in.consts", b"\x01\x02")
    r.add("in.mem", bytes(mem), ea=0x2000).add("in.mem", b"unread segment", ea=0x9000)
    if note:
        r.meta("note", "synthetic")
    return r.add("out.mem", b"\0" * 4, ea=0x5000).add("out.status", b"\0\0\0\0").add("out.events", b"")


def fake_gate(rec):
    """The stand-in: a body that reads 0x2010..0x2017 (a miss is an ERROR at the first missing byte) and refuses a
    record without in.consts; with everything there, it differs from the reference at 0x5000."""
    have = {}
    for name, _, ea, data in rec.blobs:
        if name == "in.mem":
            for i, v in enumerate(data):
                have[ea + i] = v
    if not rec.find("in.consts"):
        return ("DIFF", "out.status: at +3 want 00 got 01")
    for a in range(0x2010, 0x2018):
        if a not in have:
            return ("ERROR", f"read outside the recorded memory at 0x{a:x}")
    return ("DIFF", "out.mem: at 0x5000 want 00 got 01")


class Shrink(unittest.TestCase):
    def test_shrinks_to_the_bytes_read(self):
        original = record(pad=bytes(range(256)) * 4)
        signature = fake_gate(original)
        small, tries, dropped = capture.shrink(original, signature, fake_gate)
        self.assertEqual(fake_gate(small), signature)
        mem = [(b[2], b[3]) for b in small.blobs if b[0] == "in.mem"]
        self.assertEqual(mem, [(0x2010, b"ABCDEFGH")])
        self.assertIn("meta.note", dropped)
        self.assertIn("in.mem@0x9000", dropped)
        self.assertIsNotNone(small.find("in.consts"))        # needed: without it the failure changes
        self.assertEqual([b[0] for b in small.blobs if b[0].startswith("out.")], ["out.mem", "out.status", "out.events"])
        self.assertLess(tries, 200)

    def test_outputs_and_values_never_change(self):
        original = record()
        small, _, _ = capture.shrink(original, fake_gate(original), fake_gate)
        for name in ("out.mem", "out.status", "out.events", "in.params"):
            self.assertEqual(small.find(name), original.find(name))

    def test_cap(self):
        original = record(pad=bytes(1024))
        small, tries, _ = capture.shrink(original, fake_gate(original), fake_gate, max_tries=5)
        self.assertEqual(tries, 5)
        self.assertEqual(fake_gate(small), fake_gate(original))  # capped, but still failing the same way

    def test_nothing_to_remove(self):
        r = pkjr.Record("job:1").add("in.params", b"\0\0\0\1").add("in.consts", b"\1")
        r.add("in.mem", b"ABCDEFGH", ea=0x2010).add("out.mem", b"\0" * 4, ea=0x5000)
        small, _, dropped = capture.shrink(r, fake_gate(r), fake_gate)
        self.assertEqual((dropped, sorted(small.blobs)), ([], sorted(r.blobs)))


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_dedupe_and_units(self):
        for run, units in (("a", ["job:1", "job:2"]), ("b", ["job:1"])):
            os.makedirs(os.path.join(self.dir, run, "deep"))
            for i, unit in enumerate(units):
                record(unit).write(os.path.join(self.dir, run, "deep" if i else "", f"{i}.pkjr"))
        out = os.path.join(self.dir, "out")
        found, new = capture.collect(out, [os.path.join(self.dir, "a"), os.path.join(self.dir, "b")])
        self.assertEqual((found, new), (3, 2))
        self.assertEqual(sorted(os.listdir(os.path.join(out, "records"))), ["job_1", "job_2"])
        self.assertEqual(capture.collect(out, [os.path.join(self.dir, "a")]), (2, 0))

    def test_refusals(self):
        os.makedirs(os.path.join(self.dir, "junk"))
        with open(os.path.join(self.dir, "junk", "x.pkjr"), "wb") as f:
            f.write(b"PKJREC01\xff")
        out = os.path.join(self.dir, "out")
        with self.assertRaises(capture.UsageError):
            capture.collect(out, [os.path.join(self.dir, "junk")])
        self.assertFalse(os.path.exists(os.path.join(out, "records")))
        with self.assertRaises(capture.UsageError):
            capture.collect(out, [os.path.join(self.dir, "missing")])
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(capture.main(["gate", out, "--devjobs", "/nonexistent"]), 2)
            self.assertEqual(capture.main(["bogus"]), 2)
        self.assertIn("nothing collected", err.getvalue())

    def test_gate_line_parsing(self):
        self.assertEqual(capture.LINE.match("R /x/a b.pkjr DIFF out.mem: at 0x10 want 00 got 01").groups(),
                         ("/x/a b.pkjr", "DIFF", "out.mem: at 0x10 want 00 got 01"))
        self.assertEqual(capture.LINE.match("R /x/a.pkjr EXACT").groups(), ("/x/a.pkjr", "EXACT", None))
        self.assertEqual(capture.safe("job:33554632"), "job_33554632")


if __name__ == "__main__":
    unittest.main()
