"""Synthetic tests for checks.py and bench_report.py. Run: python3 -m unittest discover -s capture"""
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "fidelity"))
import bench_report  # noqa: E402
import checks  # noqa: E402
import png  # noqa: E402


def quiet(function, *args):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return function(list(args))


class Frames:
    def __init__(self, test):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)

    def make(self, name, width=64, height=32, paint=None, clear=(16, 23, 31)):
        rgb = bytearray(bytes(clear) * (width * height))
        for x, y, w, h, colour in paint or []:
            for yy in range(y, y + h):
                for xx in range(x, x + w):
                    i = 3 * (yy * width + xx)
                    rgb[i:i + 3] = bytes(colour)
        path = os.path.join(self.dir.name, name)
        png.write(path, png.Image(width, height, bytes(rgb)))
        return path


class ChecksTest(unittest.TestCase):
    def setUp(self):
        self.frames = Frames(self)
        # Four 8x8 squares in different quadrants plus a gradient strip: plenty of colours, spread out.
        strip = [(x, 28, 1, 4, (4 * x, 255 - 4 * x, 80)) for x in range(64)]
        self.good = self.frames.make("good.png", paint=[(4, 4, 8, 8, (208, 64, 64)), (44, 4, 8, 8, (64, 192, 96)),
                                                        (4, 18, 8, 8, (64, 96, 208)), (44, 18, 8, 8, (224, 192, 64))] + strip)

    def test_good_frame_passes(self):
        self.assertEqual(quiet(checks.main, self.good, "--grid", "4x4", "--min-busy", "6",
                               "--expect", "red:6,6,4,4=#d04040~0", "--expect", "clear:20,8,8,4=#10171f"), 0)

    def test_blank_and_flat_frames_fail(self):
        black = self.frames.make("black.png", clear=(0, 0, 0))
        flat = self.frames.make("flat.png", clear=(90, 90, 90))
        self.assertEqual(quiet(checks.main, black), 1)
        self.assertEqual(quiet(checks.main, flat), 1)
        result = checks.check(flat, checks.argparse.Namespace(min_colors=8, min_stddev=2.0, min_busy=1), [], None)
        self.assertFalse(result["nonblank"]["pass"])
        self.assertEqual(result["nonblank"]["colours"], 1)

    def test_content_in_one_corner_fails_spatial(self):
        corner = self.frames.make("corner.png", paint=[(0, 0, 3, 3, (255, 255, 255))] +
                                  [(x, 1, 1, 1, (x * 20, 0, 0)) for x in range(4, 12)])
        self.assertEqual(quiet(checks.main, corner, "--min-colors", "4"), 0)
        self.assertEqual(quiet(checks.main, corner, "--min-colors", "4", "--grid", "4x4", "--min-busy", "3"), 1)

    def test_expect_wrong_colour_and_outside(self):
        self.assertEqual(quiet(checks.main, self.good, "--expect", "red:6,6,4,4=#00ff00"), 1)
        out = io.StringIO()
        with redirect_stdout(out):
            status = checks.main([self.good, "--expect", "edge:60,30,8,8=#000000"])
        self.assertEqual(status, 1)
        self.assertIn("rectangle outside the frame", out.getvalue())

    def test_json_report(self):
        path = os.path.join(self.frames.dir.name, "r.json")
        quiet(checks.main, self.good, "--grid", "2x2", "--json", path)
        with open(path) as stream:
            data = json.load(stream)
        self.assertTrue(data[0]["pass"])
        self.assertEqual(data[0]["spatial"]["busy_cells"], 4)

    def test_bad_arguments_exit_2(self):
        for extra in (["--grid", "4"], ["--expect", "red:1,2,3=#ffffff"], ["--expect", "red:0,0,0,4=#ffffff"],
                      ["--min-colors", "0"]):
            with self.subTest(extra=extra):
                self.assertEqual(quiet(checks.main, self.good, *extra), 2)
        self.assertEqual(quiet(checks.main, os.path.join(self.frames.dir.name, "missing.png")), 2)


def run_fixture(interval_ms=(5.0,), views=2, samples=100, **extra):
    rows = []
    for i in range(samples):
        rows.append([int(1000 * interval_ms[i % len(interval_ms)]), 1.5, 2.5, 40, 12000, 4096])
    run = dict(label="fixture", renderer="gl_compatibility", adapter="test", viewport=[1920, 1080], vsync=0,
               warmup=10, samples=samples, columns=list(bench_report.COLUMNS), views=[rows] * views,
               unfocused_frames=0)
    run.update(extra)
    return run


class BenchReportTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def save(self, run, name="bench.json"):
        path = os.path.join(self.dir.name, name)
        with open(path, "w") as stream:
            json.dump(run, stream)
        return path

    def test_percentiles_are_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual([bench_report.nearest_rank(values, p) for p in (50, 95, 99, 100)], [50, 95, 99, 100])
        # 98 fast frames and 2 slow ones: p99 sees a slow frame, p95 doesn't.
        run = run_fixture(interval_ms=[5.0] * 98 + [20.0, 30.0], views=1)
        view = bench_report.summarise(run)[0]
        self.assertEqual(view["interval_ms"], {"p50": 5.0, "p95": 5.0, "p99": 20.0})
        self.assertEqual(view["worst_ms"], 30.0)
        self.assertEqual(view["over_target"], 2)
        self.assertFalse(view["pass_target"])

    def test_target_pass_and_fail(self):
        fast = self.save(run_fixture(interval_ms=(8.0, 9.0, 16.0)), "fast.json")
        slow = self.save(run_fixture(interval_ms=(8.0, 17.5)), "slow.json")
        common = ["--expect-renderer", "gl_compatibility", "--expect-size", "1920x1080"]
        self.assertEqual(quiet(bench_report.main, fast, *common), 0)
        self.assertEqual(quiet(bench_report.main, slow, *common), 1)
        self.assertEqual(quiet(bench_report.main, slow, "--target-ms", "0"), 0)
        self.assertEqual(quiet(bench_report.main, slow, "--target-ms", "20"), 0)

    def test_mismatched_settings_fail(self):
        common = ["--expect-renderer", "gl_compatibility", "--expect-size", "1920x1080", "--require-focus"]
        for change in (dict(renderer="forward_plus"), dict(viewport=[1280, 720]), dict(vsync=1),
                       dict(unfocused_frames=3)):
            with self.subTest(change=change):
                self.assertEqual(quiet(bench_report.main, self.save(run_fixture(**change)), *common), 1)

    def test_require_focus_needs_a_valid_count(self):
        """--require-focus measures focus or refuses: a missing, null or impossible count can't pass."""
        args = ["--target-ms", "16.7", "--require-focus"]
        fast = dict(interval_ms=(10.0,), views=1, samples=10)
        self.assertEqual(quiet(bench_report.main, self.save(run_fixture(**fast, unfocused_frames=0)), *args), 0)
        self.assertEqual(quiet(bench_report.main, self.save(run_fixture(**fast, unfocused_frames=1)), *args), 1)
        self.assertEqual(quiet(bench_report.main, self.save(run_fixture(**fast, unfocused_frames=10)), *args), 1)
        missing = run_fixture(**fast)
        del missing["unfocused_frames"]
        bad = {"missing": missing}
        for label, value in (("null", None), ("negative", -1), ("over the sampled frames", 11), ("text", "0"),
                             ("fraction", 0.5), ("boolean", False)):
            bad[label] = run_fixture(**fast, unfocused_frames=value)
        for label, run in bad.items():
            with self.subTest(case=label):
                err = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(err):
                    status = bench_report.main([self.save(run, "focus.json"), *args])
                self.assertEqual(status, 2, label)
                self.assertIn("unfocused_frames", err.getvalue())
        # Two views of 10 samples: up to 20 sampled frames can be counted.
        two = run_fixture(interval_ms=(10.0,), views=2, samples=10, unfocused_frames=20)
        self.assertEqual(quiet(bench_report.main, self.save(two), *args), 1)
        two["unfocused_frames"] = 21
        self.assertEqual(quiet(bench_report.main, self.save(two), *args), 2)

    def test_older_reports_still_work_for_timing(self):
        """Without --require-focus a report that predates the focus count is still read."""
        old = run_fixture(interval_ms=(10.0,), views=1, samples=10)
        del old["unfocused_frames"]
        self.assertEqual(quiet(bench_report.main, self.save(old), "--target-ms", "16.7"), 0)
        old["unfocused_frames"] = None
        self.assertEqual(quiet(bench_report.main, self.save(old), "--target-ms", "16.7"), 0)

    def test_markdown_output(self):
        md = os.path.join(self.dir.name, "r.md")
        quiet(bench_report.main, self.save(run_fixture()), "--markdown", md)
        with open(md) as stream:
            text = stream.read()
        self.assertIn("| fixture | gl_compatibility | 1920x1080 | 1 | 5.000 / 5.000 / 5.000 |", text)
        self.assertIn("Result: PASS", text)

    def test_bad_input_exits_2(self):
        good = run_fixture()
        broken = []
        for key in ("renderer", "views", "columns"):
            run = copy.deepcopy(good)
            del run[key]
            broken.append(run)
        broken.append(dict(copy.deepcopy(good), samples=5))
        short = copy.deepcopy(good)
        short["views"][0] = short["views"][0][:-1]
        broken.append(short)
        zero = copy.deepcopy(good)
        zero["views"] = [[[0] + row[1:] for row in good["views"][0]]]
        broken.append(zero)
        for index, run in enumerate(broken):
            with self.subTest(case=index):
                self.assertEqual(quiet(bench_report.main, self.save(run, f"b{index}.json")), 2)
        self.assertEqual(quiet(bench_report.main, self.save(good), "--percentile", "0"), 2)
        self.assertEqual(quiet(bench_report.main, os.path.join(self.dir.name, "missing.json")), 2)


if __name__ == "__main__":
    unittest.main()
