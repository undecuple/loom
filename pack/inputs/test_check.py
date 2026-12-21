"""Synthetic checks for check.py. Run: python3 -m unittest discover -s pack/inputs"""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check  # noqa: E402


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = os.path.join(self.dir.name, "supplied")
        self.files = {"DATA/a.bin": b"alpha" * 1000, "DATA/sub/b.bin": bytes(range(256)) * 9, "c.txt": b"gamma\n"}
        for rel, body in self.files.items():
            self.write(rel, body)

    def write(self, rel, body):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as stream:
            stream.write(body)

    def manifest(self, **extra):
        files = [{"path": rel, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
                 for rel, body in self.files.items()]
        data = {"title": "synthetic", "files": files, **extra}
        path = os.path.join(self.dir.name, "manifest.json")
        with open(path, "w") as stream:
            json.dump(data, stream)
        return path

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = check.main(list(args))
        return status, out.getvalue(), err.getvalue()

    def test_matching_folder_passes(self):
        report_path = os.path.join(self.dir.name, "r.json")
        status, out, _ = self.run_cli("check", self.manifest(), self.root, "--json", report_path)
        self.assertEqual(status, 0)
        self.assertIn("PASS (3 of 3", out)
        with open(report_path) as stream:
            self.assertTrue(json.load(stream)["pass"])

    def test_missing_size_and_hash_failures(self):
        manifest = self.manifest()
        os.remove(os.path.join(self.root, "c.txt"))
        self.write("DATA/a.bin", b"alpha" * 999)
        self.write("DATA/sub/b.bin", bytes(255 - i for i in range(256)) * 9)
        status, out, _ = self.run_cli("check", manifest, self.root)
        self.assertEqual(status, 1)
        self.assertIn("c.txt: missing", out)
        self.assertIn("DATA/a.bin: size differs; size 4995, expected 5000", out)
        self.assertIn("DATA/sub/b.bin: hash differs", out)

    def test_optional_missing_is_a_note(self):
        self.files["extra/opt.dat"] = b"x"
        path = self.manifest()
        with open(path) as stream:
            data = json.load(stream)
        data["files"][-1]["optional"] = True
        with open(path, "w") as stream:
            json.dump(data, stream)
        status, out, _ = self.run_cli("check", path, self.root)
        self.assertEqual(status, 0)
        self.assertIn("note extra/opt.dat: missing (optional)", out)

    def test_ignore_case_and_links(self):
        manifest = self.manifest()
        os.rename(os.path.join(self.root, "DATA"), os.path.join(self.root, "data"))
        self.assertEqual(self.run_cli("check", manifest, self.root)[0], 1)
        status, out, _ = self.run_cli("check", manifest, self.root, "--ignore-case")
        self.assertEqual(status, 0)
        self.assertIn("found as data/a.bin", out)
        elsewhere = os.path.join(self.dir.name, "elsewhere.txt")
        os.replace(os.path.join(self.root, "c.txt"), elsewhere)
        os.symlink(elsewhere, os.path.join(self.root, "c.txt"))
        status, out, _ = self.run_cli("check", manifest, self.root, "--ignore-case")
        self.assertEqual(status, 0)
        self.assertIn("c.txt: ok; through a link", out)

    def test_extras_fail_only_when_strict(self):
        manifest = self.manifest()
        self.write("stray.bin", b"?")
        status, out, _ = self.run_cli("check", manifest, self.root)
        self.assertEqual(status, 0)
        self.assertIn("note 1 file(s) not in the manifest, e.g. stray.bin", out)
        self.assertEqual(self.run_cli("check", manifest, self.root, "--strict")[0], 1)

    def test_make_round_trip(self):
        out_path = os.path.join(self.dir.name, "made.json")
        self.assertEqual(self.run_cli("make", self.root, "--out", out_path, "--title", "t")[0], 0)
        with open(out_path) as stream:
            made = json.load(stream)
        self.assertEqual(sorted(f["path"] for f in made["files"]), sorted(self.files))
        self.assertEqual(self.run_cli("check", out_path, self.root, "--strict")[0], 0)

    def test_bad_manifests_exit_2(self):
        good = {"path": "c.txt", "size": 6, "sha256": hashlib.sha256(b"gamma\n").hexdigest()}
        cases = {
            "unsafe": [dict(good, path="../c.txt")],
            "absolute": [dict(good, path="/etc/passwd")],
            "duplicate": [good, dict(good, path="C.TXT")],
            "hex": [dict(good, sha256="ABC")],
            "size": [dict(good, size=-1)],
            "empty": [],
        }
        for name, files in cases.items():
            path = os.path.join(self.dir.name, f"{name}.json")
            with open(path, "w") as stream:
                json.dump({"files": files}, stream)
            status, _, err = self.run_cli("check", path, self.root)
            self.assertEqual(status, 2, name)
            self.assertTrue(err.startswith("inputs: "), name)
        self.assertEqual(self.run_cli("check", self.manifest(), os.path.join(self.dir.name, "nope"))[0], 2)


    def test_encrypted_containers_are_named(self):
        manifest = self.manifest()
        for rel, magic, label in (("DATA/a.bin", b"SCE\x00", "SELF/SPRX"), ("DATA/sub/b.bin", b"NPD\x00", "EDAT/SDAT"),
                                  ("c.txt", b"\x7fPKG", "PKG")):
            self.write(rel, magic + b"\x00" * 60)
        report_path = os.path.join(self.dir.name, "r.json")
        status, out, _ = self.run_cli("check", manifest, self.root, "--json", report_path)
        self.assertEqual(status, 1)
        self.assertIn("DATA/a.bin: encrypted; this is an encrypted SELF/SPRX (SCE header); supply your own", out)
        self.assertIn("EDAT/SDAT", out)
        self.assertIn("PKG package", out)
        with open(report_path) as stream:
            rows = {r["path"]: r for r in json.load(stream)["files"]}
        self.assertEqual(rows["DATA/a.bin"]["status"], "encrypted")
        self.assertIn("SELF", rows["DATA/a.bin"]["container"])

    def test_matching_file_is_not_second_guessed(self):
        # A manifest may list a container a port reads as it is: a match is a match, whatever the header.
        self.files["c.txt"] = b"SCE\x00" + b"\x01" * 12
        self.write("c.txt", self.files["c.txt"])
        status, out, _ = self.run_cli("check", self.manifest(), self.root)
        self.assertEqual(status, 0, out)

    def test_plain_mismatch_is_not_called_encrypted(self):
        manifest = self.manifest()
        self.write("c.txt", b"SCE")  # too short for a header, and not one
        self.write("DATA/a.bin", b"\x7fELF" + b"\x00" * 4996)  # a decrypted ELF of the right size, wrong hash
        status, out, _ = self.run_cli("check", manifest, self.root)
        self.assertEqual(status, 1)
        self.assertIn("c.txt: size differs", out)
        self.assertIn("DATA/a.bin: hash differs", out)
        self.assertNotIn("encrypted", out)

    def test_make_refuses_encrypted_containers(self):
        self.write("USRDIR/EBOOT.BIN", b"SCE\x00" + b"\x00" * 28)
        status, out, err = self.run_cli("make", self.root)
        self.assertEqual(status, 2)
        self.assertIn("USRDIR/EBOOT.BIN (encrypted SELF/SPRX", err)
        self.assertEqual(out, "")
        status, out, _ = self.run_cli("make", self.root, "--allow-encrypted")
        self.assertEqual(status, 0)
        self.assertIn("USRDIR/EBOOT.BIN", out)


if __name__ == "__main__":
    unittest.main()
