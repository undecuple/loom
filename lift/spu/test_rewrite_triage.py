"""Tests for rewrite_triage.py on synthetic status reports and job profiles (no game data), including a status report
made by job_status.py itself from a synthetic layout, manifest and allow file."""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

import job_status
import rewrite_triage

MS = 1_000_000
FLAGS = {"02:0000c8": "stopgap", "02:0000c9": "stopgap", "02:0000ca": "null_zero", "02:0000cb": "native",
         "02:0000cc": "stopgap", "02:0000cd": "null"}


def status():
    return {"schema": "loom.job-status/1", "title": "demo", "milestone": None, "counts": {},
            "rows": [{"key": k, "name": f"Job.{k[-2:]}", "kind": kind, "gate": None,
                      "allowed_until": None if kind == "native" else "M3"} for k, kind in FLAGS.items()],
            "problems": []}


def row(key, calls, time_ns):
    return {"key": key, "calls": calls, "time_ns": time_ns, "max_ns": time_ns // max(calls, 1), "bytes_in": calls * 16,
            "bytes_out": calls * 32, "atomics": 0, "wait_ns": 0, "errors": 0}


def profile():
    """Two frames. c8: 4 costly calls; c9: 200 cheap calls; ca: 20 calls; cb (native): the most time; cd (null): one
    call in frame 1; cc never runs."""
    frame = lambda n, extra: {"frame": n, "jobs": [row("02:0000c8", 2, 4 * MS), row("02:0000c9", 100, 1 * MS),  # noqa: E731
                                                  row("02:0000ca", 10, MS // 2), row("02:0000cb", 5, 10 * MS)] + extra}
    return {"schema": "loom.job-profile/1", "clock": "steady_ns", "active": False,
            "jobs": [{"key": k, "name": f"Job.{k[-2:]}", "image": None, "flags": [kind]} for k, kind in FLAGS.items()],
            "max_frames": 3600, "frames_kept": 2, "frames_dropped": 0,
            "frames": [frame(1, [row("02:0000cd", 1, MS // 10)]), frame(2, [])]}


class RewriteTriage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def run_main(self, *argv, st=None, prof=None):
        args = ["--status", self.write("status.json", st or status()),
                "--profile", self.write("profile.json", prof or profile()), *argv]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rewrite_triage.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_ranking_and_scores(self):
        jobs, frames, problems = rewrite_triage.triage(status(), profile())
        self.assertEqual((frames, problems), (2, []))
        self.assertEqual([j["key"] for j in jobs], ["02:0000c9", "02:0000c8", "02:0000ca", "02:0000cc"])
        total = 2 * (4 + 1 + 0.5 + 10) * MS + MS // 10
        by = {j["key"]: j for j in jobs}
        self.assertAlmostEqual(by["02:0000c9"]["score"], (2 * MS / total) * 100)
        self.assertAlmostEqual(by["02:0000c8"]["score"], (8 * MS / total) * 2)
        self.assertAlmostEqual(by["02:0000ca"]["share"], MS / total)
        self.assertEqual((by["02:0000cc"]["ran"], by["02:0000cc"]["score"], by["02:0000cc"]["rank"]), (False, 0.0, 4))
        self.assertEqual(by["02:0000c8"]["calls"], 4)
        self.assertEqual(by["02:0000c8"]["allowed_until"], "M3")

    def test_native_never_ranked_null_on_request(self):
        jobs, _, _ = rewrite_triage.triage(status(), profile())
        self.assertNotIn("02:0000cb", [j["key"] for j in jobs])
        self.assertNotIn("02:0000cd", [j["key"] for j in jobs])
        jobs, _, _ = rewrite_triage.triage(status(), profile(), kinds=("null",))
        self.assertEqual([j["key"] for j in jobs], ["02:0000cd"])

    def test_ties_go_to_longer_time_then_key(self):
        prof = profile()
        for frame in prof["frames"]:
            frame["jobs"] = [r for r in frame["jobs"] if r["key"] not in ("02:0000c8", "02:0000ca")]
        st = status()
        jobs, _, _ = rewrite_triage.triage(st, prof, kinds=("stopgap", "null_zero"))
        self.assertEqual([j["key"] for j in jobs], ["02:0000c9", "02:0000c8", "02:0000ca", "02:0000cc"])
        self.assertEqual([j["ran"] for j in jobs], [True, False, False, False])

    def test_frame_range(self):
        jobs, frames, _ = rewrite_triage.triage(status(), profile(), kinds=("null",), first=2, last=2)
        self.assertEqual((frames, jobs[0]["ran"]), (1, False))
        code, out, _ = self.run_main("--kinds", "null", "--frames", "1")
        self.assertEqual(code, 0)
        self.assertIn("TRIAGE demo PASS placeholders=1 ran=1 not_run=0 frames=1 first=02:0000cd", out)

    def test_main_text_and_json(self):
        out_json = os.path.join(self.dir, "triage.json")
        code, out, _ = self.run_main("--top", "2", "--json", out_json)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 4)  # heading, two jobs, result
        self.assertRegex(lines[1], r"^   1 02:0000c9 Job\.c9 +stopgap +\d+\.\d{4} ")
        self.assertEqual(lines[-1], "TRIAGE demo PASS placeholders=4 ran=3 not_run=1 frames=2 first=02:0000c9")
        with open(out_json) as f:
            data = json.load(f)
        self.assertEqual((data["schema"], data["title"], len(data["jobs"]), data["problems"]),
                         ("loom.rewrite-triage/1", "demo", 4, []))
        code, out, _ = self.run_main("--quiet")
        self.assertEqual((code, out.count("\n")), (0, 1))
        code, out, _ = self.run_main()
        self.assertIn("not run", out)

    def test_kind_mismatch_fails(self):
        prof = profile()
        prof["jobs"][0]["flags"] = ["native"]  # the profile's build had c8 native already
        code, out, _ = self.run_main(prof=prof)
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM kind mismatch: 02:0000c8 Job.c8: stopgap in the status report, native in the profile",
                      out)
        self.assertIn("TRIAGE demo FAIL", out)

    def test_bad_inputs_exit_2(self):
        bad_status = copy.deepcopy(status())
        bad_status["rows"][0]["key"] = "2:c8"
        cases = [
            ("status schema", dict(st=dict(status(), schema="loom.job-status/2")), []),
            ("status key", dict(st=bad_status), []),
            ("profile", dict(prof=dict(profile(), schema="x")), []),
            ("kinds", {}, ["--kinds", "native"]),
            ("empty kinds", {}, ["--kinds", ","]),
            ("top", {}, ["--top", "-1"]),
            ("frames", {}, ["--frames", "x"]),
        ]
        for name, files, extra in cases:
            with self.subTest(name):
                code, _, err = self.run_main(*extra, **files)
                self.assertEqual(code, 2)
                self.assertIn("rewrite_triage:", err)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(rewrite_triage.main(["--status", "x.json"]), 2)

    def test_status_from_job_status(self):
        """End to end: job_status.py writes the report from a synthetic layout, manifest and allow file."""
        self.write("titles.json", {"schema": "loom.titles/1", "titles": {"demo": 2}})
        self.write("layout.json", {"schema": "loom.spu-carve/1", "title": "demo",
                                   "images": [{"key": int(k[-6:], 16), "name": f"Job.{k[-2:]}"} for k in FLAGS]})
        self.write("manifest.json", {"schema": "loom.job-manifest/1", "abi": 1, "frozen": True,
                                     "jobs": [{"key": k, "name": f"Job.{k[-2:]}", "flags": [v]}
                                              for k, v in FLAGS.items()]})
        self.write("allow.json", {"schema": "loom.jobs-allow/1", "title": "demo",
                                  "allow": [{"key": k, "kind": v, "reason": "synthetic", "until": "M3"}
                                            for k, v in FLAGS.items() if v != "native"]})
        report = os.path.join(self.dir, "report.json")
        with contextlib.redirect_stdout(io.StringIO()):
            code = job_status.main(["--layout", os.path.join(self.dir, "layout.json"),
                                    "--manifest", os.path.join(self.dir, "manifest.json"),
                                    "--allow", os.path.join(self.dir, "allow.json"),
                                    "--titles", os.path.join(self.dir, "titles.json"), "--json", report, "--quiet"])
        self.assertEqual(code, 0)
        with open(report) as f:
            made = json.load(f)
        jobs, _, problems = rewrite_triage.triage(rewrite_triage.load_status(report), profile())
        self.assertEqual(problems, [])
        self.assertEqual([j["key"] for j in jobs], ["02:0000c9", "02:0000c8", "02:0000ca", "02:0000cc"])
        self.assertEqual({j["allowed_until"] for j in jobs}, {"M3"})
        self.assertEqual(made["title"], "demo")


if __name__ == "__main__":
    unittest.main()
