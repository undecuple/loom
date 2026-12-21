"""Synthetic checks for compare.py. Run: python3 -m unittest discover -s fidelity"""
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare  # noqa: E402
import png  # noqa: E402


def flat(width, height, colour, patch=None):
    """A flat image, optionally with patch = (x, y, w, h, colour) painted over it."""
    rgb = bytearray(bytes(colour) * (width * height))
    if patch:
        x0, y0, w, h, c = patch
        for y in range(y0, y0 + h):
            for x in range(x0, x0 + w):
                i = 3 * (y * width + x)
                rgb[i:i + 3] = bytes(c)
    return png.Image(width, height, rgb)


def write_unfiltered(path, image):
    """Write an Image as an RGB PNG with filter 0 on every row: quick at 4K, where png.write's filter loop is not."""
    stride = 3 * image.width
    raw = b"".join(b"\0" + image.rgb[y * stride:(y + 1) * stride] for y in range(image.height))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    with open(path, "wb") as stream:
        stream.write(png.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", image.width, image.height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("ref", "cand"):
            os.mkdir(os.path.join(self.dir.name, name))

    def put(self, folder, name, image):
        png.write(os.path.join(self.dir.name, folder, name), image)

    def run_spec(self, **spec):
        spec = {"reference": "ref", "candidate": "cand", **spec}
        path = os.path.join(self.dir.name, "spec.json")
        with open(path, "w") as stream:
            json.dump(spec, stream)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = compare.main([path])
        report = None
        if status != 2:
            with open(os.path.join(self.dir.name, "report.json")) as stream:
                report = json.load(stream)
        return status, report, err.getvalue()

    def test_identical_images_pass(self):
        self.put("ref", "a.png", flat(16, 8, (40, 80, 120)))
        self.put("cand", "a.png", flat(16, 8, (40, 80, 120)))
        status, report, _ = self.run_spec(regions=[{"name": "whole", "max_changed_fraction": 0, "max_mean_luma": 0}])
        self.assertEqual(status, 0)
        self.assertEqual(report["pairs"][0]["regions"]["whole"]["changed"], 0)
        with open(os.path.join(self.dir.name, "report.md")) as stream:
            self.assertIn("Result: **pass**", stream.read())

    def test_threshold_ignores_small_differences(self):
        self.put("ref", "a.png", flat(16, 8, (100, 100, 100)))
        self.put("cand", "a.png", flat(16, 8, (103, 100, 97)))
        status, report, _ = self.run_spec(channel_threshold=3,
                                          regions=[{"name": "whole", "max_changed_fraction": 0}])
        self.assertEqual((status, report["pairs"][0]["regions"]["whole"]["changed"]), (0, 0))
        status, report, _ = self.run_spec(channel_threshold=2,
                                          regions=[{"name": "whole", "max_changed_fraction": 0}])
        self.assertEqual((status, report["pairs"][0]["regions"]["whole"]["changed"]), (1, 128))

    def test_regions_separate_a_local_change(self):
        self.put("ref", "a.png", flat(20, 10, (0, 0, 0)))
        self.put("cand", "a.png", flat(20, 10, (0, 0, 0), patch=(2, 2, 4, 3, (255, 255, 255))))
        status, report, _ = self.run_spec(regions=[
            {"name": "target", "rect": [0, 0, 10, 10], "max_changed_fraction": 0.5},
            {"name": "control", "rect": [10, 0, 10, 10], "max_changed_fraction": 0}])
        regions = report["pairs"][0]["regions"]
        self.assertEqual(status, 0)
        self.assertEqual((regions["target"]["changed"], regions["control"]["changed"]), (12, 0))
        self.assertAlmostEqual(regions["target"]["max_luma"], 1.0)
        status, report, _ = self.run_spec(regions=[{"name": "target", "rect": [0, 0, 10, 10],
                                                    "max_changed_fraction": 0.1}])
        self.assertEqual(status, 1)
        self.assertIn("changed fraction", report["pairs"][0]["regions"]["target"]["failures"][0])

    def test_mask_excludes_pixels(self):
        self.put("ref", "a.png", flat(8, 8, (10, 10, 10)))
        self.put("cand", "a.png", flat(8, 8, (10, 10, 10), patch=(0, 0, 4, 8, (200, 0, 0))))
        png.write(os.path.join(self.dir.name, "mask.png"), flat(8, 8, (0, 0, 0), patch=(4, 0, 4, 8, (255, 255, 255))))
        status, report, _ = self.run_spec(regions=[{"name": "right", "mask": "mask.png", "max_changed_fraction": 0}])
        self.assertEqual(status, 0)
        self.assertEqual(report["pairs"][0]["regions"]["right"]["pixels"], 32)

    def test_explicit_pairs_and_luma_limit(self):
        self.put("ref", "frame-010.png", flat(4, 4, (0, 0, 0)))
        self.put("cand", "shot-a.png", flat(4, 4, (0, 51, 0)))
        status, report, _ = self.run_spec(pairs=[["frame-010.png", "shot-a.png"]], channel_threshold=255,
                                          regions=[{"name": "whole", "max_mean_luma": 0.1}])
        self.assertEqual(status, 1)
        self.assertAlmostEqual(report["pairs"][0]["regions"]["whole"]["mean_luma"], 0.7152 * 0.2, places=5)

    def test_bad_input_exits_2(self):
        self.put("ref", "a.png", flat(4, 4, (0, 0, 0)))
        self.put("cand", "a.png", flat(5, 4, (0, 0, 0)))
        status, _, err = self.run_spec()
        self.assertEqual(status, 2)
        self.assertIn("sizes differ", err)
        self.put("cand", "a.png", flat(4, 4, (0, 0, 0)))
        status, _, err = self.run_spec(regions=[{"name": "r", "rect": [2, 2, 4, 4]}])
        self.assertEqual(status, 2)
        self.assertIn("outside", err)
        status, _, err = self.run_spec(pairs=[["a.png", "missing.png"]])
        self.assertEqual(status, 2)
        status, _, err = self.run_spec(regions=[{"name": "r"}, {"name": "r"}])
        self.assertEqual(status, 2)
        self.assertIn("unique name", err)
        os.remove(os.path.join(self.dir.name, "cand", "a.png"))
        status, _, err = self.run_spec()
        self.assertEqual(status, 2)
        self.assertIn("no image names", err)


ZERO = {"max_changed_fraction": 0, "max_mean_luma": 0}
SIZES = {"720p": (1280, 720), "1080p": (1920, 1080), "4K": (3840, 2160)}


class ZeroToleranceTest(unittest.TestCase):
    """Zero limits refuse a single changed pixel at any size: the gate compares raw values, not rounded ones."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("ref", "cand"):
            os.mkdir(os.path.join(self.dir.name, name))

    def run_pair(self, ref, cand, regions, mask=None):
        write_unfiltered(os.path.join(self.dir.name, "ref", "a.png"), ref)
        write_unfiltered(os.path.join(self.dir.name, "cand", "a.png"), cand)
        if mask is not None:
            write_unfiltered(os.path.join(self.dir.name, "mask.png"), mask)
        path = os.path.join(self.dir.name, "spec.json")
        with open(path, "w") as stream:
            json.dump({"reference": "ref", "candidate": "cand", "channel_threshold": 0, "regions": regions}, stream)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            status = compare.main([path])
        with open(os.path.join(self.dir.name, "report.json")) as stream:
            return status, json.load(stream)["pairs"][0]["regions"]

    def check_size(self, label):
        width, height = SIZES[label]
        black = flat(width, height, (0, 0, 0))
        status, regions = self.run_pair(black, black, [{"name": "whole", **ZERO}])
        self.assertEqual(status, 0, f"{label}: identical images must pass")
        self.assertEqual(regions["whole"]["changed"], 0)
        one = flat(width, height, (0, 0, 0), patch=(width // 2, height // 2, 1, 1, (255, 255, 255)))
        status, regions = self.run_pair(black, one, [{"name": "whole", **ZERO}])
        whole = regions["whole"]
        self.assertEqual(status, 1, f"{label}: one changed pixel must fail zero limits")
        self.assertEqual((whole["pixels"], whole["changed"]), (width * height, 1))
        self.assertAlmostEqual(whole["max_luma"], 1.0)
        self.assertEqual(len(whole["failures"]), 2, whole["failures"])
        self.assertIn("changed fraction", whole["failures"][0])
        self.assertIn("mean luminance", whole["failures"][1])
        # The report keeps the exact fraction; rounding is only for display.
        self.assertGreater(whole["changed_fraction"], 0)
        self.assertAlmostEqual(whole["changed_fraction"], 1 / (width * height), delta=1e-15)

    def test_one_pixel_fails_at_720p(self):
        self.check_size("720p")

    def test_one_pixel_fails_at_1080p(self):
        self.check_size("1080p")

    def test_one_pixel_fails_at_4k(self):
        self.check_size("4K")

    def test_one_pixel_in_a_masked_region(self):
        width, height = SIZES["1080p"]
        black = flat(width, height, (0, 0, 0))
        # The mask selects everything except a 100x100 block at the top left.
        mask = flat(width, height, (255, 255, 255), patch=(0, 0, 100, 100, (0, 0, 0)))
        region = [{"name": "masked", "mask": "mask.png", **ZERO}]
        inside = flat(width, height, (0, 0, 0), patch=(1000, 500, 1, 1, (255, 255, 255)))
        status, regions = self.run_pair(black, inside, region, mask=mask)
        self.assertEqual((status, regions["masked"]["changed"]), (1, 1))
        self.assertEqual(regions["masked"]["pixels"], width * height - 100 * 100)
        outside = flat(width, height, (0, 0, 0), patch=(50, 50, 1, 1, (255, 255, 255)))
        status, regions = self.run_pair(black, outside, region, mask=mask)
        self.assertEqual((status, regions["masked"]["changed"]), (0, 0))

    def test_limit_is_inclusive(self):
        black = flat(10, 10, (0, 0, 0))
        one = flat(10, 10, (0, 0, 0), patch=(3, 3, 1, 1, (255, 255, 255)))
        status, _ = self.run_pair(black, one, [{"name": "whole", "max_changed_fraction": 0.01}])
        self.assertEqual(status, 0)
        status, _ = self.run_pair(black, one, [{"name": "whole", "max_changed_fraction": 0.0099}])
        self.assertEqual(status, 1)


if __name__ == "__main__":
    unittest.main()
