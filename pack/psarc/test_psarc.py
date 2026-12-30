"""psarc.py on synthetic archives: both compressions, block widths, big offsets, damage, encryption and extraction."""
import hashlib
import io
import json
import lzma
import os
import random
import struct
import sys
import tempfile
import tracemalloc
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import psarc  # noqa: E402

RNG = random.Random(7)
NOISE = bytes(RNG.getrandbits(8) for _ in range(70000))          # does not compress: stored raw
FILES = [("levels/a.core", b"alpha " * 30000), ("levels/b.core", NOISE), ("empty.txt", b""),
         ("Shaders/Lit.bin", bytes(range(256)) * 700)]


def craft(path, blocks, rows, names=None, compression=b"zlib", block_size=65536, entry_size=30, toc_length=None):
    """An archive from its parts, for what build() never writes. blocks: the stored blocks after the manifest's one.
    rows: (name MD5, first of those blocks, size), and the offset if it is not the first block's. names: the manifest
    (default: f0, f1, ...)."""
    names = "\n".join(f"f{i}" for i in range(len(rows))).encode() if names is None else names
    blocks, width = [names] + blocks, psarc.block_width(block_size)
    end = psarc.HEADER.size + entry_size * (len(rows) + 1) + width * len(blocks)
    table = bytearray()
    for md5, first, size, *offset in [(bytes(16), -1, len(names))] + rows:
        at = offset[0] if offset else end + sum(map(len, blocks[:first + 1]))
        row = md5 + struct.pack(">I", first + 1) + size.to_bytes(5, "big") + at.to_bytes(5, "big")
        table += row.ljust(entry_size, b"\xee")
    head = psarc.HEADER.pack(b"PSAR", 1, 4, compression, toc_length or end, entry_size, len(rows) + 1, block_size, 0)
    sizes = b"".join((0 if len(b) == block_size else len(b)).to_bytes(width, "big") for b in blocks)
    with open(path, "wb") as stream:
        stream.write(head + table + sizes + b"".join(blocks))
    return path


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
        row = 32 + 30                                          # levels/a.core's row: MD5, first block, size, offset
        cases = {                                              # the damage, and the reason that has to be given
            "magic": (b"PSAX" + good[4:], "no PSAR header"),
            "version": (damaged(4, ">H", 2), "version 2.4 is not supported"),
            "compression": (good[:8] + b"oodl" + good[12:], "unknown compression"),
            "toc past the file": (damaged(12, ">I", len(good) + 1), "does not fit the file"),
            "toc shorter than the entries": (damaged(12, ">I", row + 30), "does not fit the file"),
            "entry size": (damaged(16, ">I", 29), "bad block size, entry size or entry count"),
            "no entries": (damaged(20, ">I", 0), "bad block size, entry size or entry count"),
            "count": (damaged(20, ">I", 1000), "does not fit the file"),
            "block size 0": (damaged(24, ">I", 0), "bad block size, entry size or entry count"),
            "block size too large": (damaged(24, ">I", psarc.MAX_BLOCK + 1), "bad block size, entry size or entry"),
            "first block": (damaged(row + 16, ">I", 99999), "entry 1 runs past the block table"),
            "size": (good[:row + 20] + (1 << 39).to_bytes(5, "big") + good[row + 25:], "entry 1 runs past the block"),
            "offset": (good[:row + 25] + (len(good) + 10).to_bytes(5, "big") + good[row + 30:], "entry 1 lies outside"),
            "offset in the toc": (good[:row + 25] + (40).to_bytes(5, "big") + good[row + 30:], "entry 1 lies outside"),
            "bad zlib": (good[:first + 2] + bytes(40) + good[first + 42:], "does not decompress"),
        }
        for label, (raw, reason) in cases.items():
            with open(self.path("bad.psarc"), "wb") as stream:
                stream.write(raw)
            with self.subTest(label), self.assertRaisesRegex(psarc.PsarcError, reason):
                with psarc.Archive(self.path("bad.psarc")) as a:
                    for entry in a.entries[1:]:
                        a.read(entry)

    def refusal(self, reason, make, *parts, **kw):
        """The most memory it takes to refuse a crafted archive for this reason, in bytes."""
        make(self.path("crafted.psarc"), *parts, **kw)
        if not tracemalloc.is_tracing():
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        with self.assertRaisesRegex(psarc.PsarcError, reason):
            with psarc.Archive(self.path("crafted.psarc")) as a:
                a.read(1)
        return tracemalloc.get_traced_memory()[1] - before

    def test_a_block_unpacks_no_further_than_its_size(self):
        raw = lzma.compress(bytes(32 << 20), lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16}])
        for compression, block in ((b"zlib", zlib.compress(bytes(32 << 20), 9)),
                                   (b"lzma", b"\x5d" + struct.pack("<IQ", 1 << 16, 32 << 20) + raw)):
            with self.subTest(compression):
                peak = self.refusal("a block decodes to more than 65536 bytes", craft, [block], [(bytes(16), 0, 65536)],
                                    compression=compression)
                self.assertLess(peak, 1 << 20)
        for packed, reason in ((zlib.compress(bytes(1000))[:-1], "a truncated zlib block"),
                               (zlib.compress(bytes(999)), "decodes to 999 bytes, expected 1000")):
            self.refusal(reason, craft, [packed], [(bytes(16), 0, 1000)])

    def test_an_lzma_block_cannot_ask_for_any_dictionary(self):
        """The dictionary size is the block's own claim, up to 4 GiB; the decoder allocates it before it unpacks."""
        raw = lzma.compress(bytes(1000), lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16}])

        def block(dictionary):
            return [b"\x5d" + struct.pack("<IQ", dictionary, 1000) + raw], [(bytes(16), 0, 1000)]
        for dictionary in (1 << 16, psarc.MAX_BLOCK):                            # up to the largest block there can be
            with psarc.Archive(craft(self.path(), *block(dictionary), compression=b"lzma")) as a:
                self.assertEqual(a.read(1), bytes(1000))
        for dictionary in (1 << 28, 0xFFFFFFFF):
            with self.subTest(dictionary):
                self.refusal("an LZMA block needs more than 128 MiB", craft, *block(dictionary), compression=b"lzma")

    def test_what_an_archive_claims_is_checked_before_it_is_read(self):
        def sparse(path, toc_length, size):                                      # a table of contents over the data
            craft(path, [b"x"], [(bytes(16), 0, 1)], toc_length=toc_length)
            os.truncate(path, size)
        lines = b"\n" * (4 << 20)
        big = [zlib.compress(bytes(64))], [(bytes(16), 0, 64)]
        for label, reason, make, parts, kw in (
                ("table of contents", "entry 0 lies outside the file", sparse, (8 << 20, 16 << 20), {}),
                ("manifest lines", "the manifest names 4194305 entries, the table has 1", craft,
                 ([b"x"], [(bytes(16), 0, 1)], lines), {"block_size": 1 << 25}),
                ("stored block", "block 1 takes 8388608 bytes", craft, ([bytes(8 << 20)], [(bytes(16), 0, 60000)]),
                 {"block_size": 1 << 17})):
            with self.subTest(label):
                self.assertLess(self.refusal(reason, make, *parts, **kw), 16 << 20 if lines in parts else 1 << 20)
        self.refusal("an entry name of 4097 bytes", craft, [b"x"], [(bytes(16), 0, 1)], b"n" * 4097)
        with psarc.Archive(craft(self.path(), *big, b"n" * 4095 + b"\xff")) as a:
            self.assertEqual(a.entries[1].name, "n" * 4095 + "\ufffd")
        with mock.patch.object(psarc, "MAX_MANIFEST", 100):
            self.refusal("a manifest of 101 bytes", craft, [b"x"], [(bytes(16), 0, 1)], b"n" * 101)
            with psarc.Archive(craft(self.path(), *big, b"n" * 100)) as a:
                self.assertEqual(a.read(1), bytes(64))
        with mock.patch.object(psarc.Archive, "_read_toc", side_effect=MemoryError):
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(psarc.main(["info", self.path()]), 2)
        self.assertEqual(err.getvalue(), "psarc: not enough memory\n")

    def test_entries_over_the_same_blocks_open_quickly(self):
        """Entries may share blocks; an archive of 3,000 entries over the same 3,000 must not take 9 million steps."""
        craft(self.path(), [b"x"] * 3000, [(bytes(16), 0, 3000 << 15)] * 3000, b"\n" * 2999, block_size=1 << 15)
        steps = [0]

        def count(frame, event, arg):
            steps[0] += 1
            return count
        self.addCleanup(sys.settrace, sys.gettrace())
        sys.settrace(count)
        with psarc.Archive(self.path()) as a:
            sys.settrace(None)
        self.assertEqual(len(a.entries), 3001)
        self.assertLess(steps[0], 200000)

    def test_the_block_table_takes_little_memory(self):
        """Every size in the table was a Python object, 40 times what the table takes in the file."""
        for block_size, width in ((1 << 16, 2), (1 << 17, 3), (1 << 25, 4)):
            count = 1 << 18
            rows = [(bytes(16), 0, 1000)]
            craft(self.path(), [bytes(1000)], rows, block_size=block_size)
            small = self.bytes_of(self.path())
            end = struct.unpack_from(">I", small, 12)[0]
            shift = count * width                                                # more blocks, which no entry uses
            with open(self.path("wide.psarc"), "wb") as stream:
                table = bytearray(small[:end])
                struct.pack_into(">I", table, 12, end + shift)
                for row in (32, 62):
                    offset = int.from_bytes(table[row + 25:row + 30], "big") + shift
                    table[row + 25:row + 30] = offset.to_bytes(5, "big")
                stream.write(table + (1000).to_bytes(width, "big") * count + small[end:])
            if not tracemalloc.is_tracing():
                tracemalloc.start()
                self.addCleanup(tracemalloc.stop)
            tracemalloc.reset_peak()
            before = tracemalloc.get_traced_memory()[0]
            with self.subTest(width=width), psarc.Archive(self.path("wide.psarc")) as a:
                self.assertEqual((a.width, a.read(1)), (width, bytes(1000)))
                self.assertLess(tracemalloc.get_traced_memory()[1] - before, 20 * count)       # 20 bytes a block

    def test_a_stored_size_of_0_is_a_whole_block(self):
        whole = self.bytes_of(craft(self.path(), [bytes(65536)], [(bytes(16), 0, 65536)]))
        with psarc.Archive(self.path()) as a:                                    # to the last byte of the file
            self.assertEqual(a.read(1), bytes(65536))
        with open(self.path("cut.psarc"), "wb") as stream:
            stream.write(whole[:-1])
        with self.assertRaisesRegex(psarc.PsarcError, "entry 1 lies outside the file"):
            psarc.Archive(self.path("cut.psarc"))

    def test_the_edges_of_the_block_table(self):
        widths = {1 << 16: 2, (1 << 16) + 1: 3, 1 << 24: 3, (1 << 24) + 1: 4}
        self.assertEqual({size: psarc.block_width(size) for size in widths}, widths)
        self.refusal("entry 1 runs past the block table", craft, [b"x"], [(bytes(16), 0, 65537)])   # one block too many

    def test_blocks_of_the_wrong_length(self):
        for size, reason in ((999, "decodes to more than 999 bytes"), (1001, "decodes to 1000 bytes, expected 1001")):
            self.refusal(reason, craft, [zlib.compress(bytes(1000))], [(bytes(16), 0, size)])
        with psarc.Archive(self.make()) as a:
            a.stream.close()
            a.stream = io.BytesIO(self.bytes_of(self.path())[:-1])                   # cut after it was opened
            with self.assertRaisesRegex(psarc.PsarcError, "truncated block"):
                a.read("Shaders/Lit.bin")

    def test_damaged_lzma_blocks(self):
        def block(length, size_field):
            lz = [{"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": 1 << 16}]
            packed = lzma.compress(bytes(length), lzma.FORMAT_RAW, filters=lz)
            return b"\x5d" + struct.pack("<IQ", 1 << 16, size_field) + packed
        row = [(bytes(16), 0, 1000)]
        with psarc.Archive(craft(self.path(), [block(1000, 1000)], row, compression=b"lzma")) as a:
            self.assertEqual(a.read(1), bytes(1000))
        self.refusal("does not decompress", craft, [b"\xff" * 40], row, compression=b"lzma")
        self.refusal("a truncated lzma block", craft, [block(1000, 1000)[:-8]], row, compression=b"lzma")

    def test_a_refused_archive_is_closed(self):
        with open(self.path("junk"), "wb") as stream:
            stream.write(b"junk")
        opened = []
        with mock.patch.object(psarc, "open", lambda *a: opened.append(open(*a)) or opened[0], create=True):
            with self.assertRaises(psarc.PsarcError):
                psarc.Archive(self.path("junk"))
        self.assertTrue(opened[0].closed)

    def test_longer_entry_rows(self):
        rows = [(bytes(16), 0, 5), (bytes(16), 1, 6)]
        with psarc.Archive(craft(self.path(), [b"first", b"second"], rows, entry_size=40)) as a:
            self.assertEqual([a.read("f0"), a.read("f1")], [b"first", b"second"])

    def test_manifest_forms(self):
        rows, blocks = [(bytes(16), 0, 1), (bytes(16), 1, 1)], [b"1", b"2"]
        for names, want in ((b"a\nb", ["a", "b"]), (b"a\nb\n", ["a", "b"]), (b"a\r\nb\r\n", ["a", "b"]),
                            (b"a\n", ["a", ""]), (b"a\xff\nb", ["a\ufffd", "b"])):
            with self.subTest(names), psarc.Archive(craft(self.path(), blocks, rows, names)) as a:
                self.assertEqual([e.name for e in a.entries[1:]], want)
                self.assertEqual(a.read(want[0]), b"1")
        for names, count in ((b"a", 1), (b"a\nb\nc", 3)):
            self.refusal(f"the manifest names {count} entries, the table has 2", craft, blocks, rows, names)

    def test_name_checks_accept_other_cases(self):
        def digest(name):
            return hashlib.md5(name).digest()
        rows = [(digest(name), 0, 1) for name in (b"Dir/A", b"DIR/A", b"dir/a", b"dIR/a")]
        with psarc.Archive(craft(self.path(), [b"x"], rows, b"\n".join([b"Dir/A"] * 4))) as a:
            self.assertEqual(a.names_verified(), 3)

    def test_info_and_limits(self):
        with psarc.Archive(self.make()) as a:
            info = a.info()
            self.assertEqual((info["entries"], info["unpacked"]), (len(FILES), sum(len(d) for _, d in FILES)))
            self.assertEqual(a.read("levels/a.core", limit=1 << 30), FILES[0][1])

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
        for name in ("../escape.bin", "a/../../b", "a//b", "", "a\0b"):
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

    def folder(self, **files):
        """A new folder holding these files."""
        folder = tempfile.mkdtemp(dir=self.dir.name)
        for name, data in files.items():
            with open(os.path.join(folder, name), "wb") as stream:
                stream.write(data)
        return folder

    def contents(self, folder):
        return {name: self.bytes_of(os.path.join(folder, name)) for name in os.listdir(folder)}

    def test_extract_makes_its_own_temporary_file(self):
        """Nothing that is in the way, and no entry's name, can stand in for the file extract() writes first."""
        dest, outside = self.folder(), os.path.join(self.dir.name, "outside")
        os.symlink(outside, os.path.join(dest, "x.part"))
        with psarc.Archive(self.make(files=[("x", b"data")])) as a:
            psarc.extract(a, dest)
            self.assertFalse(os.path.exists(outside))                            # not written through the link
            self.assertEqual(self.bytes_of(os.path.join(dest, "x")), b"data")
            os.symlink(outside, os.path.join(dest, ".same.part"))                # even a guessed name is never opened
            with mock.patch.object(psarc.secrets, "token_hex", lambda n: "same"), self.assertRaises(FileExistsError):
                psarc.extract(a, dest)
            self.assertFalse(os.path.exists(outside))
            self.assertTrue(os.path.islink(os.path.join(dest, ".same.part")))    # nor removed: not its own
        files = [("x.part", b"one"), ("x", b"two"), ("x.part.part", b"three")]
        dest = self.folder()
        with psarc.Archive(self.make(files=files)) as a:
            psarc.extract(a, dest)
        self.assertEqual(self.contents(dest), dict(files))
        if os.name == "posix":                                                   # the mode any new file gets
            os.close(os.open(os.path.join(dest, "new"), os.O_CREAT | os.O_WRONLY, 0o666))
            self.assertEqual(*(os.stat(os.path.join(dest, name)).st_mode for name in ("new", "x")))

    def test_extract_refuses_a_link_in_the_place_of_a_file(self):
        dest, other = self.folder(), os.path.join(self.folder(real=b"kept"), "real")
        os.symlink(other, os.path.join(dest, "x"))
        with psarc.Archive(self.make(files=[("x", b"data")])) as a:
            with self.assertRaisesRegex(psarc.PsarcError, "refusing to write through the link"):
                psarc.extract(a, dest)
        self.assertEqual(self.bytes_of(other), b"kept")

    def test_a_failed_extraction_leaves_only_what_was_there(self):
        craft(self.path(), [bytes(65536), b"not zlib"], [(bytes(16), 0, 65536 + 100)])
        dest = self.folder(f0=b"older")
        with psarc.Archive(self.path()) as a, self.assertRaises(psarc.PsarcError):
            psarc.extract(a, dest)
        self.assertEqual(self.contents(dest), {"f0": b"older"})
        replace = os.replace

        def late(source, target):                                                # stopped once the file is in place
            replace(source, target)
            raise KeyboardInterrupt
        with psarc.Archive(self.make(files=[("f0", b"newer")])) as a:
            for name, stop, left in (("chunks", KeyboardInterrupt, b"older"), ("chunks", OSError(28, "full"), b"older"),
                                     ("replace", FileExistsError(), b"older"), ("replace", late, b"newer")):
                where = a if name == "chunks" else psarc.os
                with self.subTest(name, stop=stop), mock.patch.object(where, name, side_effect=stop):
                    with self.assertRaises((KeyboardInterrupt, OSError)) as caught:
                        psarc.extract(a, dest)
                    self.assertNotIsInstance(caught.exception, FileNotFoundError)
                self.assertEqual(self.contents(dest), {"f0": left})

    def test_two_entries_for_one_file_are_refused(self):
        for names in (("a", "/a"), ("d/b", "d\\b")):
            dest = self.folder()
            with psarc.Archive(self.make(files=[(names[0], b"first"), (names[1], b"second")])) as a:
                with self.subTest(names), self.assertRaisesRegex(psarc.PsarcError, "the same file as"):
                    psarc.extract(a, dest)
            self.assertEqual(self.bytes_of(os.path.join(dest, *names[0].split("/"))), b"first")
        with psarc.Archive(self.make(files=[("a", b"new")])) as a:               # a file of an earlier run is replaced
            dest = self.folder(a=b"old")
            psarc.extract(a, dest)
            psarc.extract(a, dest)
            self.assertEqual(self.contents(dest), {"a": b"new"})
        with psarc.Archive(self.make(files=[("a", b"1"), ("b", b"2"), ("/a", b"3")])) as a:
            with mock.patch.object(psarc, "file_id", return_value=None, create=True):      # a disk without file numbers
                with self.assertRaisesRegex(psarc.PsarcError, "'/a': it is the same file as 'a'"):
                    psarc.extract(a, self.folder())
        dest = self.folder(a=b"older")                                           # one file under two names, from before
        os.link(os.path.join(dest, "a"), os.path.join(dest, "b"))
        with psarc.Archive(self.make(files=[("a", b"1"), ("b", b"2")])) as a:
            psarc.extract(a, dest)
        self.assertEqual(self.contents(dest), {"a": b"1", "b": b"2"})
        with mock.patch.object(psarc.os, "lstat", return_value=mock.Mock(st_dev=1, st_ino=0)):
            self.assertIsNone(psarc.file_id(dest))

    def test_names_windows_would_read_otherwise(self):
        for name in ("C:evil", "C:/evil", "a/file:stream", "NUL", "dir/con.txt", "Com1.bin", "a./b", "a /b", "a\x1fb",
                     "a?b", "COM¹", "lpt².txt", "CONIN$", "conout$"):
            with self.subTest(name), self.assertRaisesRegex(psarc.PsarcError, "refusing the entry name"):
                psarc.safe_relative(name, windows=True)
        for name in ("levels/a.core", "console.txt", ".hidden", "com10", "a.b.c"):
            self.assertEqual(psarc.safe_relative(name, windows=True), name.split("/"))
        self.assertEqual(psarc.safe_relative("a:b/nul", windows=False), ["a:b", "nul"])
        dest = self.folder()
        with psarc.Archive(self.make(files=[("sub/x", b"1")])) as a:
            with mock.patch.object(psarc.os.path, "isjunction", lambda path: path.endswith("sub"), create=True):
                with self.assertRaisesRegex(psarc.PsarcError, "through the link"):
                    psarc.extract(a, dest)
        self.assertEqual(os.listdir(dest), [])

    def extracted(self, files, **kw):
        dest = tempfile.mkdtemp(dir=self.dir.name)
        with psarc.Archive(self.make(files=files)) as a:
            psarc.extract(a, dest, **kw)
        return sorted(os.path.relpath(os.path.join(d, f), dest) for d, _, names in os.walk(dest) for f in names)

    def test_extracted_names(self):
        self.assertEqual(self.extracted([("/top/a", b"1"), ("win\\b", b"2")]), ["top/a", "win/b"])
        for name in ("./a", "a/./b", "a\\..\\..\\b"):
            with self.subTest(name), self.assertRaisesRegex(psarc.PsarcError, "refusing the entry name"):
                self.extracted([(name, b"1")])
        files = [("/x/a", b"1"), ("x/b", b"2"), ("y/c", b"3")]
        self.assertEqual(self.extracted(files, only=["/x/*"]), ["x/a", "x/b"])
        self.assertEqual(self.extracted(files, only=["x/a", "y/*"]), ["x/a", "y/c"])

    def test_cli(self):
        archive = self.make()

        def cli(*args):
            out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = psarc.main(list(args))
            out.flush()
            return rc, out.buffer.getvalue().decode("utf-8") + err.getvalue()
        rc, out = cli("info", archive, "--json")
        info = json.loads(out)
        self.assertEqual((rc, info["entries"], info["names_verified"]), (0, 4, 4))
        rc, out = cli("info", archive)
        self.assertIn("compression: zlib\n", out)
        rc, out = cli("list", archive)
        self.assertRegex(out, r"(?m)^ +70000  levels/b\.core$")
        rc, out = cli("list", archive, "--json")
        self.assertEqual([(e["name"], e["size"]) for e in json.loads(out)], [(n, len(d)) for n, d in FILES])
        self.assertEqual(cli("cat", archive, "levels/a.core"), (0, FILES[0][1].decode()))
        self.assertEqual(cli("cat", archive, "nope")[0], 1)
        rc, out = cli("extract", archive, os.path.join(self.dir.name, "x"))
        self.assertIn("extracted 4 entries", out)
        sums = self.path("sums.json")
        rc, out = cli("extract", archive, os.path.join(self.dir.name, "y"), "--only", "levels/*", "--only", "*.txt",
                      "--sha256", sums)
        self.assertIn("extracted 3 entries", out)
        self.assertEqual(json.loads(self.bytes_of(sums))[1],
                         {"name": "levels/b.core", "size": len(NOISE), "sha256": hashlib.sha256(NOISE).hexdigest()})
        self.assertEqual(cli("info", self.path("missing"))[0], 2)
        with open(self.path("junk"), "wb") as stream:
            stream.write(b"junk")
        self.assertEqual(cli("info", self.path("junk"))[0], 2)


if __name__ == "__main__":
    unittest.main()
