"""The rendered probe on a hidden display (capture/run.sh --vulkan): a back-facing triangle is inside the frustum but
draws nothing, so the frame check refuses it; the front view changes the frame. Skipped without godot and DISPLAY."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scene_check as check  # noqa: E402
from test_scene_check import example  # noqa: E402

GODOT = shutil.which("godot")


@unittest.skipUnless(GODOT and os.environ.get("DISPLAY"), "needs godot and a display (capture/run.sh --vulkan)")
class Visibility(unittest.TestCase):
    def test_mesh_visibility(self):
        with tempfile.TemporaryDirectory() as d:
            scene, reference = example(Path(d))
            pose = json.loads(reference.read_text())["camera"]
            back = dict(pose, eye=[0, 0, -4])
            blob = scene.read_bytes()
            self.assertEqual(check.probe(blob, back, False, godot=GODOT)[0]["candidates"], 1)
            with self.assertRaisesRegex(ValueError, "empty mesh frame"):
                check.probe(blob, back, True, godot=GODOT)
            observed, frame = check.probe(blob, pose, True, godot=GODOT)
            self.assertTrue(frame.startswith(b"\x89PNG"))
            self.assertTrue(observed["mesh_frame_changed"])


if __name__ == "__main__":
    unittest.main()
