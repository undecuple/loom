"""Unit tests for Weft's tools: the synthetic disc, the lifter, the level step and the probe checker. Standard library
only; the end-to-end build and Godot run are in run_test.sh."""
import contextlib
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WEFT = os.path.dirname(HERE)
sys.path.insert(0, WEFT)
sys.path.insert(0, os.path.join(WEFT, "tools"))
import lift_ppc  # noqa: E402
import make_disc  # noqa: E402


def run(*argv):
    p = subprocess.run([sys.executable, "-I", *argv], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


class Disc(unittest.TestCase):
    def test_the_disc_matches_the_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                make_disc.main([tmp])
            with open(os.path.join(WEFT, "manifest.json")) as f:
                manifest = json.load(f)
            for entry in manifest["files"]:
                with open(os.path.join(tmp, entry["path"]), "rb") as f:
                    blob = f.read()
                self.assertEqual((len(blob), hashlib.sha256(blob).hexdigest()), (entry["size"], entry["sha256"]),
                                 entry["path"])

    def test_encoding_and_model_agree_on_hand_values(self):
        self.assertEqual(make_disc.encode(("li", 3, -1)), 0x3860FFFF)
        self.assertEqual(make_disc.encode(("add", 3, 4, 5)), 0x7C642A14)
        self.assertEqual(make_disc.encode(("rlwinm", 3, 4, 8, 0, 23)), 0x5483402E)
        self.assertEqual(make_disc.model([("rlwinm", 3, 3, 8, 0, 23)], 0x11223344), 0x22334400)
        self.assertEqual(make_disc.model([("addis", 3, 3, -1)], 0), 0xFFFFFFFFFFFF0000)
        self.assertEqual(make_disc.model([("mulli", 3, 3, -2)], 3), (-6) & make_disc.M64)


class Lifter(unittest.TestCase):
    def lift(self, elf):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "e.elf")
            with open(path, "wb") as f:
                f.write(elf)
            return run(os.path.join(WEFT, "tools", "lift_ppc.py"), path, os.path.join(tmp, "out"))

    def test_lifts_every_function(self):
        funcs = lift_ppc.lift(make_disc.eboot())
        self.assertEqual(len(funcs), make_disc.FUNCTIONS)
        self.assertEqual(funcs[0][0], make_disc.TEXT_VA)
        self.assertEqual(sum(len(f) for f in make_disc.program()),
                         sum(1 for _, lines in funcs for line in lines if line.startswith("  /* ")))

    def test_refuses_an_unknown_instruction_naming_its_address(self):
        elf = bytearray(make_disc.eboot())
        struct.pack_into(">I", elf, make_disc.TEXT_OFF + 8, 0x7C0004AC)   # sync
        rc, out = self.lift(bytes(elf))
        self.assertEqual(rc, 1)
        self.assertIn("0x00010008: can't lift 0x7c0004ac", out)

    def test_refuses_what_is_not_a_ppc64_executable(self):
        elf = bytearray(make_disc.eboot())
        elf[18:20] = b"\x00\x3e"                                            # x86-64
        rc, out = self.lift(bytes(elf))
        self.assertEqual((rc, "not a PowerPC64 executable" in out), (2, True))
        rc, out = self.lift(b"plain text")
        self.assertEqual(rc, 2)

    def test_refuses_an_entry_outside_the_text(self):
        elf = bytearray(make_disc.eboot())
        struct.pack_into(">I", elf, make_disc.DATA_OFF + 4, make_disc.DATA_VA)
        rc, out = self.lift(bytes(elf))
        self.assertEqual((rc, "not in an executable segment" in out), (2, True))

    def test_wrapping_rlwinm_mask(self):
        lines = lift_ppc.lift_one(make_disc.encode(("rlwinm", 3, 3, 0, 28, 3)), 0x10000)
        self.assertIn("0xf000000ff000000full", lines[0])


class Level(unittest.TestCase):
    def test_refuses_an_archive_without_a_level(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(WEFT)), "pack", "psarc"))
        import psarc
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "data.psarc")
            psarc.build(path, [("other.txt", b"x")], raw_names=("", "other.txt"))
            rc, out = run(os.path.join(WEFT, "tools", "unpack_level.py"), path, os.path.join(tmp, "out"))
            self.assertEqual((rc, "no level/pillars.json" in out), (1, True))


class Probe(unittest.TestCase):
    def test_the_checker_catches_one_wrong_value(self):
        sys.path.insert(0, HERE)
        import check_probe
        lines = check_probe.expected()
        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, "good.txt")
            with open(good, "w") as f:
                f.write("\n".join(lines) + "\n")
            self.assertEqual(run(os.path.join(HERE, "check_probe.py"), good)[0], 0)
            i = next(k for k, line in enumerate(lines) if line.startswith("f3 "))
            lines[i] = lines[i].rsplit(" ", 1)[0] + " 0"
            bad = os.path.join(tmp, "bad.txt")
            with open(bad, "w") as f:
                f.write("\n".join(lines) + "\n")
            rc, out = run(os.path.join(HERE, "check_probe.py"), bad)
            self.assertEqual((rc, "1 lines differ" in out), (1, True))


if __name__ == "__main__":
    unittest.main()
