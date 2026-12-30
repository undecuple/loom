"""Unit tests for Weft replay's model and checker (replay_model.py, check_replay.py). Standard library only; the
pad drivers and the Godot probes run in replay_test.sh."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_replay  # noqa: E402
import replay_model as rm  # noqa: E402


def text(rows):
    return "".join(r + "\n" for r in rows)


def packet_rows(packets=None):
    return [" ".join(map(str, (t, *p))) for t, p in enumerate(rm.hand_packets() if packets is None else packets)]


class Model(unittest.TestCase):
    def test_the_rational_model_gives_the_hand_table(self):
        self.assertEqual(rm.model_packets(), rm.hand_packets())

    def test_the_hand_table_boundaries(self):
        p = rm.hand_packets()
        button, stick = (0, 64, 0, 128, 128, 128, 128, 0, 0), (0, 1, 1, 0, 255, 128, 192, 255, 0)
        self.assertEqual((p[0], p[39], p[40], p[59]), (button, button, rm.NEUTRAL, rm.NEUTRAL))
        self.assertEqual((p[60], p[90], p[91], p[119]), (stick, stick, rm.NEUTRAL, rm.NEUTRAL))
        self.assertEqual((sum(map(len, p)), sum(1 for q in p if rm.active(q))), (1080, 71))

    def test_durations_compare_as_integer_cross_products(self):
        # 1/4 s from tick 0: t * 4 <= 60 through tick 15. 1/10 s from 0.51 s: the first poll at or after it is
        # tick 31 (30.6 rounded up), then (t - 31) * 10 <= 60 through tick 37.
        p = rm.model_packets("0:0,0,0,0/0.25 0.51:1,0,0,0/0.1", ticks=40)
        self.assertEqual([t for t in range(40) if p[t][2]], list(range(16)) + list(range(31, 38)))
        self.assertEqual((p[30][3], p[31][3]), (128, 255))

    def test_a_button_waits_for_its_own_release(self):
        p = rm.model_packets("0:0x10 0.1:0x10/0.05", ticks=60)
        self.assertEqual([t for t in range(60) if p[t][0]], list(range(40)) + [41, 42, 43, 44])

    def test_the_trace_shape_and_its_first_record(self):
        trace = rm.trace()
        self.assertEqual(len(trace), 120)
        self.assertEqual(trace[0], "0 0 41c5cbd04f48c240 7af15521bd0b82a8 7af15521bd0b82a8 82a8")
        self.assertEqual([r.split()[1] for r in trace[:9]], ["0", "1", "2", "3", "4", "5", "6", "7", "0"])

    def test_the_fixture_refuses_another_function_count(self):
        import make_disc
        with self.assertRaisesRegex(ValueError, "needs 8 functions, not 7"):
            rm.trace(funcs=make_disc.program()[:7])


class Checker(unittest.TestCase):
    def test_clean_streams_pass(self):
        self.assertIsNone(check_replay.check_packets(text(packet_rows())))
        self.assertIsNone(check_replay.check_trace(text(rm.trace())))

    def test_shape_errors_on_both_streams(self):
        for name, rows in (("packets", packet_rows()), ("trace", rm.trace())):
            check = check_replay.check_packets if name == "packets" else check_replay.check_trace
            cases = {
                "delete 73": (rows[:73] + rows[74:], "sequence error: missing tick 73 "),
                "duplicate 73": (rows[:74] + rows[73:], "sequence error: duplicate tick 73 "),
                "reorder 73 and 74": (rows[:73] + [rows[74], rows[73]] + rows[75:], "sequence error: reordered"),
                "append 120": (rows + [rows[0].replace("0 ", "120 ", 1)], "sequence error: extra row 121 (tick 120)"),
                "end early": (rows[:119], "sequence error: missing tick 119 "),
                "malformed": (rows[:5] + [rows[5] + " x"] + rows[6:], "malformed row 6"),
            }
            for case, (bad, want) in cases.items():
                with self.subTest(name=name, case=case):
                    self.assertTrue((check(text(bad)) or "").startswith(want), check(text(bad)))
            with self.subTest(name=name, case="last line cut"):
                self.assertEqual(check(text(rows)[:-7]), "malformed: the last row has no LF (truncated)")

    def test_a_wrong_packet_names_tick_field_and_last_good_tick(self):
        packets = rm.hand_packets()
        packets[60] = rm.NEUTRAL
        self.assertEqual(check_replay.check_packets(text(packet_rows(packets))),
                         "packet mismatch: tick 60 field mask_hi: expected 1, observed 0 (last good tick 59)")

    def test_tick_47_signal_flip_is_caught_where_samples_are_blind(self):
        good = rm.trace()
        bad = list(good)
        fields = bad[47].split(" ")
        fields[5] = f"{int(fields[5], 16) ^ 1:04x}"
        bad[47] = " ".join(fields)
        self.assertEqual(check_replay.check_trace(text(bad)),
                         f"record mismatch: tick 47 field signal: expected {good[47].split()[5]}, observed "
                         f"{fields[5]} (last good tick 46)")
        self.assertEqual(bad[-1], good[-1])                    # the final state agrees
        self.assertEqual(bad[0::2], good[0::2])                # and so does every even tick

    def test_a_self_consistent_wrong_result_still_fails_the_model(self):
        packets = rm.hand_packets()
        import make_disc
        funcs = make_disc.program()
        wrong = [list(f) for f in funcs]
        wrong[5] = wrong[5] + [("xori", 3, 3, 1)]               # function 5 one bit off, state carried on from it
        error = check_replay.check_trace(text(rm.trace(packets, wrong)))
        self.assertTrue(error.startswith("record mismatch: tick 5 field y: "), error)

    def test_the_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trace.txt")
            with open(path, "w") as f:
                f.write(text(rm.trace()))
            p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "check_replay.py"), "trace", path],
                               capture_output=True, text=True)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, "weft replay trace: PASS (120 records match the model)"))
            with open(path, "a") as f:
                f.write("120 0 0000000000000000 0000000000000000 0000000000000000 0000\n")
            p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "check_replay.py"), "trace", path],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("FAIL: sequence error: extra row 121 (tick 120)", p.stdout)


class Variant(unittest.TestCase):
    def test_a_previous_runs_output_is_refused_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "trace.txt"), "w") as f:
                f.write("left behind\n")
            p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "replay_variant.py"), "--work", tmp],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)
            self.assertIn("holds a previous run's output", p.stderr)
            self.assertEqual(os.listdir(tmp), ["trace.txt"])

    def test_the_audit_lists_name_every_test_file(self):
        import replay_variant
        here = {n for n in os.listdir(os.path.join(HERE, "replay"))}
        self.assertLessEqual(here, replay_variant.TEST_NAMES)
        self.assertEqual(set(replay_variant.ADAPTER) | {replay_variant.TEST_UNIT}, here - {"replay_probe.gd",
                                                                                            "absence_probe.gd"})
        with open(os.path.join(os.path.dirname(HERE), "extension", "sources.txt")) as f:
            production = f.read()
        for name in here:
            self.assertNotIn(name, production)


if __name__ == "__main__":
    unittest.main()
