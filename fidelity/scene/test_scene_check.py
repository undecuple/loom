"""scene_check.py on a synthetic triangle: repeated loads, the viewer hand-off, bad poses, pickup and identity checks.

Needs godot on PATH (the flake's scene check); without it the cases are skipped."""
import json
import os
import shutil
import subprocess
import sys
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scene_check as check  # noqa: E402

GODOT = shutil.which("godot")
TITLE = {"id": "synthetic", "profile": "test", "program_sha256": check.digest(b"synthetic program")}


def triangle(uri=False):
    binary = struct.pack("<9f", -1, -1, 0, 1, -1, 0, 0, 1, 0)
    doc = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": 36}],
           "bufferViews": [{"buffer": 0, "byteLength": 36}],
           "accessors": [{"bufferView": 0, "componentType": 5126, "type": "VEC3",
                          "count": 3, "min": [-1, -1, 0], "max": [1, 1, 0]}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
           "nodes": [{"mesh": 0}], "scenes": [{"nodes": [0]}], "scene": 0}
    if uri:
        doc["buffers"][0]["uri"] = "other.bin"
    data = check.canonical(doc)
    data += b" " * (-len(data) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(data) + 36, len(data), b"JSON")
            + data + struct.pack("<I4s", 36, b"BIN\x00") + binary)


def example(root):
    scene = root/"sample.glb"
    scene.write_bytes(triangle())
    ref = dict(title=TITLE["id"], profile=TITLE["profile"], level="triangle",
               scene_sha256=check.digest(scene.read_bytes()), program_sha256=TITLE["program_sha256"],
               save_sha256=check.digest(b"fixture save"), input_sha256=check.digest(b"fixture input"),
               start_us=0, end_us=100000, camera=dict(eye=[0, 0, 4], target=[0, 0, 0], fov=60))
    reference = root/"sample.json"
    reference.with_suffix(".save").write_bytes(b"fixture save")
    reference.with_suffix(".input").write_bytes(b"fixture input")
    reference.write_bytes(check.canonical(ref))
    return scene, reference


@unittest.skipUnless(GODOT, "needs godot on PATH")
class Import(unittest.TestCase):
    def test_repeated(self):
        with tempfile.TemporaryDirectory() as d:
            scene, reference = example(Path(d))
            with patch.object(check, "probe", side_effect=[({}, b"a"), ({}, b"b")]):
                with self.assertRaisesRegex(ValueError, "different rendered frames"):
                    check.compare(scene, reference, TITLE, True)
            receipt, frame = check.compare(scene, reference, TITLE, godot=GODOT)
            self.assertIsNone(frame)
            info = json.loads(receipt)["observed"]
            self.assertEqual((info["meshes"], info["candidates"], info["project"]), (1, 1, "synthetic"))
            ref = json.loads(reference.read_text())
            for name in ("input", "save"):
                path = reference.with_suffix("."+name)
                original = path.read_bytes()
                path.write_bytes(b"wrong")
                with self.assertRaisesRegex(ValueError, name+" digest mismatch"):
                    check.compare(scene, reference, TITLE)
                path.write_bytes(original)
            ref["camera"]["target"] = [0, 0, 8]                      # looking away: nothing in view
            reference.write_bytes(check.canonical(ref))
            with self.assertRaisesRegex(ValueError, "Godot scene import"):
                check.compare(scene, reference, TITLE, godot=GODOT)

    def test_viewer_handoff(self):
        with tempfile.TemporaryDirectory() as d:
            scene, reference = example(Path(d))
            ref = json.loads(reference.read_text())
            runner = subprocess.run
            seen = []

            def isolated(cmd, **kwargs):
                if "res://addons/port_kit/viewer/viewer.tscn" not in cmd:
                    return runner(cmd, **kwargs)
                rest = cmd[cmd.index("--") + 1:]
                self.assertEqual(Path(rest[0]).read_bytes(), triangle())
                self.assertEqual(rest[1], "--pose")
                self.assertEqual(json.loads(Path(rest[2]).read_text()), ref["camera"])
                env = dict(os.environ, HOME=d, XDG_DATA_HOME=d, XDG_CONFIG_HOME=d, XDG_CACHE_HOME=d)
                result = runner([cmd[0], "--headless", "--audio-driver", "Dummy", "--quit-after", "30", *cmd[1:]],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertNotRegex(result.stdout, "ERROR:|Invalid scene camera")
                seen.append(cmd)
                return result

            with patch.object(check.subprocess, "run", side_effect=isolated) as calls:
                check.compare(scene, reference, TITLE, interactive=True, godot=GODOT)
                self.assertEqual(calls.call_count, 3)
            self.assertEqual(len(seen), 1)
            reference.with_suffix(".input").write_bytes(b"changed input")
            with patch.object(check, "view") as launch:
                with self.assertRaisesRegex(ValueError, "input digest"):
                    check.compare(scene, reference, TITLE, interactive=True)
                launch.assert_not_called()

    def test_invalid_pose_stops_startup(self):
        with tempfile.TemporaryDirectory() as d:
            args = check.snapshot(Path(d), triangle(), {"eye": [0, 0, 0]})
            folder = check.project(Path(d)/"project", "synthetic")
            env = dict(os.environ, HOME=d, XDG_DATA_HOME=d, XDG_CONFIG_HOME=d,
                       XDG_CACHE_HOME=d, SCENE_CHECK_DIR=d)
            for start in (["res://addons/port_kit/viewer/viewer.tscn"], ["--script", "res://scene_probe.gd"]):
                cmd = [GODOT, "--headless", "--audio-driver", "Dummy", "--fixed-fps", "60",
                       "--quit-after", "300", "--path", str(folder), *start, *args]
                result = subprocess.run(cmd, env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, timeout=60, text=True)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("Invalid scene camera", result.stdout)
                self.assertNotRegex(result.stdout, "ERROR:|leaked|Scene probe complete")
                self.assertFalse((Path(d)/"result.json").exists())

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            local = root/"local"
            (local/"references").mkdir(parents=True)
            scene, _ = example(local/"references")
            title = root/"title.json"
            title.write_text(json.dumps(TITLE))
            out = root/"receipts"
            self.assertEqual(check.main(["--title", str(title), "--local", str(local), "--out", str(out),
                                         "--godot", GODOT]), 0)
            self.assertEqual(len(list(out.glob("*.json"))), 1)
            title.write_text(json.dumps(dict(TITLE, program_sha256="")))
            self.assertEqual(check.main(["--title", str(title), "--local", str(local), "--out", str(out)]), 2)


class Offline(unittest.TestCase):
    def test_pickup(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            local = root/"local"
            refs, imports = local/"references", local/"imports"
            refs.mkdir(parents=True)
            imports.mkdir()
            scene, ref = example(refs)
            blob = scene.read_bytes()
            scene.unlink()
            (imports/"wrong.glb").write_bytes(b"wrong")
            outside = root/"outside.glb"
            outside.write_bytes(blob)
            (imports/"alias.glb").symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "no local GLB"):
                check.pickup(local)
            good = imports/"renamed.glb"
            good.write_bytes(blob)
            self.assertEqual(check.pickup(local), (good, ref))
            (local/"view.json").write_bytes(ref.read_bytes())
            with self.assertRaisesRegex(ValueError, "expected one"):
                check.pickup(local)
            (local/"view.json").unlink()
            (local/"export").symlink_to(root)
            with self.assertRaisesRegex(ValueError, "unsafe pickup"):
                check.pickup(local)

    def test_identity(self):
        with tempfile.TemporaryDirectory() as d:
            scene, reference = example(Path(d))
            ref = json.loads(reference.read_text())
            with patch.object(check, "probe", side_effect=AssertionError("probe ran")):
                for key, invalid in (("title", "wrong"), ("profile", "wrong"), ("program_sha256", "0"*64),
                                     ("scene_sha256", "0"*64), ("end_us", 0), ("input_sha256", ""),
                                     ("camera", dict(ref["camera"], fov=True)),
                                     ("camera", dict(ref["camera"], target=[0, 0, 4]))):
                    reference.write_bytes(check.canonical(dict(ref, **{key: invalid})))
                    with self.assertRaises(ValueError, msg=key):
                        check.compare(scene, reference, TITLE)
            with self.assertRaises(ValueError):
                check.check_glb(triangle(True))
            with self.assertRaises(ValueError):
                check.check_glb(triangle()[:-4])
            bad = Path(d)/"title.json"
            for record in ({"id": "x"}, [], {"id": "x", "profile": "p", "program_sha256": 5}):
                bad.write_text(json.dumps(record))
                with self.assertRaises(ValueError):
                    check.load_title(bad)


if __name__ == "__main__":
    unittest.main()
