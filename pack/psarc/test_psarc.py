"""psarc.py on synthetic archives: both compressions, block widths, big offsets, damage, encryption and extraction."""
import hashlib
import io
import json
import os
import random
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import psarc  # noqa: E402

RNG = random.Random(7)
NOISE = bytes(RNG.getrandbits(8) for _ in range(70000))          # does not compress: stored raw
FILES = [("levels/a.core", b"alpha " * 30000), ("levels/b.core", NOISE), ("empty.txt", b""),
         ("Shaders/Lit.bin", bytes(range(256)) * 700)]


class Psarc(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def path(self, name="a.psarc"):
        return os.path.join(self.dir.name, name)

    def bytes_of(self, path):
        with open(path, "rb") as stream:
            return stream.read()

    def make(self, **kw):
        files = kw.pop("files", FILES)
        psarc.build(self.path(), files, **kw)
        return self.path()

    def test_round_trip(self):
        for compression in ("zlib", "lzma"):
            for block_size in (1 << 12, 1 << 16, 1 << 17, 1 << 25):        # 2-, 3- and 4-byte block tables
                with self.subTest(compression=compression, block_size=block_size):
                    with psarc.Archive(self.make(compression=compression, block_size=block_size)) as a:
                        self.assertEqual(a.width, psarc.block_width(block_size))
                        self.assertEqual([e.name for e in a.entries[1:]], [n for n, _ in FILES])
                        for name, data in FILES:
                            self.assertEqual(a.read(name), data)
                        self.assertEqual(a.read("levels/a.core", limit=10), b"alpha alph")
                        self.assertEqual(a.names_verified(), len(FILES))

    def test_lookup_flags(self):
        with psarc.Archive(self.make(flags=psarc.FLAG_IGNORECASE)) as a:
            self.assertEqual(a.read("shaders/lit.BIN"), FILES[3][1])
        files = [("/" + n, d) for n, d in FILES]
        with psarc.Archive(self.make(files=files, flags=psarc.FLAG_ABSOLUTE)) as a:
            self.assertEqual(a.read("levels/a.core"), FILES[0][1])               # leading slash optional
        with psarc.Archive(self.make()) as a, self.assertRaises(KeyError):
            a.read("shaders/lit.bin")                                            # case matters without the flag

    def test_repeated_names(self):
        files = [("a.bin", b"first"), ("b.bin", b"other"), ("a.bin", b"second")]
        with psarc.Archive(self.make(files=files)) as a:
            self.assertEqual(a.read("a.bin"), b"first")
            self.assertEqual(a.duplicates, {"a.bin": [1, 3]})
            self.assertEqual(a.read(3), b"second")
            self.assertEqual(a.info()["duplicate_names"], 1)
            done = psarc.extract(a, os.path.join(self.dir.name, "dup"))
        self.assertEqual([n for n, _, _ in done], ["a.bin", "b.bin"])
        with open(os.path.join(self.dir.name, "dup", "a.bin"), "rb") as stream:
            self.assertEqual(stream.read(), b"first")

    def test_offsets_past_4_gib(self):
        """A sparse archive whose entry sits beyond 4 GiB: 40-bit offsets."""
        data = b"far away " * 1000
        packed = __import__("zlib").compress(data)
        manifest = b"far.bin"
        far = (5 << 30) + 123
        toc_length = psarc.HEADER.size + 2 * 30 + 2 * 2
        head = psarc.HEADER.pack(b"PSAR", 1, 4, b"zlib", toc_length, 30, 2, 65536, 0)
        table = (hashlib.md5(b"").digest() + struct.pack(">I", 0) + len(manifest).to_bytes(5, "big")
                 + toc_length.to_bytes(5, "big"))
        table += (hashlib.md5(b"far.bin").digest() + struct.pack(">I", 1) + len(data).to_bytes(5, "big")
                  + far.to_bytes(5, "big"))
        sizes = len(manifest).to_bytes(2, "big") + len(packed).to_bytes(2, "big")
        with open(self.path(), "wb") as stream:
            stream.write(head + table + sizes + manifest)
            stream.seek(far)
            stream.write(packed)
        with psarc.Archive(self.path()) as a:
            self.assertGreater(a.file_size, 1 << 32)
            self.assertEqual(a.read("far.bin"), data)

    def test_every_truncation_is_refused_cleanly(self):
        raw = self.bytes_of(self.make(files=FILES[:1], block_size=4096))
        for length in list(range(0, 400)) + list(range(400, len(raw), 97)):
            with open(self.path("cut.psarc"), "wb") as stream:
                stream.write(raw[:length])
            with self.subTest(length=length), self.assertRaises(psarc.PsarcError):
                with psarc.Archive(self.path("cut.psarc")) as a:
                    a.read(1)

    def test_damaged_archives(self):
        good = bytearray(self.bytes_of(self.make(files=FILES[:2], block_size=4096)))
        with psarc.Archive(self.path()) as a:
            first = a.entries[1].offset                       # levels/a.core: zlib blocks

        def damaged(offset, fmt, value):
            bad = bytearray(good)
            struct.pack_into(fmt, bad, offset, value)
            return bytes(bad)
        cases = {
            "version": damaged(4, ">H", 2),
            "compression": good[:8] + b"oodl" + good[12:],
            "toc past the file": damaged(12, ">I", len(good) + 1),
            "entry size": damaged(16, ">I", 12),
            "count": damaged(20, ">I", 1000),
            "block size": damaged(24, ">I", 0),
            "first block": damaged(32 + 30 + 16, ">I", 99999),
            "offset": good[:32 + 30 + 25] + (len(good) + 10).to_bytes(5, "big") + good[32 + 30 + 30:],
            "bad zlib": good[:first + 2] + bytes(40) + good[first + 42:],
        }
        for label, raw in cases.items():
            with open(self.path("bad.psarc"), "wb") as stream:
                stream.write(raw)
            with self.subTest(label), self.assertRaises(psarc.PsarcError):
                with psarc.Archive(self.path("bad.psarc")) as a:
                    for entry in a.entries[1:]:
                        a.read(entry)

    def test_encrypted_inputs_are_refused(self):
        with self.assertRaisesRegex(psarc.PsarcError, "encrypted"):
            psarc.Archive(self.make(flags=psarc.FLAG_ENCRYPTED))
        for magic, word in ((b"NPD\x00", "EDAT"), (b"SCE\x00", "SELF")):
            with open(self.path("enc.psarc"), "wb") as stream:
                stream.write(magic + bytes(200))
            with self.assertRaisesRegex(psarc.PsarcError, f"{word}.*supply the decrypted"):
                psarc.Archive(self.path("enc.psarc"))

    def test_extract_and_its_refusals(self):
        dest = os.path.join(self.dir.name, "out")
        with psarc.Archive(self.make()) as a:
            done = psarc.extract(a, dest, only=["levels/*"], hashes=self.path("sums.json"))
        self.assertEqual([n for n, _, _ in done], ["levels/a.core", "levels/b.core"])
        with open(os.path.join(dest, "levels", "b.core"), "rb") as stream:
            self.assertEqual(stream.read(), NOISE)
        with open(self.path("sums.json")) as stream:
            self.assertEqual(json.load(stream)[1]["sha256"], hashlib.sha256(NOISE).hexdigest())
        self.assertFalse(os.path.exists(os.path.join(dest, "empty.txt")))
        for name in ("../escape.bin", "a/../../b", "a//b", ""):
            with psarc.Archive(self.make(files=[(name or "x", b"1"), ("ok", b"2")])) as a:
                a.entries[1].name = name
                with self.subTest(name=name), self.assertRaises(psarc.PsarcError):
                    psarc.extract(a, os.path.join(self.dir.name, "bad"))
        elsewhere = os.path.join(self.dir.name, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(dest, "linked"))
        with psarc.Archive(self.make(files=[("linked/x.bin", b"1")])) as a, self.assertRaises(psarc.PsarcError):
            psarc.extract(a, dest)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_cli(self):
        archive = self.make()

        def cli(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = psarc.main(list(args))
            return rc, out.getvalue() + err.getvalue()
        rc, out = cli("info", archive, "--json")
        info = json.loads(out)
        self.assertEqual((rc, info["entries"], info["names_verified"]), (0, 4, 4))
        rc, out = cli("list", archive)
        self.assertIn("levels/b.core", out)
        self.assertEqual(cli("cat", archive, "nope")[0], 1)
        rc, out = cli("extract", archive, os.path.join(self.dir.name, "x"))
        self.assertIn("extracted 4 entries", out)
        with open(self.path("junk"), "wb") as stream:
            stream.write(b"junk")
        self.assertEqual(cli("info", self.path("junk"))[0], 2)


if __name__ == "__main__":
    unittest.main()
