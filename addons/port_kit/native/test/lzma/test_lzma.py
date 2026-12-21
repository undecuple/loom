"""pk_lzma against Python's lzma (liblzma): bit-exact output for alone streams across properties, dictionary sizes,
known and unknown sizes and chunkings, the must-fail cases, and a fuzz pass over truncated and garbled streams.
LZMA_DRIVER names the driver binary (run_test.sh builds it with AddressSanitizer and UBSan). A driver that ends
without its status line, or with an exit code that disagrees with it (a sanitizer's), fails with its exit code and
the end of its stderr."""
import lzma
import os
import random
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lzma_synth  # noqa: E402

DRIVER = os.environ.get("LZMA_DRIVER")
OK, ERR_PROPS, ERR_LIMIT, ERR_DATA, ERR_DIST, ERR_SIZE, ERR_TRUNC = 1, -1, -2, -3, -4, -5, -6


def payloads():
    rng = random.Random(1220)
    words = [b"loom", b"weft", b"warp", b"shuttle", b"heddle", b"reed", b"bobbin", b" ", b"\n"]
    text = b"".join(rng.choice(words) for _ in range(40000))
    noise = bytes(rng.randrange(256) for _ in range(20000))
    block = bytes(rng.randrange(256) for _ in range(3000))
    mixed = (block + text[:5000]) * 6 + noise[:4000] + block
    return {"empty": b"", "one": b"Q", "zeros": bytes(150000), "text": text, "noise": noise, "mixed": mixed,
            "counter": b"".join(struct.pack("<I", i * 7) for i in range(30000))}


def compress(data, lc=3, lp=0, pb=2, dict_size=1 << 16, preset=6):
    return lzma.compress(data, format=lzma.FORMAT_ALONE,
                         filters=[{"id": lzma.FILTER_LZMA1, "preset": preset, "lc": lc, "lp": lp, "pb": pb,
                                   "dict_size": dict_size}])


def with_size(stream, size):
    return stream[:5] + struct.pack("<Q", size) + stream[13:]


class DriverError(AssertionError):
    pass


STDERR_LIMIT = 2000


def run_driver(command, timeout=120):
    """Run the driver; (status, fields, stdout) from its "status=S in=N out=M" line. The exit code must agree: 0 for
    OK, 1 for an error status (the must-fail cases). Anything else raises DriverError with the exit code and the
    last STDERR_LIMIT characters of stderr, instead of a parse error that hides them."""
    p = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    lines = p.stdout.splitlines()
    fields = {}
    if lines and lines[0].startswith("status="):
        fields = dict(kv.split("=", 1) for kv in lines[0].split() if "=" in kv)
    try:
        status = int(fields["status"])
        int(fields["in"])
        int(fields["out"])
    except (KeyError, ValueError):
        status = None
    if status is None or p.returncode != (0 if status == OK else 1):
        err = p.stderr.strip()
        if len(err) > STDERR_LIMIT:
            err = "..." + err[-STDERR_LIMIT:]
        what = "no status line" if status is None else f"status {status}"
        raise DriverError(f"lzma driver: {what}, exit {p.returncode}; stdout: {p.stdout.strip()[:200]!r}; "
                          f"stderr: {err or '(empty)'}")
    return status, fields, p.stdout, p.stderr


@unittest.skipUnless(DRIVER, "set LZMA_DRIVER (run_test.sh builds it)")
class Lzma(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def decode(self, stream, in_chunk=1 << 20, out_chunk=1 << 20, *extra):
        Lzma.n += 1
        src = os.path.join(self.tmp.name, f"s{Lzma.n}.lzma")
        dst = os.path.join(self.tmp.name, f"s{Lzma.n}.out")
        with open(src, "wb") as f:
            f.write(stream)
        status, fields, stdout, stderr = run_driver([DRIVER, src, dst, str(in_chunk), str(out_chunk),
                                                     *map(str, extra)])
        self.assertNotIn("ERROR: AddressSanitizer", stderr)
        self.assertNotIn("runtime error", stderr)
        self.assertNotIn("no progress", stdout)
        with open(dst, "rb") as f:
            out = f.read()
        return status, out, int(fields["in"]), stdout

    def exact(self, data, stream, *chunkings):
        for ic, oc in chunkings or [(1 << 20, 1 << 20)]:
            status, out, used, msg = self.decode(stream, ic, oc)
            self.assertEqual(status, OK, f"chunks {ic}/{oc}: {msg}")
            self.assertEqual(out, data, f"chunks {ic}/{oc}")
            self.assertEqual(used, len(stream), f"chunks {ic}/{oc}: stream length")

    # ------------------------------------------------------------------------------------------ bit-exact
    def test_payloads_unknown_size_with_end_marker(self):
        for name, data in payloads().items():
            with self.subTest(name):
                self.exact(data, compress(data), (1 << 20, 1 << 20), (1, 1), (7, 3), (20, 1), (4097, 65536))

    def test_known_size(self):
        for name, data in payloads().items():
            with self.subTest(name):
                self.exact(data, with_size(compress(data), len(data)), (1 << 20, 1 << 20), (3, 5))

    def test_properties(self):
        data = payloads()["mixed"]
        # liblzma's encoder caps lc + lp at 4, so only those are cross-checked (the decoder takes the full range).
        for lc, lp, pb in [(0, 0, 0), (3, 0, 2), (4, 0, 4), (0, 4, 0), (1, 3, 1), (2, 2, 3)]:
            with self.subTest(lc=lc, lp=lp, pb=pb):
                stream = compress(data, lc, lp, pb)
                self.assertEqual(stream[0], (pb * 5 + lp) * 9 + lc)
                self.exact(data, stream, (1 << 20, 1 << 20), (13, 11))

    def test_dictionary_sizes_and_presets(self):
        data = payloads()["mixed"] + payloads()["text"][:60000]
        for dict_size in (4096, 1 << 16, 3 << 18, 1 << 24):
            for preset in (0, 6, 9 | lzma.PRESET_EXTREME):
                with self.subTest(dict_size=dict_size, preset=preset):
                    self.exact(data, compress(data, dict_size=dict_size, preset=preset), (1 << 20, 1 << 20), (64, 1))

    def test_raw_data_with_outside_properties(self):
        data = payloads()["text"][:30000]
        stream = compress(data)
        props, dict_size = stream[0], struct.unpack_from("<I", stream, 1)[0]
        status, out, _, msg = self.decode(stream[13:], 1 << 20, 1 << 20, "--raw", props, dict_size, len(data))
        self.assertEqual((status, out), (OK, data), msg)
        status, out, _, msg = self.decode(stream[13:], 5, 9, "--raw", props, dict_size, 2 ** 64 - 1)
        self.assertEqual((status, out), (OK, data), msg)

    def test_known_size_streams_without_an_end_marker(self):
        # Streams that stop at their declared size, as game data often stores them. The last symbols can decode
        # from bytes the range coder already holds, so the input may run out a few output bytes before the size is
        # reached.
        rng = random.Random(20261221)
        streams = []
        for k in range(60):
            plain = bytes(rng.choice(b"abcdefghij klmnop") for _ in range(200 + 37 * k))
            streams.append((plain, lzma_synth.oracle_check(lzma_synth.encode(plain), plain)))
        failed = []
        for plain, stream in streams:
            props, dict_size = stream[0], struct.unpack_from("<I", stream, 1)[0]
            for args in ((stream[13:], 1 << 20, 1 << 20, "--raw", props, dict_size, len(plain)),
                         (stream[13:], 1, 7, "--raw", props, dict_size, len(plain)),
                         (stream, 1 << 20, 1 << 20)):
                status, out, used, msg = self.decode(*args)
                if (status, out, used) != (OK, plain, len(args[0])):
                    failed.append(f"{len(plain)} bytes, chunks {args[1]}/{args[2]}: {msg.strip()}")
        self.assertFalse(failed, f"{len(failed)} of {3 * len(streams)} decodes fail: " + "; ".join(failed[:3]))
        for plain, stream in streams:                   # a real cut still fails, one byte short
            props, dict_size = stream[0], struct.unpack_from("<I", stream, 1)[0]
            status, _, _, msg = self.decode(stream[13:-1], 1 << 20, 1 << 20, "--raw", props, dict_size, len(plain))
            self.assertEqual(status, ERR_TRUNC, f"{len(plain)} bytes: {msg}")

    def test_decode_all_exact_capacity(self):
        for data in (payloads()["text"][:12345], b"", b"Q"):
            for stream in (compress(data), with_size(compress(data), len(data))):
                status, out, _, msg = self.decode(stream, 0, len(data), "--all")
                self.assertEqual((status, out), (OK, data), msg)
        data = payloads()["text"][:12345]
        status, _, _, msg = self.decode(compress(data), 0, len(data) - 1, "--all")
        self.assertEqual(status, ERR_SIZE, msg)

    def test_trailing_input_is_handed_back(self):
        data = payloads()["text"][:5000]
        stream = compress(data)
        for ic in (1 << 20, 3):
            status, out, used, msg = self.decode(stream + b"\x00garbage after the stream", ic, 1 << 20)
            self.assertEqual((status, out, used), (OK, data, len(stream)), msg)

    # ------------------------------------------------------------------------------------------ must fail
    def test_bad_properties_byte(self):
        stream = compress(payloads()["text"][:4000])
        for props in (225, 0xFF):
            status, out, _, msg = self.decode(bytes([props]) + stream[1:])
            self.assertEqual((status, out), (ERR_PROPS, b""), msg)
            self.assertIn(f"properties byte 0x{props:02x}", msg)

    def test_valid_but_wrong_properties(self):
        data = payloads()["text"][:20000]
        stream = with_size(compress(data), len(data))
        for props in (stream[0] + 1, stream[0] + 9, stream[0] + 45):
            status, out, _, msg = self.decode(bytes([props]) + stream[1:])
            self.assertLess(status, 0, f"props 0x{props:02x} decoded silently: {msg}")

    def test_declared_size_too_small_or_too_large(self):
        data = payloads()["mixed"]
        stream = compress(data)
        status, _, _, msg = self.decode(with_size(stream, len(data) - 1))
        self.assertEqual(status, ERR_SIZE, msg)
        self.assertIn("past the declared size", msg)
        status, _, _, msg = self.decode(with_size(stream, len(data) + 1))
        self.assertEqual(status, ERR_SIZE, msg)
        self.assertIn("end marker comes before the declared size", msg)

    def test_dictionary_one_byte_too_small(self):
        rng = random.Random(7)
        block = bytes(rng.randrange(256) for _ in range(8192))
        data = block + block
        stream = with_size(compress(data, dict_size=8192), len(data))
        self.exact(data, stream)
        status, _, _, msg = self.decode(stream[:1] + struct.pack("<I", 8191) + stream[5:])
        self.assertEqual(status, ERR_DIST, msg)
        self.assertIn("8192 bytes back reaches past the declared 8191-byte dictionary", msg)

    def test_dictionary_above_the_limit(self):
        stream = compress(b"abc" * 100, dict_size=1 << 24)
        status, _, _, msg = self.decode(stream, 1 << 20, 1 << 20, "--max-dict", 1 << 20)
        self.assertEqual(status, ERR_LIMIT, msg)

    def test_every_bit_flip_in_the_tail_fails(self):
        # The last bytes hold the end marker's distance bits and the range coder's flush. Each flip must fail: most
        # corrupt the marker itself; the rest leave the range coder unclean at the marker.
        data = payloads()["text"][:4000]
        base = compress(data)
        unclean = 0
        for at in range(len(base) - 3, len(base)):
            for b in range(8):
                stream = bytearray(base)
                stream[at] ^= 1 << b
                status, _, _, msg = self.decode(bytes(stream))
                self.assertLess(status, 0, f"flip of bit {b} at {at} decoded silently: {msg}")
                unclean += "not clean at the end marker" in msg
        self.assertGreater(unclean, 0, "no flip reached the clean-end check")

    def test_first_range_byte_not_zero(self):
        stream = bytearray(compress(b"hello" * 50))
        stream[13] = 1
        self.assertEqual(self.decode(bytes(stream))[0], ERR_DATA)

    def test_every_truncation_fails(self):
        data = payloads()["mixed"][:3000]
        for stream in (compress(data), with_size(compress(data), len(data))):
            for cut in list(range(0, 40)) + list(range(40, len(stream), 37)) + [len(stream) - 1]:
                for ic in (1 << 20, 1):
                    status, _, _, msg = self.decode(stream[:cut], ic, 1 << 20)
                    self.assertLess(status, 0, f"cut at {cut} of {len(stream)}, chunk {ic}: {msg}")

    # ------------------------------------------------------------------------------------------ fuzz
    def test_fuzz_garbled_streams_never_crash_or_overrun(self):
        rng = random.Random(20261220)
        data = payloads()["mixed"][:6000]
        base = with_size(compress(data), len(data))
        silent = 0
        for i in range(300):
            s = bytearray(base)
            kind = i % 4
            if kind == 0:
                for _ in range(rng.randrange(1, 4)):
                    s[rng.randrange(13, len(s))] ^= 1 << rng.randrange(8)
            elif kind == 1:
                s[13 + rng.randrange(len(s) - 13):] = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 64)))
            elif kind == 2:
                s = s[:13] + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 4000)))
            else:
                s = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 300)))
            status, out, _, msg = self.decode(bytes(s), rng.choice([1, 5, 1 << 20]), rng.choice([1, 7, 1 << 20]))
            self.assertIn(status, (OK, ERR_PROPS, ERR_LIMIT, ERR_DATA, ERR_DIST, ERR_SIZE, ERR_TRUNC), msg)
            if status == OK:
                silent += 1
                self.assertEqual(len(out), len(data), "a clean end must still give the declared size")
        self.assertLess(silent, 5, f"{silent} garbled streams decoded cleanly")


# Fake drivers for the helper's own checks: scripts run by this Python, so no build is needed. argv: IN OUT ...
FAKE = {
    "stderr only": "sys.stderr.write('==1==ERROR: LeakSanitizer: fatal error\\n' * 400)\nsys.exit(1)\n",
    "silent crash": "sys.exit(23)\n",
    "status then sanitizer": "open(sys.argv[2], 'wb').close()\nprint('status=1 in=5 out=0')\n"
                             "sys.stderr.write('LeakSanitizer: detected memory leaks\\n')\nsys.exit(23)\n",
    "garbled status": "print('status=x in=5')\nsys.exit(1)\n",
    "ok": "open(sys.argv[2], 'wb').write(b'hello')\nprint('status=1 in=18 out=5')\n",
    "must-fail": "open(sys.argv[2], 'wb').close()\nprint('status=-6 in=9 out=0')\nprint('the stream ends early')\n"
                 "sys.exit(1)\n",
}


class DriverProtocol(unittest.TestCase):
    """The decode helper against fake drivers: a driver that never wrote its status line, or whose exit code
    disagrees with it, fails with its exit code and stderr; the exit-1 must-fail cases still return their status."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def decode_with(self, name):
        path = os.path.join(self.tmp.name, name.replace(" ", "_"))
        with open(path, "w") as f:
            f.write(f"#!{sys.executable} -I\nimport sys\n" + FAKE[name])
        os.chmod(path, 0o755)
        case = Lzma("test_known_size")                 # its decode helper, run here even without LZMA_DRIVER
        case.tmp = self.tmp
        Lzma.n = getattr(Lzma, "n", 0)
        with unittest.mock.patch.object(sys.modules[__name__], "DRIVER", path):
            return case.decode(b"\x5d\0\0\1\0")

    def test_stderr_only_driver_names_exit_and_stderr(self):
        with self.assertRaises(AssertionError) as caught:
            self.decode_with("stderr only")
        text = str(caught.exception)
        self.assertIn("no status line, exit 1", text)
        self.assertIn("LeakSanitizer: fatal error", text)
        self.assertLess(len(text), STDERR_LIMIT + 400, "stderr is bounded")

    def test_silent_crash_and_disagreeing_exit(self):
        for name, expect in (("silent crash", "no status line, exit 23"),
                             ("status then sanitizer", "status 1, exit 23"),
                             ("garbled status", "no status line, exit 1")):
            with self.subTest(name):
                with self.assertRaises(AssertionError) as caught:
                    self.decode_with(name)
                self.assertIn(expect, str(caught.exception))

    def test_valid_status_lines_pass(self):
        status, out, used, _ = self.decode_with("ok")
        self.assertEqual((status, out, used), (OK, b"hello", 18))
        status, out, _, msg = self.decode_with("must-fail")         # exit 1 with a valid error status
        self.assertEqual((status, out), (ERR_TRUNC, b""))
        self.assertIn("the stream ends early", msg)

if __name__ == "__main__":
    unittest.main()
