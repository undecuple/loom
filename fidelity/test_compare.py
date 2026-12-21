"""Synthetic checks for compare.py. Run: python3 -m unittest discover -s fidelity"""
import io
import json
import os
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
