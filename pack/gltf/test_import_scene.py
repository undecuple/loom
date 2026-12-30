"""import_scene.py on a synthetic export: packing, Godot's verification, idempotent storage and refusals.

The Godot cases need godot on PATH (the flake's gltf check); without it they are skipped and the packing cases run."""
import base64
import contextlib
import copy
import inspect
import io
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from import_scene import import_scene, main, pack  # noqa: E402
import anim_plan  # noqa: E402
from test_anim_plan import fake_godot, fake_plans  # noqa: E402
from unittest.mock import patch  # noqa: E402

GODOT = shutil.which("godot")
SIDECAR = "model.instance-colors.bin"
RED = bytes((255, 0, 0, 255)) * 3
BLUE = bytes((0, 0, 255, 128)) * 3


def unpack(blob):
    """The JSON and BIN chunks of a GLB."""
    size = struct.unpack_from("<I", blob, 12)[0]
    return json.loads(blob[20:20+size]), blob[28+size:]


def view_bytes(meta, binary, index):
    view = meta["bufferViews"][index]
    return binary[view["byteOffset"]:view["byteOffset"]+view["byteLength"]]


def png(width=4, height=4, rgba=(200, 120, 40, 255)):
    """A small generated RGBA PNG (no art from anywhere)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + bytes(rgba) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class ImportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root/"export"
        self.folder.mkdir()
        self.output = self.root/"objects"
        self.path = self.folder/"model.gltf"
        (self.folder/"pos.bin").write_bytes(struct.pack("<9f", -1,-1,0, 1,-1,0, 0,1,0)+b"X")
        (self.folder/"uv.bin").write_bytes(struct.pack("<6f", 0,0, 1,0, 0.5,1))
        (self.folder/"test image.png").write_bytes(png())
        self.doc = {
            "asset":{"version":"2.0"},
            "buffers":[{"uri":"./pos.bin","byteLength":37},{"uri":"uv.bin","byteLength":24}],
            "bufferViews":[{"buffer":0,"byteLength":36},{"buffer":1,"byteLength":24}],
            "accessors":[{"bufferView":0,"componentType":5126,"type":"VEC3","count":3,
                          "min":[-1,-1,0],"max":[1,1,0]},
                         {"bufferView":1,"componentType":5126,"type":"VEC2","count":3}],
            "images":[{"uri":"test%20image.png"},{"uri":"test%20image.png"}],
            "textures":[{"source":0}],
            "materials":[{"pbrMetallicRoughness":{"baseColorTexture":{"index":0}}}],
            "meshes":[{"primitives":[{"attributes":{"POSITION":0,"TEXCOORD_0":1},"material":0}]}],
            "nodes":[{"mesh":0},{"mesh":0,"translation":[3,0,0]}],
            "scenes":[{"nodes":[0,1]}],"scene":0}
        self.write()

    def write(self):
        self.path.write_text(json.dumps(self.doc))

    def colours(self, *runs, inline=False):
        """Give node i the RGBA8 run runs[i] the way a Spindle export records per-instance colours: node extras
        naming a sidecar file, offset, length and vertex count, or the run inline in base64."""
        blob = b""
        for node, run in zip(self.doc["nodes"], runs):
            ref = {"format": "RGBA8", "space": "linear", "vertices": len(run)//4}
            if inline:
                ref["data"] = base64.b64encode(run).decode("ascii")
            else:
                ref.update(file=SIDECAR, offset=len(blob), length=len(run))
                blob += run
            node["extras"] = {"spindle_instance_colors": ref, "note": "kept"}
        if blob:
            (self.folder/SIDECAR).write_bytes(blob)
        self.write()

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_import(self):
        # Godot 4.7.2 gives these planar mesh boxes a Z extent of 0.00001.
        first, report = import_scene(self.path, self.output)
        self.assertEqual(report, "Imported scene meshes=2 surfaces=2 textured=2"
                         " list_triangles=2 bounds=(-1.0, -1.0, 0.0)..(4.0, 1.0, 0.00001)")
        data = first.read_bytes()
        size = struct.unpack_from("<I", data, 12)[0]
        meta = json.loads(data[20:20+size])
        self.assertEqual(meta["bufferViews"][1]["byteOffset"], 40)
        self.assertEqual(len(meta["bufferViews"]), 3)
        self.assertEqual(meta["images"][0]["bufferView"], meta["images"][1]["bufferView"])
        self.assertNotIn("uri", meta["images"][0])
        self.path.write_text(json.dumps(self.doc, sort_keys=True, indent=2))
        self.assertEqual(import_scene(self.path, self.output)[0], first)
        texture = self.folder/"test image.png"
        original = texture.read_bytes()
        texture.write_bytes(original[:8])
        with self.assertRaises(ValueError):
            import_scene(self.path, self.output)
        texture.write_bytes(original)
        self.doc["nodes"][1]["translation"] = [5,0,0]
        self.write()
        self.assertNotEqual(pack(self.path), data)
        self.doc["scenes"][0]["nodes"] = []
        self.write()
        with self.assertRaises(ValueError):
            import_scene(self.path, self.output)
        self.assertEqual(list(self.output.iterdir()), [first])
        self.assertEqual(first.read_bytes(), data)

    def animate(self, *clips, interpolation="LINEAR"):
        """Move node 1 along X through 0, 1, 0 in each clip: (name, rate) puts the keys at 0, 1/rate and 2/rate s
        (LINEAR unless given), with the rate as Spindle's extras.spindle_fps hint. The keys go in anim.bin. Each call
        starts again from the static export."""
        self.static = getattr(self, "static", None) or copy.deepcopy(self.doc)
        self.doc = copy.deepcopy(self.static)
        blob = b""
        self.doc["animations"] = []
        for name, rate in clips:
            first = len(self.doc["accessors"])
            buffer = len(self.doc["buffers"])
            keys = struct.pack("<3f", 0, 1/rate, 2/rate) + struct.pack("<9f", 3,0,0, 4,0,0, 3,0,0)
            self.doc["bufferViews"] += [{"buffer": buffer, "byteOffset": len(blob), "byteLength": 12},
                                        {"buffer": buffer, "byteOffset": len(blob) + 12, "byteLength": 36}]
            self.doc["accessors"] += [
                {"bufferView": len(self.doc["bufferViews"]) - 2, "componentType": 5126, "type": "SCALAR",
                 "count": 3, "min": [0], "max": [2/rate]},
                {"bufferView": len(self.doc["bufferViews"]) - 1, "componentType": 5126, "type": "VEC3", "count": 3}]
            self.doc["animations"].append({
                "name": name, "extras": {"spindle_fps": rate},
                "channels": [{"sampler": 0, "target": {"node": 1, "path": "translation"}}],
                "samplers": [{"input": first, "output": first + 1, "interpolation": interpolation}]})
            blob += keys
        (self.folder/"anim.bin").write_bytes(blob)
        self.doc["buffers"].append({"uri": "anim.bin", "byteLength": len(blob)})
        self.write()

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_animated_import_keeps_a_plan(self):
        static, _ = import_scene(self.path, self.output)
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), [static.name])      # no plan
        self.animate(("pulse60", 60))
        dest, report = import_scene(self.path, self.output)
        self.assertTrue(report.startswith("Imported scene meshes=2 surfaces=2 textured=2"), report)
        plan = json.loads(dest.with_name(dest.stem + ".animation-plan.json").read_text())
        self.assertEqual((plan["schema"], plan["policy"], plan["bake_hz"], plan["glb_sha256"], plan["engine"]),
                         ("loom.animation-plan/1", "linear-grid-v1", 60, dest.stem, "4.7.2"))
        self.assertEqual(import_scene(self.path, self.output)[0], dest)
        strict, _ = import_scene(self.path, self.output, mode="strict")
        self.assertEqual(json.loads(strict.with_name(strict.stem + ".animation-plan.json").read_text())["bake_hz"], 60)

    def test_animated_import_on_another_godot(self):
        """The plan is made for the Godot that loads the scene: a stand-in Godot reporting 4.8 (not the pinned 4.7.2)
        imports an animated GLB in the default mode, planned and engine-default alike, the planned one naming 4.8. A
        static scene asks no version. No Godot needed."""
        static = fake_godot(self.root, None)
        import_scene(self.path, self.output, godot=str(static))
        godot = fake_godot(self.root, "4.8.stable.official.0123abc")
        for clip, interpolation, policy in ((("pulse60", 60), "LINEAR", "linear-grid-v1"),
                                            (("step60", 60), "STEP", "engine-default")):
            self.animate(clip, interpolation=interpolation)
            with self.subTest(interpolation):
                dest, report = import_scene(self.path, self.output, godot=str(godot))
                self.assertTrue(report.startswith("Imported scene "), report)
                plan = json.loads(dest.with_name(dest.stem + ".animation-plan.json").read_text())
                # An engine-default plan holds on any engine and names Loom's pin; no version is read for it.
                self.assertEqual((plan["policy"], plan["engine"]),
                                 (policy, "4.8" if policy == "linear-grid-v1" else anim_plan.pinned_engine()))
                self.assertEqual(fake_plans(self.root)[-1], plan)

    def slow_godot(self, delay):
        """A stand-in Godot that takes delay seconds (None: 20 s, far past the tests' 2 s wait) to report the import."""
        path = self.root/"godot-slow"
        path.write_text("#!%s\nimport time\nDELAY = %r\n" % (sys.executable, delay) + '''
time.sleep(20 if DELAY is None else DELAY)
print("Imported scene meshes=2 surfaces=2 textured=2 list_triangles=2 bounds=(-1.0, -1.0, 0.0)..(4.0, 1.0, 0.0)")
''')
        path.chmod(0o755)
        return str(path)

    def test_import_check_waits_for_a_busy_machine(self):
        """The import check's default wait gives a busy machine's Godot ten minutes, not two; a Godot that is slow
        but finishes inside the wait is stored. No Godot needed."""
        self.assertGreaterEqual(inspect.signature(import_scene).parameters["timeout"].default, 600)
        dest, report = import_scene(self.path, self.output, godot=self.slow_godot(2), timeout=30)
        self.assertTrue(dest.is_file())
        self.assertTrue(report.startswith("Imported scene "), report)

    def test_hung_import_check_fails_by_name(self):
        """A Godot that never finishes fails the import check by name, after the wait, and stores nothing."""
        start = time.monotonic()
        with self.assertRaisesRegex(ValueError, r"^import check: Godot did not finish checking the scene within 2 s "
                                                r"\(it hung or the machine is overloaded\); nothing was stored$"):
            import_scene(self.path, self.output, godot=self.slow_godot(None), timeout=2)
        self.assertLess(time.monotonic() - start, 60)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_animated_import_on_a_godot_with_an_odd_version(self):
        """A Godot whose --version cannot be read still imports an animated GLB in the default mode, at the engine's
        own rate (engine-default, the reason recorded); strict mode refuses it before loading. No Godot needed."""
        for printed in ("4.7.2-custom", "4.7.2.stable\n4.8.stable", ""):
            godot = str(fake_godot(self.root, printed))
            for clip, interpolation in ((("pulse60", 60), "LINEAR"), (("step60", 60), "STEP")):
                self.animate(clip, interpolation=interpolation)
                with self.subTest(printed=printed, interpolation=interpolation):
                    dest, report = import_scene(self.path, self.output, godot=godot)
                    self.assertTrue(report.startswith("Imported scene "), report)
                    plan = json.loads(dest.with_name(dest.stem + ".animation-plan.json").read_text())
                    self.assertEqual((plan["policy"], plan["bake_hz"]), ("engine-default", 0))
            self.animate(("pulse60", 60))
            with self.assertRaisesRegex(ValueError, "could not read the Godot version"):
                import_scene(self.path, self.root/"strict", godot=godot, mode="strict")

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_animated_import_when_the_pin_differs(self):
        """The Godot on PATH need not be Loom's pin: with the pin read as 4.6.0, an animated GLB still imports, planned
        for the version that Godot reports."""
        self.animate(("pulse60", 60))
        with patch.object(anim_plan, "pinned_engine", return_value="4.6.0"):
            dest, report = import_scene(self.path, self.output)
        self.assertTrue(report.startswith("Imported scene meshes=2 surfaces=2 textured=2"), report)
        plan = json.loads(dest.with_name(dest.stem + ".animation-plan.json").read_text())
        self.assertEqual((plan["policy"], plan["bake_hz"], plan["engine"]),
                         ("linear-grid-v1", 60, anim_plan.godot_version(GODOT)))

    def test_unsettled_refused_before_godot_in_strict_mode(self):
        for clips, interpolation, pattern in (((("pulse60", 60), ("pulse25", 25)), "LINEAR",
                                               "no bake rate up to 120 Hz .*'pulse25'"),
                                              ((("step60", 60),), "STEP", "unsupported STEP interpolation in 'step60'")):
            self.animate(*clips, interpolation=interpolation)
            with self.subTest(interpolation), self.assertRaisesRegex(ValueError, pattern):
                import_scene(self.path, self.output, godot="/nonexistent/godot", mode="strict")
            self.assertFalse(self.output.exists())

    def bad_times(self):
        """The 60 Hz pulse with its key times out of order (0, 2/60, 1/60): malformed sampler input."""
        self.animate(("pulse60", 60))
        data = bytearray((self.folder/"anim.bin").read_bytes())
        data[:12] = struct.pack("<3f", 0, 2/60, 1/60)
        (self.folder/"anim.bin").write_bytes(bytes(data))

    def test_malformed_sampler_refused_before_godot_in_strict_mode(self):
        self.bad_times()
        with self.assertRaisesRegex(ValueError, "key 2: times must increase strictly"):
            import_scene(self.path, self.output, godot="/nonexistent/godot", mode="strict")
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_malformed_sampler_imports_by_default(self):
        """The default mode refuses nothing that imported before: the scene goes to Godot as it did, with the reason
        in an engine-default plan."""
        self.bad_times()
        dest, report = import_scene(self.path, self.output)
        self.assertTrue(report.startswith("Imported scene meshes=2 surfaces=2 textured=2"), report)
        plan = json.loads(dest.with_name(dest.stem + ".animation-plan.json").read_text())
        self.assertEqual((plan["policy"], plan["bake_hz"]), ("engine-default", 0))
        self.assertRegex(plan["reasons"][0], "accessor [0-9]+ key 2: times must increase strictly")

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_unsettled_imports_by_default(self):
        """A STEP track or keys no bounded rate holds: imported as before, at the engine's rate, with the policy and
        the reason recorded beside the GLB."""
        for clips, interpolation, reason in (((("step60", 60),), "STEP", "unsupported STEP interpolation in 'step60'"),
                                             ((("pulse60", 60), ("pulse25", 25)), "LINEAR",
                                              "no bake rate up to 120 Hz")):
            self.animate(*clips, interpolation=interpolation)
            with self.subTest(interpolation):
                dest, report = import_scene(self.path, self.output)
                self.assertTrue(report.startswith("Imported scene meshes=2 surfaces=2 textured=2"), report)
                plan = json.loads(dest.with_name(dest.stem + ".animation-plan.json").read_text())
                self.assertEqual((plan["policy"], plan["bake_hz"], plan["glb_sha256"], plan["engine"]),
                                 ("engine-default", 0, dest.stem, "4.7.2"))
                self.assertIn(reason, plan["reasons"][0])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([str(self.path), "--out", str(self.output), "--godot", GODOT]), 0)
        self.assertIn("Animation plan: engine-default (no bake rate up to 120 Hz", out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main([str(self.path), "--out", str(self.root/"strict"), "--godot", GODOT,
                                   "--anim-plan", "strict"]), 1)
        self.assertIn("Import failed: animation plan: no bake rate", err.getvalue())

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_parent_transform_and_indices(self):
        # A quarter turn around Z maps the second centre to (5, 8, 1).
        self.doc["nodes"].append({"children":[1], "matrix":[
            0,2,0,0, -1,0,0,0, 0,0,1,0, 5,2,1,1]})
        self.doc["scenes"][0]["nodes"] = [0,2]
        (self.folder/"indices.bin").write_bytes(struct.pack("<6H", 0,1,2, 2,1,0))
        self.doc["buffers"].append({"uri":"indices.bin","byteLength":12})
        self.doc["bufferViews"].append({"buffer":2,"byteLength":12})
        self.doc["accessors"].append({"bufferView":2,"componentType":5123,"type":"SCALAR","count":6})
        primitive = self.doc["meshes"][0]["primitives"][0]
        primitive["indices"] = 2
        del primitive["material"]
        self.write()
        _, report = import_scene(self.path, self.output)
        self.assertEqual(report, "Imported scene meshes=2 surfaces=2 textured=0"
                         " list_triangles=4 bounds=(-1.0, -1.0, 0.0)..(6.0, 10.0, 1.00001)")

    @unittest.skipUnless(GODOT, "needs godot on PATH")
    def test_import_with_instance_colours(self):
        self.colours(RED, BLUE)
        dest, report = import_scene(self.path, self.output)
        self.assertEqual(report, "Imported scene meshes=2 surfaces=2 textured=2"
                         " list_triangles=2 bounds=(-1.0, -1.0, 0.0)..(4.0, 1.0, 0.00001)")
        meta, binary = unpack(dest.read_bytes())
        self.assertEqual(view_bytes(meta, binary, meta["nodes"][1]["extras"]["spindle_instance_colors"]["bufferView"]),
                         BLUE)

    def test_instance_colours_embedded(self):
        # Two placements of one mesh with different colours: each gets its own view, the references are rewritten.
        self.colours(RED, BLUE)
        blob = pack(self.path)
        meta, binary = unpack(blob)
        self.assertEqual(len(meta["bufferViews"]), 5)                 # two buffers, one image, two colour runs
        for node, run in zip(meta["nodes"], (RED, BLUE)):
            ref = node["extras"]["spindle_instance_colors"]
            self.assertEqual(ref, {"format": "RGBA8", "space": "linear", "vertices": 3,
                                   "bufferView": ref["bufferView"]})
            self.assertEqual(view_bytes(meta, binary, ref["bufferView"]), run)
            self.assertEqual(node["extras"]["note"], "kept")
        self.assertNotIn(SIDECAR.encode(), blob)
        # The inline form packs to the same GLB.
        (self.folder/SIDECAR).unlink()
        self.colours(RED, BLUE, inline=True)
        self.assertEqual(pack(self.path), blob)
        # Equal runs share one view.
        self.colours(RED, RED)
        meta, _ = unpack(pack(self.path))
        refs = [node["extras"]["spindle_instance_colors"]["bufferView"] for node in meta["nodes"]]
        self.assertEqual(len(meta["bufferViews"]), 4)
        self.assertEqual(refs[0], refs[1])

    def test_instance_colour_byte_changes_output(self):
        self.colours(RED, BLUE)
        before = pack(self.path)
        sidecar = self.folder/SIDECAR
        data = bytearray(sidecar.read_bytes())
        data[13] ^= 1                                                  # one byte of the second placement's run
        sidecar.write_bytes(bytes(data))
        after = pack(self.path)
        self.assertNotEqual(after, before)
        meta, binary = unpack(after)
        self.assertEqual(view_bytes(meta, binary, meta["nodes"][1]["extras"]["spindle_instance_colors"]["bufferView"]),
                         bytes(data[12:]))

    def test_instance_colour_refusals(self):
        self.colours(RED, BLUE)
        sidecar = self.folder/SIDECAR
        sidecar.unlink()
        with self.assertRaisesRegex(ValueError, "instance colours: missing sidecar"):
            pack(self.path)
        sidecar.write_bytes((RED + BLUE)[:-1])
        with self.assertRaisesRegex(ValueError, "instance colours: sidecar shorter"):
            pack(self.path)
        sidecar.write_bytes(RED + BLUE)
        ref = self.doc["nodes"][1]["extras"]["spindle_instance_colors"]
        for key, value, message in (
                ("vertices", 4, "vertex count"), ("vertices", 0, "vertex count"), ("length", 8, "vertex count"),
                ("offset", 13, "sidecar shorter"), ("offset", -1, "offset"), ("format", "RGB8", "RGBA8"),
                ("file", "../" + SIDECAR, "relative local"), ("file", "notes.txt", ".bin"),
                ("data", "AAAA", "either"), ("file", None, "either")):
            saved = dict(ref)
            if value is None:
                del ref[key]
            else:
                ref[key] = value
            self.write()
            with self.assertRaisesRegex(ValueError, message, msg=(key, value)):
                pack(self.path)
            ref.clear()
            ref.update(saved)
        self.write()
        pack(self.path)
        self.colours(RED, BLUE, inline=True)
        self.doc["nodes"][0]["extras"]["spindle_instance_colors"]["data"] = "not base64!"
        self.write()
        with self.assertRaisesRegex(ValueError, "base64"):
            pack(self.path)
        self.doc["nodes"][0]["extras"]["spindle_instance_colors"] = [255, 0, 0, 255]
        self.write()
        with self.assertRaisesRegex(ValueError, "instance colours: expected"):
            pack(self.path)

    def test_invalid(self):
        outside = self.root/"external.bin"
        outside.write_bytes((self.folder/"pos.bin").read_bytes())
        (self.folder/"alias.bin").symlink_to(outside)
        for uri in ("alias.bin","%2e%2e/external.bin","file:///tmp/test.bin","https://example.invalid/a.bin",
                    "../external.bin","missing.bin","/tmp/x.bin","pos.bin?alt=1"):
            self.doc["buffers"][0]["uri"] = uri
            self.write()
            with self.assertRaises((ValueError, OSError), msg=uri):
                pack(self.path)
        self.doc["buffers"][0]["uri"] = "pos.bin"
        self.doc["bufferViews"][0]["byteLength"] = 38
        self.write()
        with self.assertRaisesRegex(ValueError, "view exceeds"):
            pack(self.path)
        self.doc["bufferViews"][0]["byteLength"] = 36
        (self.folder/"uv.bin").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "buffer length"):
            pack(self.path)
        (self.folder/"uv.bin").write_bytes(struct.pack("<6f", 0, 0, 1, 0, 0.5, 1))
        for bad in ({"extensionsUsed": ["KHR_draco_mesh_compression"]}, {"meshes": []}, {"asset": {"version": "1.0"}}):
            doc = dict(self.doc, **bad)
            self.path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError, msg=bad):
                pack(self.path)
        self.write()
        (self.folder/"test image.png").write_bytes(b"GIF89a" + bytes(20))
        with self.assertRaisesRegex(ValueError, "PNG or JPEG"):
            pack(self.path)


if __name__ == "__main__":
    unittest.main()
