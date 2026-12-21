"""Tests for job_status.py on synthetic layouts, manifests, gate results and allow files (no game data)."""
import contextlib
import io
import json
import os
import tempfile
import unittest

import job_status

TITLES = {"schema": "loom.titles/1", "titles": {"demo": 2, "other": 3}}


def layout(*ids):
    return {"schema": "loom.spu-carve/1", "title": "demo", "pm": [{"key": 2, "name": "Policy"}],
            "images": [{"key": i, "name": f"Job.{i}"} for i in ids]}


def manifest(**jobs):
    """jobs: key string -> flags list."""
    return {"schema": "loom.job-manifest/1", "abi": 1, "frozen": True,
            "jobs": [{"key": k, "name": f"n{k}", "flags": f} for k, f in sorted(jobs.items())]}


BUILD_A, BUILD_B = "sha256:" + "a" * 64, "sha256:" + "b" * 64
RECS_1, RECS_3 = "sha256:" + "1" * 64, "sha256:" + "3" * 64


def result(key, control=None, ok=True, utc="2026-01-01T00:00:00Z", build=BUILD_A, records=RECS_3):
    r = {"schema": "loom.gate-result/1", "unit": f"job:{int(key.replace(':', ''), 16)}", "key": key,
         "control": control, "pass": ok, "records": 3, "utc": utc, "build": build, "records_digest": records}
    if build is ...:
        del r["build"], r["records_digest"]          # a result from before the identities
    return r


def allow(*entries, title="demo"):
    return {"schema": "loom.jobs-allow/1", "title": title,
            "allow": [dict(zip(("key", "kind", "reason", "until"), e)) for e in entries]}


class JobStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.write("titles.json", TITLES)
        self.write("layout.json", layout(200, 201))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def gates(self, key, plain=True, flip=True, noop=True):
        for control, ok in ((None, plain), ("flip", flip), ("noop", noop)):
            if ok is not None:
                self.write(f"results/{key.replace(':', '_')}.{control or 'plain'}.json", result(key, control, ok))

    def put(self, name, key, control=None, **kw):
        self.write(f"results/{name}.json", result(key, control, **kw))

    def run_status(self, *extra, man=None):
        self.write("manifest.json", man or manifest())
        argv = ["--layout", os.path.join(self.dir, "layout.json"), "--manifest", os.path.join(self.dir, "manifest.json"),
                "--titles", os.path.join(self.dir, "titles.json"), "--quiet", *extra]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = job_status.main(argv)
        return rc, out.getvalue()

    def test_all_native_and_gated_passes(self):
        man = manifest(**{"02:000002": ["native"], "02:0000c8": ["native"], "02:0000c9": ["native", "task"]})
        for k in ("02:000002", "02:0000c8", "02:0000c9"):
            self.gates(k)
        rc, out = self.run_status("--results", os.path.join(self.dir, "results"), "--require-all", man=man)
        self.assertEqual(rc, 0, out)
        self.assertIn("native=3", out)
        self.assertIn("native_gated=3", out)
        self.assertTrue(out.rstrip().endswith("JOBS PASS"))

    def test_missing_is_reported_and_fails_only_with_require_all(self):
        man = manifest(**{"02:0000c8": ["native"]})
        rc, out = self.run_status(man=man)
        self.assertEqual(rc, 0, out)
        self.assertIn("missing=1 ", out)                   # Job.201; the policy module is never a missing job
        rc, out = self.run_status("--require-all", man=man)
        self.assertEqual(rc, 1)
        self.assertIn("missing native job", out)

    def test_unexpected_placeholder_fails_until_allowed(self):
        man = manifest(**{"02:0000c8": ["stopgap"], "02:0000c9": ["null_zero"]})
        rc, out = self.run_status(man=man)
        self.assertEqual(rc, 1)
        self.assertIn("unexpected stopgap", out)
        self.assertIn("unexpected null_zero", out)
        self.write("allow.json", allow(("02:0000c8", "stopgap", "native body in progress", "M3"),
                                       ("02:0000c9", "null_zero", "audio later", "M2")))
        rc, out = self.run_status("--allow", os.path.join(self.dir, "allow.json"), man=man)
        self.assertEqual(rc, 0, out)

    def test_allow_kind_must_match(self):
        man = manifest(**{"02:0000c8": ["null_zero"]})
        self.write("allow.json", allow(("02:0000c8", "stopgap", "r", "M3")))
        rc, out = self.run_status("--allow", os.path.join(self.dir, "allow.json"), man=man)
        self.assertEqual(rc, 1)
        self.assertIn("unexpected null_zero", out)
        self.assertIn("stale", out)

    def test_stale_allow_entry_fails(self):
        man = manifest(**{"02:0000c8": ["native"]})
        self.write("allow.json", allow(("02:0000c8", "stopgap", "was a stopgap", "M3")))
        rc, out = self.run_status("--allow", os.path.join(self.dir, "allow.json"), man=man)
        self.assertEqual(rc, 1)
        self.assertIn("stale, the job is not registered as stopgap", out)

    def test_allow_entry_for_a_key_outside_the_layout_fails(self):
        self.write("allow.json", allow(("02:000999", "stopgap", "r", "M3")))
        rc, out = self.run_status("--allow", os.path.join(self.dir, "allow.json"))
        self.assertEqual(rc, 1)
        self.assertIn("not in the layout", out)

    def test_milestone_expires_allow_entries(self):
        man = manifest(**{"02:0000c8": ["stopgap"]})
        self.write("allow.json", allow(("02:0000c8", "stopgap", "r", "M3")))
        a = os.path.join(self.dir, "allow.json")
        self.assertEqual(self.run_status("--allow", a, "--milestone", "M2", man=man)[0], 0)
        rc, out = self.run_status("--allow", a, "--milestone", "M3", man=man)
        self.assertEqual(rc, 1)
        self.assertIn("expired at M3", out)

    def test_native_needs_a_passing_gate_with_controls(self):
        man = manifest(**{"02:0000c8": ["native"]})
        res = os.path.join(self.dir, "results")
        os.makedirs(res)
        rc, out = self.run_status("--results", res, man=man)
        self.assertEqual(rc, 1)
        self.assertIn("gate none", out)
        self.gates("02:0000c8", noop=None)
        rc, out = self.run_status("--results", res, man=man)
        self.assertEqual(rc, 1)
        self.assertIn("gate partial", out)
        self.gates("02:0000c8", flip=False)
        rc, out = self.run_status("--results", res, man=man)
        self.assertIn("gate fail", out)
        self.gates("02:0000c8")
        self.assertEqual(self.run_status("--results", res, man=man)[0], 0)

    def test_newest_result_wins(self):
        man = manifest(**{"02:0000c8": ["native"]})
        self.gates("02:0000c8")
        self.write("results/old/plain.json", result("02:0000c8", None, False, utc="2025-01-01T00:00:00Z"))
        self.assertEqual(self.run_status("--results", os.path.join(self.dir, "results"), man=man)[0], 0)
        self.write("results/new/plain.json", result("02:0000c8", None, False, utc="2027-01-01T00:00:00Z"))
        self.assertEqual(self.run_status("--results", os.path.join(self.dir, "results"), man=man)[0], 1)

    # The plain run and both controls must be one run: the same build of the body and the same records.
    def binding(self):
        self.write("layout.json", layout(200))
        man = manifest(**{"02:0000c8": ["native"]})
        args = ("--results", os.path.join(self.dir, "results"), "--require-all")
        return lambda: self.run_status(*args, man=man)

    def test_old_controls_from_another_record_set_do_not_certify_a_new_run(self):
        status = self.binding()
        self.put("new/plain", "02:0000c8", records=RECS_1, utc="2026-02-01T00:00:00Z")
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("gate partial", out)
        self.put("old/flip", "02:0000c8", "flip", records=RECS_3)
        self.put("old/noop", "02:0000c8", "noop", records=RECS_3)
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("native_gated=0", out)
        self.assertIn("gate stale", out)
        self.assertIn("flip, noop from another record set", out)

    def test_a_reused_results_folder_does_not_mix_builds(self):
        status = self.binding()
        self.put("job.plain", "02:0000c8")
        self.put("job.flip", "02:0000c8", "flip")
        self.put("job.noop", "02:0000c8", "noop")
        self.assertEqual(status()[0], 0)
        # the body rebuilt, then only the plain run repeated into the same folder
        self.put("job.plain", "02:0000c8", build=BUILD_B, utc="2026-02-01T00:00:00Z")
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("flip, noop from another build of the body", out)

    def test_a_partial_rerun_is_not_a_pass(self):
        status = self.binding()
        self.put("a/plain", "02:0000c8")
        self.put("a/flip", "02:0000c8", "flip")
        self.put("a/noop", "02:0000c8", "noop")
        self.put("b/plain", "02:0000c8", build=BUILD_B, utc="2026-02-01T00:00:00Z")
        self.put("b/flip", "02:0000c8", "flip", build=BUILD_B, utc="2026-02-01T00:00:00Z")
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("noop from another build of the body", out)
        self.put("b/noop", "02:0000c8", "noop", build=BUILD_B, utc="2026-02-01T00:00:01Z")
        rc, out = status()
        self.assertEqual(rc, 0, out)
        self.assertIn("native_gated=1", out)

    def test_a_newer_control_for_a_rebuilt_body_needs_its_own_plain_run(self):
        status = self.binding()
        self.gates("02:0000c8")
        self.put("rebuilt/flip", "02:0000c8", "flip", build=BUILD_B, utc="2026-02-01T00:00:00Z")
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("plain, noop from another build of the body", out)

    def test_mismatched_recordings_fail(self):
        status = self.binding()
        self.put("p", "02:0000c8", records=RECS_1, utc="2026-02-01T00:00:00Z")
        self.put("f", "02:0000c8", "flip", records=RECS_1, utc="2026-02-01T00:00:00Z")
        self.put("n", "02:0000c8", "noop", records=RECS_3)
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("noop from another record set", out)

    def test_results_without_identities_are_not_counted(self):
        status = self.binding()
        for name, control in (("p", None), ("f", "flip"), ("n", "noop")):
            self.put(name, "02:0000c8", control, build=...)
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("gate unbound", out)
        self.assertIn("no build or record-set identity", out)
        for name, control in (("p", None), ("f", "flip"), ("n", "noop")):
            self.put(name, "02:0000c8", control, build=None)       # a build that couldn't read its executable
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("gate unbound", out)

    def test_runs_at_the_same_second_from_two_builds_are_ambiguous(self):
        status = self.binding()
        for name, control in (("p", None), ("f", "flip"), ("n", "noop")):
            self.put("a/" + name, "02:0000c8", control)
        self.put("b/p", "02:0000c8", build=BUILD_B)
        rc, out = status()
        self.assertEqual(rc, 1, out)
        self.assertIn("newest results come from more than one run", out)

    def test_manifest_abi_and_frozen_state_are_checked(self):
        man = manifest(**{"02:0000c8": ["native"]})
        self.gates("02:0000c8")
        res = os.path.join(self.dir, "results")
        self.assertEqual(self.run_status("--results", res, man=man)[0], 0)
        rc, out = self.run_status("--results", res, man=dict(man, abi=99))
        self.assertEqual(rc, 1, out)
        self.assertIn("manifest: job ABI 99, but this Loom's job ABI is 1", out)
        self.assertIn("native_gated=0", out)
        rc, out = self.run_status("--results", res, man=dict(man, frozen=False))
        self.assertEqual(rc, 1, out)
        self.assertIn("manifest: written before pk_jobs_freeze", out)
        self.assertIn("native_gated=0", out)
        no_abi = {k: v for k, v in man.items() if k != "abi"}
        rc, out = self.run_status(man=no_abi)
        self.assertEqual(rc, 1, out)
        self.assertIn("manifest: job ABI None", out)

    def test_the_job_abi_comes_from_pk_job_h(self):
        self.assertEqual(job_status.job_abi(), 1)

    def test_key_with_another_title_tag_is_not_in_the_layout(self):
        man = manifest(**{"03:0000c8": ["native"]})
        rc, out = self.run_status(man=man)
        self.assertEqual(rc, 1)
        self.assertIn("03:0000c8", out)
        self.assertIn("not in the layout", out)

    def test_every_body_says_what_it_is(self):
        man = manifest(**{"02:0000c8": ["task"], "02:0000c9": ["native", "stopgap"]})
        rc, out = self.run_status(man=man)
        self.assertEqual(rc, 1)
        self.assertIn("has none of the flags", out)
        self.assertIn("conflicting flags native, stopgap", out)

    def test_bad_inputs_exit_2(self):
        self.write("allow.json", {"schema": "loom.jobs-allow/1", "title": "demo",
                                  "allow": [{"key": "02:0000c8", "kind": "native", "reason": "r", "until": "M3"}]})
        rc, out = self.run_status("--allow", os.path.join(self.dir, "allow.json"))
        self.assertEqual(rc, 2)
        self.assertIn("kind 'native'", out)
        self.write("allow.json", allow(("02:0000c8", "stopgap", "", "M3")))
        self.assertEqual(self.run_status("--allow", os.path.join(self.dir, "allow.json"))[0], 2)
        self.write("allow.json", allow(("02:0000c8", "stopgap", "r", "soon")))
        self.assertEqual(self.run_status("--allow", os.path.join(self.dir, "allow.json"))[0], 2)
        self.write("allow.json", allow(("02:0000c8", "stopgap", "r", "M3"), title="other"))
        self.assertEqual(self.run_status("--allow", os.path.join(self.dir, "allow.json"))[0], 2)
        self.assertEqual(self.run_status(man={"schema": "loom.job-manifest/1", "jobs": [{"key": "2:c8"}]})[0], 2)
        self.write("layout.json", dict(layout(200), title="nobody"))
        self.assertEqual(self.run_status()[0], 2)

    def test_policy_module_and_wrapper_elfs_are_not_jobs(self):
        lay = layout(200, 201)
        lay["scan"] = {"wrapper": {"payload_off": 128}}
        lay["images"] += [{"key": 31, "kind": "spu_elf", "va": "0x10000", "name": "wrapper"},
                          {"key": 32, "kind": "spu_elf", "va": "0x20000", "name": "task"},
                          {"key": 300, "kind": "job_wrapped", "va": "0x10080", "name": "Job.W"}]
        self.write("layout.json", lay)
        rc, out = self.run_status("--require-all", "--json", os.path.join(self.dir, "s.json"), man=manifest(
            **{"02:0000c8": ["native"], "02:0000c9": ["native"], "02:00012c": ["native"]}))
        self.assertEqual(rc, 1, out)                       # the plain SPU ELF is a key, and nothing is registered for it
        with open(os.path.join(self.dir, "s.json")) as f:
            report = json.load(f)
        self.assertEqual((report["counts"]["layout"], report["counts"]["not_jobs"]), (4, 2))  # not the pm, the wrapper
        self.assertEqual(report["problems"], ["02:000020 task: missing native job (nothing registered)"])
        self.assertNotIn("02:00001f", [r["key"] for r in report["rows"]])
        rc, out = self.run_status(man=manifest(**{"02:000002": ["native"]}))     # registering the pm is still fine
        self.assertNotIn("not in the layout", out)

    def test_json_report(self):
        man = manifest(**{"02:0000c8": ["stopgap"]})
        self.write("allow.json", allow(("02:0000c8", "stopgap", "r", "M3")))
        out = os.path.join(self.dir, "status.json")
        rc, _ = self.run_status("--allow", os.path.join(self.dir, "allow.json"), "--json", out, man=man)
        self.assertEqual(rc, 0)
        with open(out) as f:
            data = json.load(f)
        self.assertEqual(data["schema"], "loom.job-status/1")
        self.assertEqual(data["counts"]["stopgap"], 1)
        self.assertEqual([r["allowed_until"] for r in data["rows"] if r["key"] == "02:0000c8"], ["M3"])


if __name__ == "__main__":
    unittest.main()
