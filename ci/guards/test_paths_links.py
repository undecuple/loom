"""paths.py, links.py and fixture_revision.py on synthetic git trees, with negative controls."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fixture_revision  # noqa: E402
import links  # noqa: E402
import paths  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class Tree(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="guards-test-")
        self.git("init", "-q")

    def tearDown(self):
        shutil.rmtree(self.root)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True,
                              env=dict(os.environ, **GIT_ENV)).stdout

    def write(self, rel, text=""):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as stream:
            stream.write(text)
        return path

    def cli(self, module, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = module.main(list(args))
        return rc, out.getvalue() + err.getvalue()


class Paths(Tree):
    BAD = ["data/disc.PsArC", "x/EBOOT.ELF", "a.IsO", "save/slot.sav", "art/shot.png", "local/notes.txt",
           "sub/.godot/cache", "tools/__pycache__/m.pyc", ".env", "cfg/.env.local", "lib/port.so", "run.log",
           "scene.glb", "result"]
    GOOD = ["README.md", "tools/check.py", "nix/flake.lock", "docs/local-build.md", "envoy/README.md"]

    def test_clean_tree_passes_and_each_bad_path_fails(self):
        for rel in self.GOOD:
            self.write(rel)
        self.assertEqual(paths.check(self.root), [])
        for rel in self.BAD:
            self.write(rel)
        self.assertEqual(paths.check(self.root), sorted(self.BAD))           # untracked, not ignored
        self.assertEqual(paths.check(self.root, tracked=True), [])           # nothing in the index yet
        self.git("add", "-f", ".")
        self.assertEqual(paths.check(self.root, tracked=True), sorted(self.BAD))

    CASE_BAD = ["Local/a.json", ".GODOT/x", "Result/y", "x.ELF/readme.txt"]

    @staticmethod
    def old_blocked(path, extensions, folders):
        """The rule before every part was checked without case (the control)."""
        parts = path.split("/")
        if any(part in folders or part.lower().startswith(".env") for part in parts):
            return True
        return "." in parts[-1] and parts[-1].rsplit(".", 1)[1].lower() in extensions

    def test_every_part_is_checked_without_case(self):
        self.write("README.md")
        for rel in self.CASE_BAD:
            self.write(rel)
        self.git("add", "-f", ".")
        self.assertEqual(paths.check(self.root, tracked=True), sorted(self.CASE_BAD))
        extensions, folders = paths.rules(None)
        for rel in self.CASE_BAD:   # the control: the old rule let each of them through
            self.assertFalse(self.old_blocked(rel, extensions, folders), rel)
        for rel in self.GOOD + ["Docs/Local-Build.md", "Tools/Check.PY"]:
            self.assertFalse(paths.blocked(rel, extensions, folders), rel)

    def test_ignored_files_are_not_listed_but_walk_sees_them(self):
        self.write(".gitignore", "*.psarc\n")
        self.write("disc.psarc")
        self.assertEqual(paths.check(self.root), [])
        self.assertEqual(paths.check(self.root, walk=True), ["disc.psarc"])

    def test_rules_and_allow_files(self):
        self.write("menus/godot-splash.png")
        self.write("tex/sky.ktx")
        self.write("build/out.dat")
        rules = self.write("ci/path-rules.txt", "+.ktx  # GPU textures are extracted data\n-dat  # our tables\n")
        allow = self.write("ci/path-allow.txt", "# credited art\nmenus/godot-splash.png  # CC BY 4.0\n")
        self.assertEqual(paths.check(self.root), ["build/out.dat", "menus/godot-splash.png"])
        self.assertEqual(paths.check(self.root, rules_file=rules, allow_file=allow), ["tex/sky.ktx"])
        self.write("ci/path-rules.txt", "+dir:captures  # private captures\n")
        self.write("captures/a.txt")
        self.assertIn("captures/a.txt", paths.check(self.root, rules_file=rules))

    def test_lines_need_a_reason(self):
        for text in ("+.ktx\n", "menus/a.png #\n", "*.ktx  # wrong form\n"):
            bad = self.write("ci/bad.txt", text)
            rc, out = self.cli(paths, "--root", self.root, "--rules" if text[0] in "+*" else "--allow", bad)
            self.assertEqual(rc, 2, text)

    def test_cli(self):
        self.write("ok.md")
        self.assertEqual(self.cli(paths, "--root", self.root)[0], 0)
        self.write("dump.Bin")
        rc, out = self.cli(paths, "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertIn("PATHS 'dump.Bin'", out)
        plain = tempfile.mkdtemp(prefix="guards-plain-")
        try:
            self.assertEqual(self.cli(paths, "--root", plain)[0], 2)          # not git: use --walk
            self.assertEqual(self.cli(paths, "--root", plain, "--walk")[0], 0)
        finally:
            shutil.rmtree(plain)


class Links(Tree):
    def test_good_and_broken_links(self):
        self.write("docs/guide.md", "x")
        self.write("pack/README.md", "x")
        self.write("README.md", "\n".join([
            "[guide](docs/guide.md) [folder](pack/) [anchor](#use) [web](https://example.invalid/x.md)",
            "[mail](mailto:someone@example.invalid) ![pic](docs/guide.md \"title\") [spaced](<docs/guide.md>)",
            "[part](docs/guide.md#top) [escaped](docs/gu%69de.md)",
            "`[not a link](nowhere.md)`",
            "```",
            "[also not](nowhere.md)",
            "```",
            "[missing](docs/nope.md)",
            "[outside](../elsewhere.md)",
        ]))
        problems = links.check(self.root, [os.path.join(self.root, "README.md")])
        self.assertEqual(problems, ["README.md:8: docs/nope.md does not exist",
                                    "README.md:9: ../elsewhere.md leaves the tree"])

    def test_cli_finds_markdown_through_git(self):
        self.write("a.md", "[b](b.md)")
        rc, out = self.cli(links, "--root", self.root)
        self.assertEqual(rc, 1)
        self.write("b.md", "[a](a.md)")
        rc, out = self.cli(links, "--root", self.root)
        self.assertEqual(rc, 0, out)
        self.assertIn("in 2 files", out)


class Revision(Tree):
    def test_tree_id_from_a_clean_checkout_only(self):
        self.write("a.txt", "a")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "one")
        rc, out = self.cli(fixture_revision, "--root", self.root)
        tree = self.git("rev-parse", "HEAD^{tree}").strip()
        self.assertEqual((rc, out.splitlines()[0]), (0, tree))
        self.git("commit", "-q", "--allow-empty", "-m", "same files")         # a new commit, the same tree
        self.assertEqual(self.cli(fixture_revision, "--root", self.root)[1].splitlines()[0], tree)
        self.write("b.txt", "untracked")
        rc, out = self.cli(fixture_revision, "--root", self.root)
        self.assertEqual(rc, 1)
        self.assertIn("commit them first", out)


if __name__ == "__main__":
    unittest.main()
