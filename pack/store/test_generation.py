"""generation.py and store.py on synthetic generations: repeat, restore, interruption, damage, lock change."""
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from store import atomic, canonical, digest, key  # noqa: E402
from generation import dependency_lock, publish, select, selected, state, verify  # noqa: E402


class StoreTests(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(canonical({"b": 1, "a": [1.5, "x"]}), b'{"a":[1.5,"x"],"b":1}')
        with self.assertRaises(ValueError):
            canonical(float("nan"))
        self.assertEqual(key(digest(b"abc")), digest(b"abc"))
        self.assertNotEqual(digest(b"abc"), digest(b"abd"))
        self.assertEqual(key("a" * 64), "a" * 64)
        for bad in ("A" * 64, "a" * 63, "../x", 5, None):
            with self.assertRaises(ValueError):
                key(bad)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "deep" / "file"
            atomic(path, b"one")
            atomic(path, b"two")
            self.assertEqual(path.read_bytes(), b"two")
            self.assertEqual(os.listdir(path.parent), ["file"])

class GenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # A lock file of the test's own, for this process and any child it starts.
        lock = self.root / "test.lock"
        lock.write_bytes(b"test lock")
        for patcher in (patch("generation.LOCK_FILE", lock), patch.dict(os.environ, PORT_LOCK_FILE=str(lock))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.required = {"fixture", "mesh"}
        self.meta = dict(revision="a"*40, inputs={"source": "b"*64}, lock=dependency_lock(),
                         settings={"profile": "test"})
        self.first = self.build()

    def build(self, payload=b"abc", reverse=False, check=lambda runtime: None):
        stage = Path(tempfile.mkdtemp(dir=self.root))
        runtime = stage / "runtime"
        runtime.mkdir()
        for name in sorted(self.required, reverse=reverse):
            (runtime / name).write_bytes(payload)
        return publish(self.root, stage, self.meta, self.required, "test", check)

    def test_repeat_and_restore(self):
        self.assertEqual(self.first, self.build(reverse=True))
        self.assertEqual(state(self.root), {"current": self.first})
        other = self.build(b"replacement")
        self.assertEqual(state(self.root), {"current": other, "previous": self.first})
        select(self.root, self.first, self.required, "test")
        runtime, _ = selected(self.root, self.required, "test")
        self.assertEqual((runtime / "mesh").read_bytes(), b"abc")
        self.assertEqual(state(self.root)["previous"], other)

    def test_interrupted(self):
        from generation import atomic
        def interrupt(path, data):
            if path.name == "selected.json":
                raise InterruptedError
            atomic(path, data)
        with patch("generation.atomic", interrupt), self.assertRaises(InterruptedError):
            self.build(b"next")
        self.assertEqual(state(self.root), {"current": self.first})
        selected(self.root, self.required, "test")
        self.assertNotEqual(self.first, self.build(b"next"))

    def test_reject_bad_output(self):
        def damage(runtime):
            (runtime / "mesh").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.build(b"other", check=damage)
        with self.assertRaises(ValueError):
            self.build(b"")
        with self.assertRaises(ValueError):
            selected(self.root, self.required, "old")
        with self.assertRaises(ValueError):
            select(self.root, "../invalid", self.required, "test")
        self.assertEqual(state(self.root), {"current": self.first})

    def test_bad_manifest(self):
        folder = self.root / self.first
        file = folder / "manifest.json"
        value = json.loads(file.read_bytes())
        for change in (dict(schema=True), dict(schema=2), dict(complete=False),
                       dict(outputs={}), dict(inputs={}), dict(lock="bad")):
            damaged = canonical(dict(value, **change))
            file.write_bytes(damaged)
            with self.assertRaises(ValueError):
                verify(folder, digest(damaged), self.required, "test")

    def test_dependency_change(self):
        with patch("generation.dependency_lock", return_value=digest(b"new lock")):
            with self.assertRaisesRegex(ValueError, "dependency lock changed"):
                selected(self.root, self.required, "test")
            with self.assertRaisesRegex(ValueError, "dependency lock changed"):
                self.build(b"new")
        self.assertEqual(state(self.root), {"current": self.first})
        selected(self.root, self.required, "test")

    def test_exit_at_pointer_rename(self):
        # Exit a child immediately on either side of the real pointer replacement.
        code = """
import os, sys
from pathlib import Path
from generation import dependency_lock, publish
store = Path(sys.argv[1])
stage = store / sys.argv[2]
replace = os.replace
def stop(src, dst):
    if Path(dst).name == "selected.json":
        if sys.argv[2] == "after":
            replace(src, dst)
        os._exit(73)
    replace(src, dst)
os.replace = stop
publish(store, stage, dict(revision="a"*40, inputs={"source":"b"*64}, lock=dependency_lock(),
        settings={"profile":"test"}), {"fixture", "mesh"}, "test", lambda runtime: None)
"""
        for phase in ("before", "after"):
            runtime = self.root / phase / "runtime"
            runtime.mkdir(parents=True)
            for name in self.required:
                (runtime / name).write_bytes(b"next")
            result = subprocess.run([sys.executable, "-c", code, str(self.root), phase],
                                    cwd=HERE, timeout=5)
            self.assertEqual(result.returncode, 73)
            selected_runtime, _ = selected(self.root, self.required, "test")
            expected = b"abc" if phase == "before" else b"next"
            self.assertEqual((selected_runtime / "mesh").read_bytes(), expected)
            self.assertEqual(state(self.root)["current" if phase == "before" else "previous"], self.first)

    def test_lock_file_setting(self):
        other = self.root / "other.lock"
        other.write_bytes(b"another port's lock")
        code = "import generation; print(generation.dependency_lock())"
        out = subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True, timeout=10,
                             env=dict(os.environ, PORT_LOCK_FILE=str(other)))
        self.assertEqual(out.stdout.strip(), digest(other.read_bytes()), out.stderr)
        with patch("generation.LOCK_FILE", other), self.assertRaisesRegex(ValueError, "dependency lock changed"):
            selected(self.root, self.required, "test")

    def test_failed_runtime_check(self):
        def failed(runtime):
            raise RuntimeError("missing resource")
        with self.assertRaises(RuntimeError):
            self.build(b"candidate", check=failed)
        self.assertEqual(state(self.root), {"current": self.first})
        self.assertNotEqual(self.first, self.build(b"candidate"))

    def test_bad_rollback(self):
        good = self.build(b"new")
        runtime = self.root / self.first / "runtime"
        (runtime / "mesh").write_bytes(b"a")
        with self.assertRaises(ValueError):
            select(self.root, self.first, self.required, "test")
        self.assertEqual(state(self.root)["current"], good)
        selected(self.root, self.required, "test")

    def damage_first(self):
        (self.root / self.first / "runtime" / "mesh").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "damaged or unexpected file mesh"):
            selected(self.root, self.required, "test")

    def quarantined(self):
        folder = self.root / "quarantine"
        return sorted(os.listdir(folder)) if folder.exists() else []

    def test_rebuild_repairs_a_damaged_first_generation(self):
        # The only generation is damaged; rebuilding the same bytes replaces it and keeps the bad copy aside.
        self.damage_first()
        self.assertEqual(self.build(), self.first)
        runtime, _ = selected(self.root, self.required, "test")
        self.assertEqual(runtime, self.root / self.first / "runtime")
        self.assertEqual((runtime / "mesh").read_bytes(), b"abc")
        self.assertEqual(state(self.root), {"current": self.first})
        self.assertEqual(self.quarantined(), [f"{self.first}.1"])
        self.assertEqual((self.root / "quarantine" / f"{self.first}.1" / "runtime" / "mesh").read_bytes(), b"bad")
        # A second repair keeps the first quarantined copy.
        self.damage_first()
        self.build()
        self.assertEqual(self.quarantined(), [f"{self.first}.1", f"{self.first}.2"])

    def test_repair_of_a_damaged_manifest(self):
        (self.root / self.first / "manifest.json").unlink()
        self.assertEqual(self.build(), self.first)
        selected(self.root, self.required, "test")

    def test_interrupted_repair_recovers(self):
        self.damage_first()
        stage = Path(tempfile.mkdtemp(dir=self.root))
        (stage / "runtime").mkdir()
        for name in self.required:
            (stage / "runtime" / name).write_bytes(b"abc")
        rename = os.rename

        def stop(src, dst):
            if Path(src) == stage:                             # the damaged copy is aside; the move never happens
                raise InterruptedError
            rename(src, dst)
        with patch("os.rename", stop), self.assertRaises(InterruptedError):
            publish(self.root, stage, self.meta, self.required, "test", lambda runtime: None)
        self.assertEqual(self.quarantined(), [f"{self.first}.1"])
        self.assertEqual((stage / "runtime" / "mesh").read_bytes(), b"abc")   # the verified stage is kept
        # Publishing the kept stage, or a fresh rebuild, completes the repair.
        self.assertEqual(publish(self.root, stage, self.meta, self.required, "test", lambda runtime: None),
                         self.first)
        runtime, _ = selected(self.root, self.required, "test")
        self.assertEqual((runtime / "mesh").read_bytes(), b"abc")

    def test_healthy_generation_is_reused_untouched(self):
        folder = self.root / self.first
        before = (folder.stat().st_ino, (folder / "runtime" / "mesh").stat().st_ino,
                  (folder / "manifest.json").stat().st_mtime_ns)
        self.assertEqual(self.build(), self.first)
        after = (folder.stat().st_ino, (folder / "runtime" / "mesh").stat().st_ino,
                 (folder / "manifest.json").stat().st_mtime_ns)
        self.assertEqual(before, after)
        self.assertEqual(self.quarantined(), [])


if __name__ == "__main__":
    unittest.main()
