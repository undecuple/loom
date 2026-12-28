"""The scrub gate: clean synthetic trees pass, each planted fault fails (negative controls), options are checked.

Faults are built from fragments, so this file does not trip the gate itself. The private words of --public are made
up here: a real list lives outside every repository, and no test reads one."""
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
# A made-up private-word list in the list's format: case-insensitive, one pattern with exact case.
WORDS = ("# made-up words\n"
         "\n"
         "\\bzorblat\\b  # a made-up machine\n"
         "\\bflim ?[12]\\b  # made-up numbered names\n"
         "\\b[a-z0-9]+-wombat\\b  # made-up session names\n"
         "(?-i:\\bQX\\b)  # made-up initials, exact case\n")


def gate(*args, env=None):
    """Runs the gate with an environment that can't reach a real private-word list: only what env names."""
    clean = {k: v for k, v in os.environ.items() if k not in ("LOOM_PRIVATE_WORDS", "XDG_CONFIG_HOME", "HOME")}
    clean.update({"HOME": os.devnull}, **(env or {}))
    res = subprocess.run([sys.executable, "-I", GATE] + list(args), capture_output=True, text=True, env=clean)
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
        self.words = self.write(None, WORDS, "words.txt")
        self.public = ("--public", "--words", self.words)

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

    def test_public_wording(self):
        # Each planted word of the list fails with --public and passes without it (the rule is opt-in).
        planted = {"machine": "booked on ZORB" + "LAT", "numbered": "built on fl" + "im2",
                   "session": "sent to kz9-wom" + "bat", "initials": "asked Q" + "X"}
        for what, text in planted.items():
            for rel in ("docs/history.md", "native/entry.c"):
                with self.subTest(what=what, rel=rel):
                    path = os.path.join(self.tree, rel)
                    with open(path, encoding="utf-8") as f:
                        before = f.read()
                    self.expect_fail(rel, "\n" + text + "\n", "W", *self.public)
                    rc, out = gate("--root", self.tree, "--walk")
                    self.assertEqual(rc, 0, out)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(before)

    def test_public_word_in_a_path_fails(self):
        for rel in ("docs/zorb" + "lat.md", "zorb" + "lat/x.txt"):  # a file name, a folder name; the text is clean
            with self.subTest(rel=rel):
                self.expect_fail(rel, "fine\n", "W", *self.public)
                rc, out = gate("--root", self.tree, "--walk")
                self.assertEqual(rc, 0, out)
                os.unlink(os.path.join(self.tree, rel))

    def test_public_pass_says_how_many_patterns(self):
        rc, out = gate("--root", self.tree, "--walk", *self.public)
        self.assertEqual(rc, 0, out)
        self.assertIn("6 files, 0 findings, 4 private-word patterns: PASS", out)

    def test_public_exact_case_pattern(self):
        self.write("tools/build.py", "\nqx = layout['qx']\n")
        rc, out = gate("--root", self.tree, "--walk", *self.public)
        self.assertEqual(rc, 0, out)
        self.expect_fail("tools/build.py", "\n# asked Q" + "X\n", "W", *self.public)

    def no_list(self, *args, env=None, why="no private-word list"):
        rc, out = gate("--root", self.tree, "--walk", "--public", *args, env=env)
        self.assertEqual(rc, 2, out)
        self.assertIn(why, out)
        self.assertNotIn("PASS", out)

    def test_public_without_a_list_fails(self):
        gone = os.path.join(self.tmp, "gone.txt")
        self.no_list("--words", gone)
        self.no_list("--words", "")
        self.no_list(env={"LOOM_PRIVATE_WORDS": gone})
        self.no_list(env={"XDG_CONFIG_HOME": os.path.join(self.tmp, "config")})
        self.no_list(env={"HOME": os.path.join(self.tmp, "home")})

    def test_public_empty_list_fails(self):
        for text in ("", "\n\n", "# only a comment\n"):
            with self.subTest(text=text):
                empty = os.path.join(self.tmp, "empty.txt")
                with open(empty, "w", encoding="utf-8") as f:
                    f.write(text)
                self.no_list("--words", empty, why="is empty")

    def test_public_bad_list_fails(self):
        for text in ("zorblat\n", "( # unbalanced\n", "zorblat  # fine\nflim\n"):
            with self.subTest(text=text):
                bad = os.path.join(self.tmp, "bad.txt")
                with open(bad, "w", encoding="utf-8") as f:
                    f.write(text)
                self.no_list("--words", bad, why="bad.txt:")

    def test_public_list_with_a_byte_order_mark_still_matches(self):
        # A mark glued to the first pattern would make it match nothing.
        marked = self.write(None, "\ufeff\\bzorblat\\b  # first line\n", "marked.txt")
        self.expect_fail("native/entry.c", "\n// zorblat\n", "W", "--public", "--words", marked)

    def test_public_list_inside_the_tree_fails(self):
        inside = self.write("words.txt", WORDS)
        self.no_list("--words", inside, why="outside the scanned tree")
        link = os.path.join(self.tmp, "link.txt")
        os.symlink(inside, link)
        self.no_list("--words", link, why="outside the scanned tree")

    def test_public_list_places(self):
        # --words, else LOOM_PRIVATE_WORDS, else XDG_CONFIG_HOME, else ~/.config; each alone finds the word.
        self.write("native/entry.c", "\n// zorblat\n")
        xdg, home = os.path.join(self.tmp, "config"), os.path.join(self.tmp, "home")
        other = self.write(None, "\\bnothing-here\\b  # matches no file\n", "other.txt")
        for base in (xdg, os.path.join(home, ".config")):
            os.makedirs(os.path.join(base, "loom"))
            shutil.copy(self.words, os.path.join(base, "loom", "private-words.txt"))
        for what, args, env in (("argument", ("--words", self.words), {"LOOM_PRIVATE_WORDS": other}),
                                ("variable", (), {"LOOM_PRIVATE_WORDS": self.words}),
                                ("xdg", (), {"XDG_CONFIG_HOME": xdg}),
                                ("home", (), {"HOME": home})):
            with self.subTest(what=what):
                rc, out = gate("--root", self.tree, "--walk", "--public", *args, env=env)
                self.assertEqual(rc, 1, out)
                self.assertIn("SCRUB W native/entry.c", out)
        rc, out = gate("--root", self.tree, "--walk", "--public",
                       env={"LOOM_PRIVATE_WORDS": other, "XDG_CONFIG_HOME": xdg})
        self.assertEqual(rc, 0, "the variable comes before the config folder:\n" + out)

    def test_words_without_public_is_bad_usage(self):
        rc, out = gate("--root", self.tree, "--walk", "--words", self.words)
        self.assertEqual(rc, 2, out)
        self.assertIn("--public", out.splitlines()[-1])

    def test_public_wording_allow(self):
        self.write("docs/notes.md", "\nasked Q" + "X\n")
        allow = self.write(None, "W docs/notes.md  # a test exception\n", "allow.txt")
        rc, out = gate("--root", self.tree, "--walk", *self.public, "--allow", allow)
        self.assertEqual(rc, 0, out)

    def test_allow_removed_lines_only(self):
        # A patch that rewords upstream text quotes it in its removed lines; its added lines are still checked.
        word = "Q" + "X"
        patch = ("Rewords a comment.\n\n--- a/x.c\n+++ b/x.c\n@@ -1 +1 @@\n-/* the same " + word + " does */\n"
                 "+/* the same policy module does */\n")
        self.write("lift/patches/9000-reword.patch", patch)
        allow = self.write(None, "W lift/patches/*.patch removed-lines  # quotes upstream\n", "allow.txt")
        rc, out = gate("--root", self.tree, "--walk", *self.public, "--allow", allow)
        self.assertEqual(rc, 0, out)
        # Negative control: the same word on an added line, or in the description, is still a finding.
        for bad in ("+/* asked the " + word + " */\n", "Asked the " + word + ".\n"):
            with self.subTest(bad=bad):
                os.remove(os.path.join(self.tree, "lift/patches/9000-reword.patch"))
                self.write("lift/patches/9000-reword.patch", patch + bad if bad.startswith("+") else bad + patch)
                rc, out = gate("--root", self.tree, "--walk", *self.public, "--allow", allow)
                self.assertEqual(rc, 1, out)
                self.assertIn("9000-reword.patch", out)
        # The same file without the scope is fully exempt (the old behaviour), and N takes no scope.
        os.remove(os.path.join(self.tree, "lift/patches/9000-reword.patch"))
        self.write("lift/patches/9000-reword.patch", patch + "+/* asked the " + word + " */\n")
        whole = self.write(None, "W lift/patches/*.patch  # whole file\n", "allow-whole.txt")
        self.assertEqual(gate("--root", self.tree, "--walk", *self.public, "--allow", whole)[0], 0)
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
