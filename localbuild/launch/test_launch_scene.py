"""launch_scene.py: the input check gates the scene, then Godot verifies it (--probe). Needs godot on PATH."""
import hashlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent/"pack"/"gltf"))
sys.path.insert(0, str(HERE.parent.parent/"pack"/"inputs"))
import launch_scene  # noqa: E402
import sfo  # noqa: E402
import test_import_scene  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.sample = test_import_scene.ImportTest()
        self.sample.setUp()
        self.addCleanup(self.sample.doCleanups)
        self.tmp = Path(tempfile.mkdtemp(prefix="launch-test-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.game = self.tmp/"game"
        (self.game/"PS3_GAME"/"USRDIR").mkdir(parents=True)
        self.eboot = b"synthetic executable"
        (self.game/"PS3_GAME"/"USRDIR"/"EBOOT.ELF").write_bytes(self.eboot)
        (self.game/"PS3_GAME"/"PARAM.SFO").write_bytes(sfo.build({"TITLE_ID": "TEST00001", "APP_VER": "01.00"}))
        self.manifest = self.write_manifest("01.00")

    def write_manifest(self, version):
        path = self.tmp/"manifest.json"
        path.write_text(json.dumps({"title": "synthetic", "identity": {
            "path": "PS3_GAME/PARAM.SFO", "TITLE_ID": "TEST00001", "APP_VER": version}, "files": [
            {"path": "PS3_GAME/USRDIR/EBOOT.ELF", "size": len(self.eboot),
             "sha256": hashlib.sha256(self.eboot).hexdigest()}]}))
        return path

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = launch_scene.main([str(a) for a in args])
        return rc, out.getvalue() + err.getvalue()


class IncompleteExport(Base):
    """A scene whose per-instance colours are missing or short is refused before Godot runs (no Godot needed)."""

    def test_probe_refuses_missing_or_short_sidecar(self):
        self.sample.colours(test_import_scene.RED, test_import_scene.BLUE)
        sidecar = self.sample.folder/test_import_scene.SIDECAR
        complete = sidecar.read_bytes()
        sidecar.unlink()
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe", "--godot", self.tmp/"no-godot")
        self.assertEqual(rc, 1, text)
        self.assertIn("instance colours: missing sidecar", text)
        self.assertNotIn("Imported scene", text)
        sidecar.write_bytes(complete[:-4])
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe", "--godot", self.tmp/"no-godot")
        self.assertEqual(rc, 1, text)
        self.assertIn("instance colours: sidecar shorter", text)

    def test_probe_refuses_glb_with_missing_sidecar(self):
        # A GLB export keeps its colour references pointing at the sidecar beside it.
        self.sample.colours(test_import_scene.RED, test_import_scene.BLUE)
        sidecar = self.sample.folder/test_import_scene.SIDECAR
        meta, binary = test_import_scene.unpack(test_import_scene.pack(self.sample.path))
        meta["nodes"][1]["extras"]["spindle_instance_colors"] = {
            "format": "RGBA8", "space": "linear", "vertices": 3, "file": sidecar.name, "offset": 12, "length": 12}
        text = json.dumps(meta).encode()
        text += b" " * (-len(text) % 4)
        glb = self.sample.folder/"scene.glb"
        glb.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 28 + len(text) + len(binary), len(text), b"JSON") + text
                        + struct.pack("<I4s", len(binary), b"BIN\0") + binary)
        sidecar.write_bytes(sidecar.read_bytes()[:20])
        rc, text = self.run_cli(self.manifest, self.game, glb, "--probe", "--godot", self.tmp/"no-godot")
        self.assertEqual(rc, 1, text)
        self.assertIn("instance colours: sidecar shorter", text)
        sidecar.unlink()
        rc, text = self.run_cli(self.manifest, self.game, glb, "--probe", "--godot", self.tmp/"no-godot")
        self.assertEqual(rc, 1, text)
        self.assertIn("instance colours: missing sidecar", text)

    def test_strict_refuses_unsettled_animation(self):
        """With --anim-plan strict, a scene the animation planner cannot settle is refused before Godot runs."""
        self.sample.animate(("step60", 60), interpolation="STEP")
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe", "--godot", self.tmp/"no-godot",
                                "--anim-plan", "strict")
        self.assertEqual(rc, 1, text)
        self.assertIn("animation plan: unsupported STEP interpolation in 'step60'", text)
        self.assertNotIn("Imported scene", text)


class OtherGodot(Base):
    """The probe plans for the Godot it runs (a stand-in reporting 4.8, so no Godot is needed)."""

    def test_animated_probe_on_another_godot(self):
        godot = test_import_scene.fake_godot(self.tmp, "4.8.stable.official.0123abc")
        self.sample.animate(("pulse60", 60))
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe", "--godot", godot)
        self.assertEqual(rc, 0, text)
        self.assertIn("Imported scene ", text)
        self.assertEqual([(p["policy"], p["bake_hz"], p["engine"]) for p in test_import_scene.fake_plans(self.tmp)],
                         [("linear-grid-v1", 60, "4.8")])


@unittest.skipUnless(shutil.which("godot"), "needs godot on PATH")
class Launch(Base):
    def test_animated_probe_when_the_pin_differs(self):
        """The Godot on PATH need not be Loom's pin: with the pin read as 4.6.0, an animated scene still loads."""
        self.sample.animate(("pulse60", 60))
        with patch.object(launch_scene.import_scene.anim_plan, "pinned_engine", return_value="4.6.0"):
            rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe")
        self.assertEqual(rc, 0, text)
        self.assertIn("Imported scene meshes=2 surfaces=2 textured=2", text)

    def test_animated_probe(self):
        """A LINEAR pulse loads at its planned rate in both modes; a STEP track loads by default at the engine's own
        rate, with a note naming why."""
        self.sample.animate(("pulse60", 60))
        for mode in ("default", "strict"):
            rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe", "--anim-plan", mode)
            self.assertEqual(rc, 0, text)
            self.assertIn("Imported scene meshes=2 surfaces=2 textured=2", text)
            self.assertNotIn("Animation plan:", text)
        self.sample.animate(("step60", 60), interpolation="STEP")
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe")
        self.assertEqual(rc, 0, text)
        self.assertIn("Animation plan: engine-default (unsupported STEP interpolation in 'step60'", text)
        self.assertIn("Imported scene meshes=2 surfaces=2 textured=2", text)

    def test_probe_after_the_input_check(self):
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe")
        self.assertEqual(rc, 0, text)
        self.assertIn("Imported scene meshes=2 surfaces=2 textured=2", text)
        glb = self.tmp/"scene.glb"
        glb.write_bytes(test_import_scene.pack(self.sample.path))
        self.assertEqual(self.run_cli(self.manifest, self.game, glb, "--probe")[0], 0)
        self.sample.colours(test_import_scene.RED, test_import_scene.BLUE)  # a complete export with colours passes
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe")
        self.assertEqual(rc, 0, text)

    def test_refusals(self):
        rc, text = self.run_cli(self.write_manifest("01.29"), self.game, self.sample.path, "--probe")
        self.assertEqual(rc, 1)
        self.assertIn("APP_VER 01.00, expected 01.29", text)
        self.assertNotIn("Imported scene", text)                       # nothing loaded for the wrong game
        self.write_manifest("01.00")
        (self.game/"PS3_GAME"/"USRDIR"/"EBOOT.ELF").write_bytes(b"another executable!!")
        rc, text = self.run_cli(self.manifest, self.game, self.sample.path, "--probe")
        self.assertEqual(rc, 1)
        self.assertIn("hash differs", text)
        (self.game/"PS3_GAME"/"USRDIR"/"EBOOT.ELF").write_bytes(self.eboot)
        empty = self.tmp/"empty.glb"
        empty.write_bytes(b"glTF" + bytes(16))
        self.assertEqual(self.run_cli(self.manifest, self.game, empty, "--probe")[0], 1)
        notes = self.tmp/"notes.txt"
        notes.write_text("x")
        self.assertIn("expected a .glb", self.run_cli(self.manifest, self.game, notes, "--probe")[1])


if __name__ == "__main__":
    unittest.main()
