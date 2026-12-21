"""sfo.py on synthetic tables: every entry kind, the bounds checks, and the check.py identity gate."""
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check  # noqa: E402
import sfo  # noqa: E402

ENTRIES = {"APP_VER": "01.29", "CATEGORY": "DG", "PS3_SYSTEM_VER": "03.4100", "TITLE": "Synthétique",
           "TITLE_ID": "TEST00001", "VERSION": "01.00", "RESOLUTION": 63}


class Sfo(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(sfo.parse(sfo.build(ENTRIES)), ENTRIES)

    def test_every_truncation_fails(self):
        raw = sfo.build({"TITLE_ID": "TEST00001"})
        for length in range(len(raw) - 1):
            with self.assertRaises(ValueError, msg=length):
                sfo.parse(raw[:length])

    def test_malformed_tables(self):
        raw = bytearray(sfo.build({"TITLE_ID": "TEST00001", "APP_VER": "01.00"}))
        bad = []
        bad.append(b"\x00PSG" + raw[4:])                              # magic
        dup = sfo.build({"TITLE_ID": "A", "TITLE_IE": "B"})
        bad.append(dup.replace(b"TITLE_IE", b"TITLE_ID"))             # repeated key
        fmt = bytearray(raw)
        struct.pack_into("<H", fmt, 20 + 2, 0x9999)
        bad.append(bytes(fmt))                                        # unknown format
        cap = bytearray(raw)
        struct.pack_into("<I", cap, 20 + 4, 99)
        bad.append(bytes(cap))                                        # length over capacity
        count = bytearray(raw)
        struct.pack_into("<I", count, 16, 1000)
        bad.append(bytes(count))                                      # count past the key table
        intlen = bytearray(sfo.build({"RESOLUTION": 1}))
        struct.pack_into("<I", intlen, 20 + 4, 3)
        bad.append(bytes(intlen))                                     # short integer
        for n, raw_bad in enumerate(bad):
            with self.subTest(n=n), self.assertRaises(ValueError):
                sfo.parse(raw_bad)

    def test_cli_and_size_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "PARAM.SFO")
            with open(path, "wb") as stream:
                stream.write(sfo.build(ENTRIES))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(sfo.main([path, "--key", "TITLE_ID"]), 0)
            self.assertEqual(out.getvalue().strip(), "TEST00001")
            with redirect_stdout(io.StringIO()) as out:
                sfo.main([path, "--json"])
            self.assertEqual(json.loads(out.getvalue())["RESOLUTION"], 63)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(sfo.main([path, "--key", "NOPE"]), 1)
            with open(path, "wb") as stream:
                stream.write(sfo.build(ENTRIES) + bytes(sfo.LIMIT))
            with redirect_stderr(io.StringIO()):
                self.assertEqual(sfo.main([path]), 2)


class Identity(unittest.TestCase):
    """check.py's optional "identity" entry: the right title and version before any file is hashed."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = os.path.join(self.dir.name, "game")
        os.makedirs(os.path.join(self.root, "PS3_GAME", "USRDIR"))
        self.body = b"x" * 64
        self.put("PS3_GAME/USRDIR/EBOOT.ELF", self.body)
        self.put("PS3_GAME/PARAM.SFO", sfo.build({"TITLE_ID": "TEST00001", "APP_VER": "01.29"}))

    def put(self, rel, body):
        with open(os.path.join(self.root, *rel.split("/")), "wb") as stream:
            stream.write(body)

    def manifest(self, identity):
        data = {"title": "t", "identity": identity, "files": [
            {"path": "PS3_GAME/USRDIR/EBOOT.ELF", "size": len(self.body), "sha256": hashlib.sha256(self.body).hexdigest()}]}
        path = os.path.join(self.dir.name, "m.json")
        with open(path, "w") as stream:
            json.dump(data, stream)
        return check.load_manifest(path)

    def test_match_and_mismatch(self):
        good = self.manifest({"path": "PS3_GAME/PARAM.SFO", "TITLE_ID": "TEST00001", "APP_VER": "01.29"})
        report = check.check(good, self.root)
        self.assertTrue(report["pass"])
        self.assertEqual(report["identity"]["status"], "ok")
        wrong = self.manifest({"path": "PS3_GAME/PARAM.SFO", "TITLE_ID": "TEST00001", "APP_VER": "01.00"})
        report = check.check(wrong, self.root)
        self.assertFalse(report["pass"])
        self.assertEqual(report["identity"]["found"], {"TITLE_ID": "TEST00001", "APP_VER": "01.29"})
        self.assertIn("APP_VER 01.29, expected 01.00", check.text_report(report))
        self.assertEqual(report["files"], [])                         # nothing hashed for the wrong game
        self.put("PS3_GAME/PARAM.SFO", b"junk")
        report = check.check(good, self.root)
        self.assertFalse(report["pass"])
        self.assertIn("not a PARAM.SFO", report["identity"]["status"])

    def test_bad_identity_entries(self):
        for identity in ({"TITLE_ID": "X"}, {"path": "../PARAM.SFO", "TITLE_ID": "X"}, {"path": "PARAM.SFO"},
                         {"path": "PARAM.SFO", "TITLE_ID": [5]}, {"path": "PARAM.SFO", "TITLE_ID": True}, "PARAM.SFO"):
            with self.subTest(identity=identity), self.assertRaises(check.ManifestError):
                self.manifest(identity)


if __name__ == "__main__":
    unittest.main()
