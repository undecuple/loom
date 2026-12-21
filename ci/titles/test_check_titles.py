"""Tests for check_titles.py on synthetic titles (no game data): the SPU executable from lift/spu/synth.py and the
import table ELF from lift/imports' tests. A changed byte in a job image and a changed lift count are planted."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "lift", "spu"))
sys.path.insert(0, os.path.join(ROOT, "lift", "imports"))
import check_titles  # noqa: E402
import synth  # noqa: E402
from test_imports import MODULES, make_elf  # noqa: E402

LIFT_STUB = '''import json, os, sys
a = sys.argv
out = a[a.index("--json") + 1]
json.dump({"schema": "loom.lift-coverage/1", "counts": {"lifted functions": int(os.environ.get("STUB_LIFTED", "5")),
           "gap": 1}}, open(out, "w"))
'''


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = check_titles.main(list(argv))
    return rc, out.getvalue()


class CheckTitles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="titles-test.")
        self.put("rc1/EBOOT.ELF", synth.build())
        self.put("rc1/spu-layout.json", json.dumps(synth.layout(title="rc1")).encode())
        self.put("kz3/EBOOT.ELF", make_elf(MODULES))
        self.put("kz3/registry.json", json.dumps({"schema": "loom.import-registry/1", "title": "kz3", "imports": [
            {"nid": "0x11111111", "module": "sysPrxForUser", "name": "a", "status": "native"},
            {"nid": "0x22222222", "module": "sysPrxForUser", "name": "b", "status": "native"},
            {"nid": "0x33333333", "module": "cellFs", "name": "c", "status": "reviewed-stub", "note": "n"}],
            "syscalls": []}).encode())
        self.config = self.put("config.json", json.dumps({"schema": "loom.title-check/1", "titles": {
            "rc1": {"elf": self.path("rc1/EBOOT.ELF"), "spu": {"layout": self.path("rc1/spu-layout.json")}},
            "kz3": {"elf": self.path("kz3/EBOOT.ELF"), "imports": {"registry": self.path("kz3/registry.json")}}}}).encode())

    def tearDown(self):
        shutil.rmtree(self.dir)

    def path(self, rel):
        return os.path.join(self.dir, rel)

    def put(self, rel, data):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "wb") as f:
            f.write(data)
        return self.path(rel)

    def results(self, out):
        with open(os.path.join(out, "results.json")) as f:
            return json.load(f)

    def test_run_counts_and_compare_same(self):
        rc, text = run("run", "--config", self.config, "--out", self.path("main"))
        self.assertEqual(rc, 0, text)
        self.assertIn("rc1 carve: exit 0; consts 1, images job 3, images job_wrapped 1, images pm 1, images spu_elf 3, "
                      "carved bytes recorded", text)
        self.assertIn("rc1 jobs: exit 1;", text)                 # an empty manifest: every job is missing
        self.assertIn("kz3 imports: exit 0; imported functions 3, modules 2, status imports 3", text)
        self.assertNotIn(self.dir, text)                         # no paths printed
        r = self.results(self.path("main"))
        self.assertEqual(r["schema"], "loom.title-check-result/1")
        self.assertEqual(r["titles"]["rc1"]["jobs"]["counts"]["missing"], 6)   # two tasks and four jobs
        self.assertEqual(set(r["titles"]["kz3"]), {"imports"})   # no spu or lift section: skipped
        rc, _ = run("run", "--config", self.config, "--out", self.path("branch"))
        rc, text = run("compare", self.path("main/results.json"), self.path("branch/results.json"))
        self.assertEqual(rc, 0, text)
        self.assertIn("TITLES SAME", text)

    def test_compare_names_what_changed(self):
        run("run", "--config", self.config, "--out", self.path("main"))
        exe = bytearray(synth.build())
        exe[synth.JOB_A + 0x40] ^= 0xFF                          # planted: one byte inside a job image
        self.put("rc1/EBOOT.ELF", bytes(exe))
        run("run", "--config", self.config, "--out", self.path("branch"))
        rc, text = run("compare", self.path("main/results.json"), self.path("branch/results.json"))
        self.assertEqual(rc, 1, text)
        self.assertIn("rc1 carve: carved bytes changed", text)
        self.assertIn("rc1 jobs: same", text)
        self.assertIn("TITLES DIFFER in 1 steps", text)

    def test_another_checkout_and_its_lift_counts(self):
        fake = self.path("fake-loom")
        for part in ("spu", "imports"):
            os.makedirs(os.path.join(fake, "lift"), exist_ok=True)
            os.symlink(os.path.join(ROOT, "lift", part), os.path.join(fake, "lift", part))
        self.put("fake-loom/lift/ppu/lift_coverage.py", LIFT_STUB.encode())
        with open(self.config) as f:
            cfg = json.load(f)
        cfg["titles"]["rc1"]["lift"] = {"functions": "f.json", "recomp_dir": "r", "code_end": "0x1", "toc": "0x2"}
        self.put("config.json", json.dumps(cfg).encode())
        rc, text = run("run", "--config", self.config, "--out", self.path("a"), "--loom", fake, "--title", "rc1")
        self.assertEqual(rc, 0, text)
        self.assertIn("rc1 lift: exit 0; gap 1, lifted functions 5", text)
        os.environ["STUB_LIFTED"] = "4"                          # planted: the branch lifts one function less
        try:
            run("run", "--config", self.config, "--out", self.path("b"), "--loom", fake, "--title", "rc1")
        finally:
            del os.environ["STUB_LIFTED"]
        rc, text = run("compare", self.path("a/results.json"), self.path("b/results.json"))
        self.assertEqual(rc, 1, text)
        self.assertIn("rc1 lift: lifted functions 5 -> 4", text)

    def test_allowed_stopgaps(self):
        keys = ["10:00001e", "10:00001f", "10:0000c8", "10:0000c9", "10:0000ca", "10:0000cb"]
        man = self.put("rc1/manifest.json", json.dumps({"schema": "loom.job-manifest/1", "abi": 1, "frozen": True,
            "jobs": [{"key": k, "name": f"n{k}", "flags": ["stopgap"]} for k in keys]}).encode())
        allow = self.put("rc1/allow.json", json.dumps({"schema": "loom.jobs-allow/1", "title": "rc1", "allow": [
            {"key": k, "kind": "stopgap", "reason": "native body in progress", "until": "M3"} for k in keys]}).encode())
        with open(self.config) as f:
            cfg = json.load(f)
        cfg["titles"]["rc1"]["spu"]["manifest"] = man
        self.put("config.json", json.dumps(cfg).encode())
        rc, text = run("run", "--config", self.config, "--out", self.path("a"), "--title", "rc1")
        self.assertIn("rc1 jobs: exit 1;", text)                 # stopgaps nobody allowed
        cfg["titles"]["rc1"]["spu"]["allow"] = allow
        self.put("config.json", json.dumps(cfg).encode())
        rc, text = run("run", "--config", self.config, "--out", self.path("b"), "--title", "rc1")
        self.assertIn("rc1 jobs: exit 0;", text)
        self.assertIn("stopgap 6", text)

    def test_refusals(self):
        repo = self.path("repo")
        os.makedirs(repo)
        subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
        rc, text = run("run", "--config", self.config, "--out", os.path.join(repo, "out"))
        self.assertEqual(rc, 2, text)                            # output where git would commit it
        self.assertIn("not ignored", text)
        os.makedirs(self.path("busy"))
        self.put("busy/x", b"x")
        self.assertEqual(run("run", "--config", self.config, "--out", self.path("busy"))[0], 2)
        rc, text = run("run", "--config", self.config, "--out", self.path("o"), "--title", "nope")
        self.assertEqual(rc, 2)
        self.assertIn("no title nope", text)
        self.assertEqual(run("compare", self.config, self.config)[0], 2)


if __name__ == "__main__":
    unittest.main()
