"""Tests for the lifter pin id (pinned.py: pin_id, lifter_pin, --print-pin, pin_history) on lift/ppu and lift/spu.
The id must cover every carried file's content and the toolkit commit, and leave out the patch lines: a planted change
to each carried file of each tree, in a copy, moves it; a changed patch header keeps it."""
import contextlib
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pinned  # noqa: E402

TREES = {"ppu": HERE, "spu": os.path.join(os.path.dirname(HERE), "spu")}


def quiet(fn, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = fn(*args, **kw)
    return rc, out.getvalue()


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class LifterPin(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="lifter-pin-test.")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_definition(self):
        for kind, root in TREES.items():
            text = read(os.path.join(root, "PINNED.txt"))
            lines = [ln for ln in text.splitlines() if ln.split(" ", 1)[0] in ("toolkit", "file")]
            want = hashlib.sha256("".join(ln + "\n" for ln in lines).encode()).hexdigest()[:12]   # independent
            self.assertEqual(pinned.lifter_pin(os.path.join(root, "PINNED.txt")), want, kind)
            self.assertRegex(want, r"^[0-9a-f]{12}$")

    def test_patch_lines_keep_the_id_and_file_lines_move_it(self):
        text = read(os.path.join(HERE, "PINNED.txt"))
        base = pinned.pin_id(text)
        patch = next(ln for ln in text.splitlines() if ln.startswith("patch "))
        self.assertEqual(pinned.pin_id(text.replace(patch, patch + "0")), base)          # a patch hash
        for prefix in ("file ", "toolkit "):
            line = next(ln for ln in text.splitlines() if ln.startswith(prefix))
            self.assertNotEqual(pinned.pin_id(text.replace(line, line + "0")), base, prefix)

    def test_every_carried_file_is_in_the_record(self):
        for kind, root in TREES.items():
            text = read(os.path.join(root, "PINNED.txt"))
            for f in pinned.read_list(os.path.join(root, "files.txt")) + ["LICENSE"]:
                self.assertRegex(text, r"(?m)^file %s sha256=[0-9a-f]{64}$" % f.replace(".", r"\."), f"{kind}: {f}")
            rc, out = quiet(pinned.main, [], root=root)                         # the hashes are the contents
            self.assertEqual(rc, 0, out)

    def copy_tree(self, kind):
        dst = os.path.join(self.dir, kind)
        shutil.copytree(TREES[kind], dst, ignore=shutil.ignore_patterns("__pycache__"))
        return dst

    def test_each_carried_file_moves_the_id(self):
        for kind in TREES:
            root = self.copy_tree(kind)
            record = os.path.join(root, "PINNED.txt")
            base = pinned.lifter_pin(record)
            rc, out = quiet(pinned.main, ["--write"], root=root)
            self.assertEqual((rc, pinned.lifter_pin(record)), (0, base), out)   # rewriting alone keeps it
            for f in pinned.read_list(os.path.join(root, "files.txt")):
                path = os.path.join(root, "ps3recomp", f)
                with open(path, "rb") as fh:
                    data = fh.read()
                with open(path, "ab") as fh:
                    fh.write(b"\n")                                             # planted: one carried file
                quiet(pinned.main, ["--write"], root=root)
                self.assertNotEqual(pinned.lifter_pin(record), base, f"{kind}: {f}")
                with open(path, "wb") as fh:
                    fh.write(data)
                quiet(pinned.main, ["--write"], root=root)
                self.assertEqual(pinned.lifter_pin(record), base, f"{kind}: {f} restored")

    def test_a_patch_header_keeps_the_id(self):
        for kind in TREES:
            root = self.copy_tree(kind)
            record = os.path.join(root, "PINNED.txt")
            base, before = pinned.lifter_pin(record), read(record)
            name = pinned.read_list(os.path.join(root, "series.txt"))[0].split()[-1]
            path = os.path.join(root, "patches", name)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("A trailing note outside every hunk.\n")
            rc, out = quiet(pinned.main, ["--write"], root=root)
            self.assertEqual(rc, 0, out)
            self.assertNotEqual(read(record), before)                             # the record moved
            self.assertEqual(pinned.lifter_pin(record), base, kind)              # the id did not

    def test_print_pin(self):
        for kind, root in TREES.items():
            r = subprocess.run([sys.executable, "-I", "-B", os.path.join(root, "pinned.py"), "--print-pin"],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, r.stdout), (0, pinned.lifter_pin(os.path.join(root, "PINNED.txt")) + "\n"),
                             r.stderr)

    def test_history_and_state(self):
        repo = os.path.join(self.dir, "repo")
        os.makedirs(repo)
        record = os.path.join(repo, "PINNED.txt")
        self.assertEqual(pinned.pin_history(record), [])                       # no git repository
        texts = ["toolkit a\nfile x sha256=1\n", "toolkit a\nfile x sha256=2\n", "toolkit b\nfile x sha256=2\n"]

        def git(*args):
            subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args),
                           check=True, capture_output=True)
        git("init", "-q")
        for i, text in enumerate(texts):
            with open(record, "w") as f:
                f.write(text)
            git("add", "PINNED.txt")
            git("commit", "-q", "-m", str(i))
        ids = [pinned.pin_id(t) for t in texts]
        self.assertEqual(pinned.pin_history(record), ids)
        self.assertEqual(pinned.merge_history([ids[1]], ids), ids)
        self.assertEqual(pinned.merge_history(ids[:2], [ids[0], ids[2]]), ids)
        states = [pinned.pin_state(p, ids[1], ids) for p in (ids[0], ids[1], ids[2], "0123456789ab")]
        self.assertEqual(states, ["older", "ok", "newer", "unknown"])
        self.assertEqual(pinned.pin_state(ids[0], "fedcba987654", ids), "unknown")


if __name__ == "__main__":
    unittest.main()
