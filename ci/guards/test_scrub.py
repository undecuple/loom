"""The scrub gate: clean synthetic trees pass, each planted fault fails (negative controls), options are checked.

Faults are built from fragments, so this file does not trip the gate itself."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scrub  # noqa: E402

GATE = os.path.join(HERE, "scrub.py")
D = "de" + "crypt"
CLEAN = {
    "README.md": "# demo\nThe build takes the player's own files. SHA-256 " + "a" * 64 + "\n",
    "tools/build.py": "import hashlib\n\ndef digest(path):\n    return hashlib.sha256(open(path, 'rb').read())\n",
    "data/inputs.json": '{"name": "game.bin", "sha256": "' + "b" * 64 + '"}\n',
    "native/entry.c": "int entry(void) { return 0; }\n",
    "docs/history.md": "commit " + "c" * 40 + " and md5 " + "d" * 32 + "\n",
    "assets/blob.bin": None,  # binary: skipped
}


def gate(*args):
    res = subprocess.run([sys.executable, "-I", GATE] + list(args), capture_output=True, text=True)
    return res.returncode, res.stdout + res.stderr


class ScrubGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="scrub-test-")
        self.tree = os.path.join(self.tmp, "tree")
        for rel, text in CLEAN.items():
            path = os.path.join(self.tree, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if text is None:
                with open(path, "wb") as f:
                    f.write(b"\0" + bytes(range(256)))
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, rel, text, name="extra.txt"):
        path = os.path.join(self.tmp, name) if rel is None else os.path.join(self.tree, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
        return path

    def expect_fail(self, rel, text, rule, *args):
        self.write(rel, text)
        rc, out = gate("--root", self.tree, "--walk", *args)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"SCRUB {rule} {rel}", out)

    def test_clean_tree_passes(self):
        rc, out = gate("--root", self.tree, "--walk")
        self.assertEqual(rc, 0, out)
        self.assertIn("6 files, 0 findings: PASS", out)

    def test_key_identifier(self):
        self.expect_fail("tools/build.py", "\nstatic_" + "kli" + "censee = bytes(16)\n", "K")

    def test_key_identifier_in_c(self):
        self.expect_fail("native/entry.c", "\nstatic unsigned char np_" + "omac_key[16];\n", "K")

    def test_key_constant(self):
        self.expect_fail("data/inputs.json", "\n# k = 0x" + "0011223344556677" + "8899aabbccddeeff" + "\n", "C")

    def test_byte_table(self):
        self.expect_fail("tools/build.py", "\nT = [" + ", ".join("0x%02x" % i for i in range(16)) + "]\n", "C")

    def test_cipher_import(self):
        self.expect_fail("tools/build.py", "\nfrom Crypto." + "Cipher import AES\n", "D")

    def test_cipher_function(self):
        self.expect_fail("tools/build.py", "\ndef read_" + D + "_block(f):\n    pass\n", "D")

    def test_file_names(self):
        for rel in ("tools/pkg_" + "extract.py", "native/ed" + "at.c", "tools/rpcs3_" + D + ".py",
                    "patches/5002-whatever.patch"):
            with self.subTest(rel=rel):
                self.expect_fail(rel, "# planted\n", "N")
                os.unlink(os.path.join(self.tree, rel))

    def test_key_in_doc(self):
        self.expect_fail("README.md", "\nkey: " + "f" * 32 + "\n", "C")

    def test_docs_may_name_what_was_left_out(self):
        self.write("README.md", "\nThe build has no " + D + "or and no " + "kli" + "cense handling.\n")
        rc, out = gate("--root", self.tree, "--walk")
        self.assertEqual(rc, 0, out)

    def test_hashes_pass(self):
        self.assertEqual(scrub.scan_text("x.json", '"sha256": "' + "a" * 64 + '"', "code"), [])
        self.assertEqual(scrub.scan_text("x.txt", "md5 " + "b" * 32, "code"), [])
        self.assertEqual(scrub.scan_text("x.txt", "commit " + "c" * 40, "code"), [])
        self.assertTrue(scrub.scan_text("x.txt", "v = " + "a" * 64, "code"))

    def test_public_wording_passes_ordinary_words(self):
        # A policy-module field, SIMD lanes, a box mesh, bwrap's new session and a host name in prose all pass.
        self.write("tools/build.py", "\nlayout = {'pm': [], 'images': []}\nlane0 = 1\nbox = BoxMesh()\n"
                                     "args = ['--new-session']\n# the host machine runs one lane per job\n")
        rc, out = gate("--root", self.tree, "--walk", "--public")
        self.assertEqual(rc, 0, out)

    def test_public_wording(self):
        # Each planted internal word fails with --public and passes without it (the rule is opt-in).
        planted = {"P" + "M": "the P" + "M decided", "decision": "asked in a decision bo" + "x",
                   "host": "built on ho" + "st2", "lane": "the la" + "ne2 branch", "coord": "sent to kz3-coo" + "rd",
                   "machine": "booked on card" + "board", "mailbox": "see shared-" + "docs", "queue": "run through gp" + "uq"}
        for what, text in planted.items():
            for rel in ("docs/history.md", "native/entry.c"):
                with self.subTest(what=what, rel=rel):
                    path = os.path.join(self.tree, rel)
                    with open(path, encoding="utf-8") as f:
                        before = f.read()
                    self.expect_fail(rel, "\n" + text + "\n", "W", "--public")
                    rc, out = gate("--root", self.tree, "--walk")
                    self.assertEqual(rc, 0, out)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(before)

    def test_public_initials_are_case_sensitive(self):
        self.assertEqual(scrub.scan_text("x.py", "pm = layout['pm']", "code", public=True), [])
        self.assertTrue(scrub.scan_text("x.py", "# asked the P" + "M", "code", public=True))

    def test_public_wording_allow(self):
        self.write("docs/notes.md", "\nthe P" + "M\n")
        allow = self.write(None, "W docs/notes.md  # a test exception\n", "allow.txt")
        rc, out = gate("--root", self.tree, "--walk", "--public", "--allow", allow)
        self.assertEqual(rc, 0, out)

    def test_allow_removed_lines_only(self):
        # A patch that rewords upstream text quotes it in its removed lines; its added lines are still checked.
        pm = "P" + "M"
        patch = ("Rewords a comment.\n\n--- a/x.c\n+++ b/x.c\n@@ -1 +1 @@\n-/* the same " + pm + " does */\n"
                 "+/* the same policy module does */\n")
        self.write("lift/patches/9000-reword.patch", patch)
        allow = self.write(None, "W lift/patches/*.patch removed-lines  # quotes upstream\n", "allow.txt")
        rc, out = gate("--root", self.tree, "--walk", "--public", "--allow", allow)
        self.assertEqual(rc, 0, out)
        # Negative control: the same word on an added line, or in the description, is still a finding.
        for bad in ("+/* asked the " + pm + " */\n", "Asked the " + pm + ".\n"):
            with self.subTest(bad=bad):
                os.remove(os.path.join(self.tree, "lift/patches/9000-reword.patch"))
                self.write("lift/patches/9000-reword.patch", patch + bad if bad.startswith("+") else bad + patch)
                rc, out = gate("--root", self.tree, "--walk", "--public", "--allow", allow)
                self.assertEqual(rc, 1, out)
                self.assertIn("9000-reword.patch", out)
        # The same file without the scope is fully exempt (the old behaviour), and N takes no scope.
        os.remove(os.path.join(self.tree, "lift/patches/9000-reword.patch"))
        self.write("lift/patches/9000-reword.patch", patch + "+/* asked the " + pm + " */\n")
        whole = self.write(None, "W lift/patches/*.patch  # whole file\n", "allow-whole.txt")
        self.assertEqual(gate("--root", self.tree, "--walk", "--public", "--allow", whole)[0], 0)
        bad = self.write(None, "N lift/patches/*.patch removed-lines  # no scope for names\n", "allow-bad.txt")
        self.assertEqual(gate("--root", self.tree, "--walk", "--allow", bad)[0], 2)

    def test_allow_file(self):
        self.write("tools/build.py", "\nfrom Crypto." + "Cipher import AES\n")
        allow = self.write(None, "D tools/*.py  # a test exception\n", "allow.txt")
        rc, out = gate("--root", self.tree, "--walk", "--allow", allow)
        self.assertEqual(rc, 0, out)
        bad = self.write(None, "D tools/*.py\n", "bad-allow.txt")
        rc, out = gate("--root", self.tree, "--walk", "--allow", bad)
        self.assertEqual(rc, 2, out)

    def test_extra_patterns(self):
        # A port's own excluded files (say, an emulator core it must never ship) and its own key names.
        extra = self.write(None, "N ^cpu_interpreter\\.  # route B: no emulation\n"
                                 "K \\bconsole_root_secret\\b  # this title's key name\n"
                                 "D \\bunwrap_payload\\(  # this title's unwrap routine\n")
        self.write("native/cpu_interpreter.cpp", "// planted\n")
        self.write("native/entry.c", "\nint console_root_secret;\n")
        self.write("tools/build.py", "\nunwrap_payload(x)\n")
        rc, out = gate("--root", self.tree, "--walk", "--extra", extra)
        self.assertEqual(rc, 1, out)
        for line in ("SCRUB N native/cpu_interpreter.cpp", "SCRUB K native/entry.c", "SCRUB D tools/build.py"):
            self.assertIn(line, out)
        rc, out = gate("--root", self.tree, "--walk")
        self.assertEqual(rc, 0, "without --extra these are not findings:\n" + out)

    def test_extra_file_needs_reason_and_valid_regex(self):
        for text in ("N ^foo\n", "C abc  # C is not extendable\n", "N (  # unbalanced\n"):
            with self.subTest(text=text):
                path = self.write(None, text, "x.txt")
                with self.assertRaises(ValueError):
                    scrub.load_extra(path)
                os.unlink(path)

    def test_bad_usage(self):
        self.assertEqual(gate("--root", os.path.join(self.tmp, "missing"))[0], 2)
        self.assertEqual(gate("--root", self.tree, "--walk", "--allow", os.path.join(self.tmp, "none.txt"))[0], 2)
        self.assertEqual(gate("--root", self.tree)[0], 2)  # not a git work tree and no --walk

    def test_git_mode_skips_ignored_files(self):
        subprocess.run(["git", "init", "-q", self.tree], check=True)
        self.write(".gitignore", "local/\n")
        self.write("local/notes.py", "\nfrom Crypto." + "Cipher import AES\n")
        rc, out = gate("--root", self.tree)
        self.assertEqual(rc, 0, out)
        rc, out = gate("--root", self.tree, "--walk")
        self.assertEqual(rc, 1, out)


if __name__ == "__main__":
    unittest.main()
