"""Tests for job_profile.py on synthetic profiles (no game data). The native side, which writes profiles, is tested by
addons/port_kit/native/test/jobprof/run_test.sh, which also runs this reader over a real dump."""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

import job_profile


def row(key, calls, time_ns, max_ns=None, bytes_in=0, bytes_out=0, atomics=0, wait_ns=0, errors=0):
    return {"key": key, "calls": calls, "time_ns": time_ns, "max_ns": time_ns if max_ns is None else max_ns,
            "bytes_in": bytes_in, "bytes_out": bytes_out, "atomics": atomics, "wait_ns": wait_ns, "errors": errors}


def profile():
    return {"schema": "loom.job-profile/1", "clock": "steady_ns", "active": False,
            "jobs": [{"key": "02:0000c8", "name": "Snd.Mixer", "image": "job_200", "flags": ["stopgap"]},
                     {"key": "02:0000c9", "name": "Edge.Zlib", "image": None, "flags": ["native"]},
                     {"key": "02:0000ca", "name": "Fx.Particles", "image": None, "flags": ["null_zero"]}],
            "max_frames": 3600, "frames_kept": 3, "frames_dropped": 7,
            "frames": [
                {"frame": 8, "jobs": [row("02:0000c8", 2, 4_000_000, 3_000_000, 1024, 2048, wait_ns=500),
                                      row("02:0000c9", 40, 1_000_000, 50_000, 4096, 8192)]},
                {"frame": 9, "jobs": [row("02:0000c8", 1, 1_000_000, bytes_in=512, errors=1),
                                      row("02:0000ca", 5, 10_000, 4_000, bytes_out=100, atomics=5)]},
                {"frame": 10, "jobs": [row("02:0000c9", 60, 2_000_000, 60_000, 6144, 12288, wait_ns=9_000_000),
                                       row("02:0000ff", 1, 5)]}]}


class JobProfile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data, name="profile.json"):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = job_profile.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_totals(self):
        rows, frames = job_profile.totals(job_profile.validate(profile()))
        self.assertEqual(frames, 3)
        by = {r["key"]: r for r in rows}
        mixer = by["02:0000c8"]
        self.assertEqual((mixer["calls"], mixer["time_ns"], mixer["max_ns"], mixer["bytes_in"], mixer["bytes_out"],
                          mixer["errors"], mixer["frames"], mixer["kind"]), (3, 5_000_000, 3_000_000, 1536, 2048, 1, 2,
                                                                              "stopgap"))
        self.assertEqual(by["02:0000c9"]["wait_ns"], 9_000_000)
        self.assertEqual(by["02:0000ff"]["name"], "(not registered)")
        self.assertEqual(by["02:0000ff"]["kind"], "-")
        self.assertAlmostEqual(sum(r["share"] for r in rows), 1.0)
        self.assertAlmostEqual(by["02:0000c9"]["calls_per_frame"], 100 / 3)
        self.assertAlmostEqual(mixer["mean_ns"], 5_000_000 / 3)

    def test_ranking(self):
        rows, _ = job_profile.totals(profile())
        order = lambda by: [r["key"] for r in job_profile.rank(rows, by)]  # noqa: E731
        self.assertEqual(order("time")[:2], ["02:0000c8", "02:0000c9"])
        self.assertEqual(order("calls")[0], "02:0000c9")
        self.assertEqual(order("bytes")[0], "02:0000c9")
        self.assertEqual(order("wait")[0], "02:0000c9")
        self.assertEqual(order("max")[0], "02:0000c8")
        self.assertEqual(order("errors")[0], "02:0000c8")

    def test_frame_range(self):
        data = profile()
        rows, frames = job_profile.totals(data, 9, 9)
        self.assertEqual((frames, sorted(r["key"] for r in rows)), (1, ["02:0000c8", "02:0000ca"]))
        self.assertEqual(job_profile.totals(data, 10, None)[1], 1)
        self.assertEqual(job_profile.totals(data, None, 9)[1], 2)
        self.assertEqual(job_profile.parse_frames("8-9"), (8, 9))
        self.assertEqual(job_profile.parse_frames("-9"), (None, 9))
        self.assertEqual(job_profile.parse_frames("9"), (9, 9))
        with self.assertRaises(job_profile.InputError):
            job_profile.parse_frames("a-b")

    def test_main_table_and_json(self):
        path = self.write(profile())
        out_json = os.path.join(self.dir, "top.json")
        code, out, _ = self.run_main(path, "--top", "2", "--json", out_json)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("PROFILE frames=3 (frames 8-10 kept, 7 dropped) jobs=3 ran=4 time=8.010 ms"))
        self.assertEqual(len(lines), 4)  # the PROFILE line, the heading, two jobs
        self.assertRegex(lines[2], r"^   1 02:0000c8 Snd\.Mixer +stopgap +3 +1\.00 +5\.000 +62\.4%")
        with open(out_json) as f:
            data = json.load(f)
        self.assertEqual((data["schema"], data["frames"], len(data["jobs"])), ("loom.job-profile-totals/1", 3, 4))
        code, out, _ = self.run_main(path, "--quiet", "--frames", "9-9", "--by", "calls")
        self.assertEqual((code, out.count("\n")), (0, 1))
        self.assertIn("frames=1", out)

    def test_empty_profile(self):
        data = profile()
        data["frames"] = []
        code, out, _ = self.run_main(self.write(data))
        self.assertEqual(code, 0)
        self.assertIn("no frames kept", out)
        self.assertIn("no job calls in these frames", out)

    def test_bad_files_exit_2(self):
        def broken(change):
            data = copy.deepcopy(profile())
            change(data)
            return self.write(data, "bad.json")
        cases = {
            "schema": lambda d: d.update(schema="loom.job-profile/2"),
            "negative": lambda d: d["frames"][0]["jobs"][0].update(calls=-1),
            "float": lambda d: d["frames"][0]["jobs"][0].update(time_ns=1.5),
            "bool": lambda d: d["frames"][0]["jobs"][0].update(errors=True),
            "missing counter": lambda d: d["frames"][0]["jobs"][0].pop("wait_ns"),
            "key": lambda d: d["frames"][0]["jobs"][0].update(key="2:c8"),
            "job key": lambda d: d["jobs"][0].update(key="02:C8"),
            "order": lambda d: d["frames"][1].update(frame=8),
            "twice": lambda d: d["frames"][0]["jobs"].append(row("02:0000c8", 1, 1)),
            "max over time": lambda d: d["frames"][0]["jobs"][0].update(max_ns=10**12),
            "time without calls": lambda d: d["frames"][0]["jobs"][0].update(calls=0),
            "no frames list": lambda d: d.pop("frames"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                code, _, err = self.run_main(broken(change))
                self.assertEqual(code, 2)
                self.assertIn("job_profile:", err)
        bad = os.path.join(self.dir, "garbage.json")
        with open(bad, "w") as f:
            f.write("{not json")
        self.assertEqual(self.run_main(bad)[0], 2)
        self.assertEqual(self.run_main(os.path.join(self.dir, "missing.json"))[0], 2)
        self.assertEqual(self.run_main(self.write(profile()), "--top", "0")[0], 2)
        self.assertEqual(self.run_main(self.write(profile()), "--frames", "x")[0], 2)
        self.assertEqual(self.run_main("--by", "nonsense")[0], 2)


if __name__ == "__main__":
    unittest.main()
