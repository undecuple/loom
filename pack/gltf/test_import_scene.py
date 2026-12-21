"""import_scene.py on a synthetic export: packing, Godot's verification, idempotent storage and refusals.

The Godot cases need godot on PATH (the flake's gltf check); without it they are skipped and the packing cases run."""
import base64
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from import_scene import import_scene, pack  # noqa: E402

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
