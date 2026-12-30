"""Synthetic timed runs for ride_blocks.py. Run with unittest discover -s capture/test."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "ride_blocks.py"
SWITCHES = """100 start
101 block 1 off
104 block 2 on
"""
BLOCKS = SWITCHES + "105 end\n"


def sample(t, cost, idle=20, objects=100, extra=""):
    return f"tick t={t} cost={cost} idle={idle} objects={objects} {extra}\n"


class RideBlocks(unittest.TestCase):
    def compare(self, log, *options, blocks=BLOCKS, status=0):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "log"
            switches = Path(folder) / "blocks"
            data.write_text(log, encoding="utf-8")
            switches.write_text(blocks, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-W", "error", str(TOOL), str(data), str(switches),
                 "--line", "^tick ", "--measure", "cost", "--control", "idle", "--scene", "objects", *options],
                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        if status == 2:
            self.assertIn("error:", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("CHECK PASS", result.stdout)
            return result.stderr
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "loom.ride-blocks/1")
        self.assertEqual([line for line in lines if line.startswith("CHECK ")],
                         ["CHECK FAIL ride_blocks" if status else "CHECK PASS ride_blocks"])
        self.assertEqual(sum(line.startswith("VERDICT ") for line in lines), 1)
        return result.stdout

    def test_epoch_and_settle_boundaries(self):
        blocks = "1700000000.1 start\n1700000001.3 block 0 off\n1700000004.3 block 1 on\n"
        log = "".join(sample(t, cost) for t, cost in [(0, 90), (1.2, 80), (2.2, 10), (3.2, 20),
                                                      (4.2, 70), (5.2, 12), (6.2, 12)])
        out = self.compare(log, "--settle", "1", blocks=blocks)
        self.assertIn("LABEL off count=2\n  cost mean=15 median=15", out)
        self.assertIn("LABEL on count=2\n  cost mean=12 median=12", out)
        self.assertIn("RATIO on/off cost=0.800000 idle=1.000000 objects=1.000000", out)
        self.assertIn("VERDICT difference - on/off cost", out)

    def test_switch_includes_exact_timestamp(self):
        out = self.compare(sample(1, 10) + sample(4, 20))
        self.assertIn("PAIR 2/1 on/off cost=2.000000", out)

    def test_line_and_both_filters(self):
        log = ("other t=1 cost=0\n" + sample(1, 90, extra="busy=2 ready=0") +
               sample(2, 80, extra="busy=1 ready=1") + sample(3, 10, extra="busy=2 ready=1") +
               sample(4, 10, extra="busy=3 ready=1"))
        out = self.compare(log, "--where", "busy>=2", "--where", "ready>=1")
        self.assertIn("LABEL off count=1\n  cost mean=10", out)
        self.assertIn("VERDICT no difference", out)

    def test_medians_and_multiple_columns(self):
        log = "".join(sample(t, cost, idle, extra="other=9 ref=2 lights=5")
                      for t, cost, idle in [(1, 2, 8), (2, 4, 9), (3, 12, 13)])
        log += sample(4, 6, 10, extra="other=12 ref=2 lights=5")
        out = self.compare(log, "--measure", "cost,other", "--control", "idle,ref", "--scene", "objects,lights")
        self.assertIn("cost mean=6 median=4", out)
        self.assertIn("idle mean=10 median=9", out)
        self.assertIn("ref mean=2 median=2", out)
        self.assertIn("lights mean=5\n", out)
        self.assertIn("VERDICT difference - on/off other", out)

    def test_control_moves_with_measure(self):
        out = self.compare(sample(1, 10) + sample(4, 8, idle=16), status=1)
        self.assertIn("CONTROL on/off unstable", out)
        self.assertIn("VERDICT no verdict - on control moved", out)

    def test_scene_mismatch(self):
        out = self.compare(sample(1, 10) + sample(4, 20, objects=106), status=1)
        self.assertIn("SCENE on/off mismatch", out)
        self.assertIn("VERDICT no verdict - on scene mismatch (objects)", out)

    def test_thresholds_are_inclusive(self):
        log = sample(1, 10) + sample(4, 9, objects=110)
        out = self.compare(log, "--ratio-bar", ".1", "--scene-tol", ".1")
        self.assertIn("SCENE on/off ok", out)
        self.assertIn("VERDICT difference - on/off cost", out)
        out = self.compare(log, "--ratio-bar", ".11", "--scene-tol", ".1")
        self.assertIn("VERDICT no difference", out)

    def test_repeating_mean_at_threshold(self):
        # 7 divided by (20/3) is exactly 1.05, even though the printed mean is rounded.
        values = [6, 7, 7, 7, 7, 7]
        log = "".join(sample(t, value) for t, value in enumerate(values, 1))
        self.assertIn("VERDICT difference - on/off cost", self.compare(log, blocks=SWITCHES))
        log = "".join(sample(t, 10, idle=value) for t, value in enumerate(values, 1))
        self.assertIn("CONTROL on/off unstable", self.compare(log, blocks=SWITCHES, status=1))

    def test_pairs_reverse_and_disagree(self):
        blocks = SWITCHES + "107 block 3 off\n110 block 4 on\n111 end\n"
        log = sample(1, 10) + sample(4, 15) + sample(7, 20) + sample(10, 30)
        out = self.compare(log, blocks=blocks)
        self.assertIn("PAIR 2/3 on/off cost=0.750000", out)
        self.assertIn("PAIR 4/3 on/off cost=1.500000", out)
        self.assertIn("AGREE on/off cost=2/3", out)
        self.assertIn("RATIO on/off cost=1.500000", out)

    def test_empty_block_never_bridges_neighbors(self):
        blocks = SWITCHES + "107 block 3 off\n110 block 4 on\n111 end\n"
        out = self.compare(sample(1, 5) + sample(10, 10), blocks=blocks)
        self.assertEqual(out.count("skipped (empty block)"), 3)
        self.assertNotIn("AGREE", out)

    def test_first_label_remains_baseline(self):
        blocks = SWITCHES + "107 block 3 fast\n108 end\n"
        out = self.compare(sample(1, 10) + sample(4, 10) + sample(7, 8), blocks=blocks)
        self.assertIn("RATIO fast/off cost=0.800000", out)
        self.assertIn("AGREE fast/on cost=1/1", out)
        self.assertIn("VERDICT difference - fast/off cost", out)
        out = self.compare(sample(4, 10) + sample(7, 8), blocks=blocks, status=1)
        self.assertIn("VERDICT no verdict - no samples for off", out)
        self.assertNotIn("RATIO fast/on", out)

    def test_zero_baselines(self):
        out = self.compare(sample(1, 0) + sample(4, 8), status=1)
        self.assertIn("cost=n/a", out)
        self.assertIn("zero baseline for cost", out)
        out = self.compare(sample(1, 10, idle=0) + sample(4, 8, idle=0), status=1)
        self.assertIn("zero baseline for idle", out)
        self.compare(sample(1, 10, objects=0) + sample(4, 8, objects=0))
        self.compare(sample(1, 10, objects=0) + sample(4, 8, objects=1), status=1)

    def test_bad_schedule(self):
        for blocks in ("", "101 block 1 off\n104 block 2 on", BLOCKS.replace("104", "101"),
                       BLOCKS.replace("on", "off"), BLOCKS + "110 start\n", BLOCKS.replace("101", "99"),
                       SWITCHES + "104 end\n", BLOCKS + "106 block 3 off\n"):
            with self.subTest(blocks=blocks):
                self.compare("", blocks=blocks, status=2)

    def test_bad_rows_and_options(self):
        for log in ("tick t=1 cost=10\n", sample(1, "nan"), sample(1, 10, extra="cost=20"),
                    sample(2, 10) + sample(1, 20)):
            with self.subTest(log=log):
                self.assertIn("log line", self.compare(log, status=2))
        for option, value in [("--line", "["), ("--where", "busy>1"), ("--measure", "idle"),
                              ("--settle", "-1"), ("--scene-tol", "inf"), ("--ratio-bar", "0"),
                              ("--ratio-bar", "1e999999999999999999999999")]:
            with self.subTest(option=option):
                self.compare("", option, value, status=2)

    def test_failed_start_outside_sample_lines(self):
        log = sample(1, 10) + sample(4, 20)
        for marker in ("START FAILED", "failed to start", "start_failed=1", "failed startup"):
            with self.subTest(marker=marker):
                out = self.compare(log + marker + "\n", status=1)
                self.assertIn("VERDICT INCOMPLETE - failed start on log line 3", out)
                self.assertNotIn("RATIO", out)
        self.compare("start_failed=0\nstart failed: false\n" + log)
        out = self.compare("abort\n" + log, "--failed-start", "^abort", status=1)
        self.assertIn("VERDICT INCOMPLETE - failed start", out)

    def test_first_deadline_before_settling_and_filters(self):
        log = sample(1, 10) + sample(4, 20)
        out = self.compare(log, "--first-within", ".99", status=1)
        self.assertIn("VERDICT INCOMPLETE - first sample at 1s exceeds --first-within 0.99s", out)
        self.assertNotIn("LABEL", out)
        out = self.compare(sample(-1, 100) + log, "--first-within", "0", status=1)
        self.assertIn("VERDICT INCOMPLETE - first sample at 1s", out)
        self.compare(log, "--first-within", "1")
        self.compare(sample(0, 50) + log, "--first-within", "0", "--where", "cost>=10")
        self.compare(log, "--first-within", "-1", status=2)

    def test_truncated_final_block(self):
        log = sample(1, 10) + sample(4, 20) + sample(5, 20)
        out = self.compare(log, blocks=SWITCHES, status=1)
        self.assertIn("VERDICT INCOMPLETE - log stops at 5s before last block ends at 7s", out)
        self.assertNotIn("RATIO", out)
        self.compare(log + sample(6, 20), blocks=SWITCHES)
        self.compare(log + sample(8, 20), blocks=SWITCHES, status=1)
        out = self.compare("", blocks=SWITCHES, status=1)
        self.assertIn("VERDICT INCOMPLETE - no measured lines", out)

    def test_explicit_end_and_unfiltered_coverage(self):
        blocks = SWITCHES + "109 end\n"
        log = sample(1, 10) + sample(4, 20) + sample(6, 20)
        self.assertIn("before last block ends at 9s", self.compare(log, blocks=blocks, status=1))
        out = self.compare(log + sample(8, 0) + sample(9, 999), "--where", "cost>=1", blocks=blocks)
        self.assertIn("LABEL on count=2\n  cost mean=20", out)
