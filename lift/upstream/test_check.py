#!/usr/bin/env python3
"""Tests for check.py on a synthetic toolkit repository and a synthetic Loom tree (no game data, no network).

Each test builds a tiny toolkit git repository and a Loom tree whose lift/ppu and lift/spu records (pinned.py,
pin_series.py, PINNED.txt, files.txt, series.txt, patches, carried files) are made by Loom's own pin tools, then checks
one candidate commit. Every run checks that no byte and no git status changed in either tree."""
import hashlib
import io
import json
import os
import re
import shutil
import signal
import time
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOOM = HERE.parents[1]
sys.path.insert(0, str(HERE))
import check  # noqa: E402

# Fixed identity, dates and config, so two fixtures in different folders get the same commit ids.
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+0000",
           "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+0000", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"}


def git(cwd, *args):
    env = dict(os.environ, **GIT_ENV)
    return subprocess.run(["git", "-C", str(cwd)] + list(args), check=True, capture_output=True, env=env,
                          text=True).stdout.strip()


def numbered(prefix, n=20):
    return "".join(f"{prefix} {i}\n" for i in range(1, n + 1))


def hunk(path, prefix, at, new, old=None):
    """Line `at` of a numbered file (or `old` there) becomes `new`, with one context line on each side."""
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -{at - 1},3 +{at - 1},3 @@\n"
            f" {prefix} {at - 1}\n-{old or f'{prefix} {at}'}\n+{new}\n {prefix} {at + 1}\n")


PPU, SPU, CREATED = "tools/ppu_lifter.py", "tools/spu_lifter.py", "runtime/ppu_new.h"
BASE_FILES = {PPU: numbered("ppu"), SPU: numbered("spu"), "runtime/other.c": "other\n",
              "LICENSE": "Synthetic licence text.\n"}
# 0002 depends on 0001 (it changes 0001's line again); 0003 creates a listed file; 1166-same.patch exists in both
# series with different contents.
PPU_SERIES = [
    ("0001-a.patch", hunk(PPU, "ppu", 3, "ppu 3 A")),
    ("0002-b.patch", hunk(PPU, "ppu", 3, "ppu 3 AB", old="ppu 3 A")),
    ("0003-create.patch", f"diff --git a/{CREATED} b/{CREATED}\nnew file mode 100644\n--- /dev/null\n"
                          f"+++ b/{CREATED}\n@@ -0,0 +1 @@\n+created\n"),
    ("1166-same.patch", hunk(PPU, "ppu", 15, "ppu 15 P")),
]
SPU_SERIES = [
    ("0001-s.patch", hunk(SPU, "spu", 5, "spu 5 S")),
    ("1166-same.patch", hunk(SPU, "spu", 15, "spu 15 S")),
]
PIN_COMMIT = re.compile(r'^COMMIT = "[0-9a-f]{40}"', re.M)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class Fixture:
    def __init__(self, top):
        self.top = Path(top)
        self.toolkit, self.root, self.out = self.top / "toolkit", self.top / "loom", self.top / "out"
        self.out.mkdir(parents=True)
        for rel, text in BASE_FILES.items():
            write(self.toolkit / rel, text)
        git(self.toolkit, "-c", "init.defaultBranch=main", "init", "-q")
        git(self.toolkit, "add", "-A")
        git(self.toolkit, "commit", "-q", "-m", "base")
        self.base = git(self.toolkit, "rev-parse", "HEAD")
        ppu, spu = self.root / "lift" / "ppu", self.root / "lift" / "spu"
        text = (LOOM / "lift" / "ppu" / "pinned.py").read_text(encoding="utf-8")
        assert len(PIN_COMMIT.findall(text)) == 1
        write(ppu / "pinned.py", PIN_COMMIT.sub(f'COMMIT = "{self.base}"', text))
        shutil.copy2(LOOM / "lift" / "ppu" / "pin_series.py", ppu / "pin_series.py")
        write(spu / "pinned.py", (LOOM / "lift" / "spu" / "pinned.py").read_text(encoding="utf-8"))
        for d, files, series in ((ppu, [PPU, CREATED], PPU_SERIES), (spu, [SPU], SPU_SERIES)):
            write(d / "files.txt", "".join(f + "\n" for f in files))
            write(d / "series.txt", "".join(f"loom {name}\n" for name, _ in series))
            for name, body in series:
                write(d / "patches" / name, body)
            self.tool(ppu / "pin_series.py", "--toolkit", self.toolkit, "--commit", self.base, "--files",
                      d / "files.txt", "--series", d / "series.txt", "--dir", f"loom={d / 'patches'}",
                      "--out", d / "ps3recomp")
            write(d / "ps3recomp" / "LICENSE", BASE_FILES["LICENSE"])
            self.tool(d / "pinned.py", "--write")
        git(self.root, "-c", "init.defaultBranch=main", "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "loom")

    def tool(self, *argv):
        subprocess.run([sys.executable, "-I", "-B"] + [str(a) for a in argv], check=True, capture_output=True)

    def candidate(self, changes):
        """A commit on the base with CHANGES ({path: text, or None to delete})."""
        git(self.toolkit, "checkout", "-q", "--detach", self.base)
        for rel, text in changes.items():
            if text is None:
                (self.toolkit / rel).unlink()
            else:
                write(self.toolkit / rel, text)
        git(self.toolkit, "add", "-A")
        git(self.toolkit, "commit", "-q", "--allow-empty", "-m", "candidate")
        sha = git(self.toolkit, "rev-parse", "HEAD")
        git(self.toolkit, "checkout", "-q", "--detach", self.base)
        return sha

    def snapshot(self):
        state = {}
        for tree in (self.toolkit, self.root):
            for dirpath, _, names in os.walk(tree):
                for n in names:
                    p = Path(dirpath) / n
                    state[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
            state[f"status {tree}"] = git(tree, "status", "--porcelain", "--untracked-files=all")
        return state


def line(path, at, new):
    lines = BASE_FILES[path].splitlines(keepends=True)
    lines[at - 1] = new + "\n"
    return "".join(lines)


HANG = """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
with open(@PIDS@ + ".part", "w") as f:
    f.write(f"{os.getpid()} {child.pid}\\n")
os.replace(@PIDS@ + ".part", @PIDS@)
time.sleep(300)
"""


def read_pids(path):
    """The PIDs the hanging tool recorded (written whole, by rename), or [] before it has."""
    try:
        return [int(x) for x in Path(path).read_text(encoding="utf-8").split()]
    except FileNotFoundError:
        return []


def kill_left(path):
    """Stops, by its own PID, whatever the hanging tool recorded and is still running (only processes a test
    started)."""
    for pid in read_pids(path):
        if not gone(pid, wait=0):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def gone(pid, wait=5.0):
    """True once no process PID exists, or only as a zombie its new parent will reap (seen in /proc where it exists)."""
    end = time.monotonic() + wait
    while True:
        if os.path.isdir("/proc"):
            try:
                with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
                    if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                        return True
            except FileNotFoundError:
                return True
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


class UpstreamCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="loom-upstream-test.")
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.fx = Fixture(Path(self.tmp) / "a")

    def run_check(self, candidate, fx=None, json_path=None, extra=(), env=None, toolkit=None):
        fx = fx or self.fx
        out = Path(json_path) if json_path else fx.out / "report.json"
        before = fx.snapshot()
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env or {}), redirect_stdout(buf):
            rc = check.main(["--toolkit", str(toolkit or fx.toolkit), "--candidate", candidate, "--json", str(out),
                             "--root", str(fx.root)] + list(extra))
        self.assertEqual(fx.snapshot(), before, "a source tree changed")
        report = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else None
        return rc, report, buf.getvalue()

    def statuses(self, report, cpu):
        return [(p["name"], p["status"]) + ((p["hint"],) if "hint" in p else ()) for p in report["cpus"][cpu]["patches"]]

    def classes(self, report):
        return {row["path"]: row["class"] for row in report["paths"]}

    def assertBaseOk(self, report):
        self.assertTrue(report["base_verified"])
        for cpu in check.CPUS:
            c = report["base_checks"][cpu]
            self.assertTrue(c["pinned"]["ok"] and c["compare"]["ok"] and c["license"] and c["replay"], cpu)

    def test_unchanged_candidate(self):
        rc, report, out = self.run_check(self.fx.base)
        self.assertEqual((rc, report["verdict"]), (0, "compatible"), out)
        self.assertBaseOk(report)
        self.assertEqual(report["schema"], "loom.upstream-check/1")
        self.assertEqual(self.classes(report), {"LICENSE": "unchanged", CREATED: "created", PPU: "unchanged",
                                                SPU: "unchanged"})
        self.assertEqual({k: report["cpus"]["ppu"][k] for k in ("total", "applied", "failed", "not_run")},
                         {"total": 4, "applied": 4, "failed": 0, "not_run": 0})
        self.assertEqual(report["cpus"]["spu"]["applied"], 2)
        self.assertIsNone(report["first_failure"])
        self.assertTrue(out.startswith("UPSTREAM COMPATIBLE"), out)

    def test_unrelated_change(self):
        rc, report, _ = self.run_check(self.fx.candidate({"runtime/other.c": "changed\n"}))
        self.assertEqual((rc, report["verdict"]), (0, "compatible"))
        self.assertNotIn("runtime/other.c", self.classes(report))
        self.assertEqual(set(self.classes(report).values()), {"unchanged", "created"})

    def test_dependent_patch_pair(self):
        # Upstream changed the line 0001 changes: 0001 fails, and 0002 (which needs 0001) and the rest are not run.
        rc, report, _ = self.run_check(self.fx.candidate({PPU: line(PPU, 3, "ppu 3 upstream")}))
        self.assertEqual((rc, report["verdict"]), (1, "incompatible"))
        self.assertEqual(self.statuses(report, "ppu"), [("0001-a.patch", "failed"), ("0002-b.patch", "not_run"),
                                                        ("0003-create.patch", "not_run"),
                                                        ("1166-same.patch", "not_run")])
        self.assertEqual(report["first_failure"], {"cpu": "ppu", "patch": "0001-a.patch", "path": None,
                                                    "reason": "patch_failed"})
        self.assertEqual(report["cpus"]["spu"]["applied"], 2)
        self.assertEqual(self.classes(report)[PPU], "changed")

    def test_reverse_applicable_patch_is_a_hint(self):
        # Upstream took 0001's change: 0001 fails with the hint, and 0002 is still not run, though it would apply.
        rc, report, _ = self.run_check(self.fx.candidate({PPU: line(PPU, 3, "ppu 3 A")}))
        self.assertEqual((rc, report["verdict"]), (1, "incompatible"))
        self.assertEqual(self.statuses(report, "ppu"), [("0001-a.patch", "failed", "reverse_applies"),
                                                        ("0002-b.patch", "not_run"), ("0003-create.patch", "not_run"),
                                                        ("1166-same.patch", "not_run")])
        self.assertEqual(report["cpus"]["ppu"]["not_run"], 3)

    def test_absent_object(self):
        rc, report, out = self.run_check("1" * 40)
        self.assertEqual((rc, report["verdict"]), (2, "invalid"))
        self.assertIn("not in the toolkit checkout", report["errors"][0])
        self.assertTrue(out.startswith("UPSTREAM INVALID"), out)
        for name in ("main", "HEAD", self.fx.base[:12]):
            rc, report, _ = self.run_check(name)
            self.assertEqual(rc, 2, name)
            self.assertIn("full commit id", report["errors"][0])

    def test_patch_created_file(self):
        rc, report, _ = self.run_check(self.fx.base)
        self.assertEqual(self.classes(report)[CREATED], "created")
        # Upstream now has the file the series creates: the creating patch fails.
        rc, report, _ = self.run_check(self.fx.candidate({CREATED: "upstream\n"}))
        self.assertEqual(rc, 1)
        self.assertEqual(self.classes(report)[CREATED], "added")
        self.assertEqual(self.statuses(report, "ppu")[2:], [("0003-create.patch", "failed"),
                                                            ("1166-same.patch", "not_run")])

    def test_missing_input(self):
        rc, report, _ = self.run_check(self.fx.candidate({SPU: None}))
        self.assertEqual((rc, report["verdict"]), (1, "incompatible"))
        self.assertEqual(self.classes(report)[SPU], "missing")
        self.assertEqual(report["cpus"]["spu"]["reason"], "missing_input")
        self.assertEqual(report["cpus"]["spu"]["missing"], [SPU])
        self.assertEqual(report["cpus"]["spu"]["not_run"], 2)
        self.assertIsNone(report["cpus"]["ppu"]["reason"])

    def test_corrupted_pin(self):
        pinned = self.fx.root / "lift" / "ppu" / "PINNED.txt"
        text = pinned.read_text(encoding="utf-8")
        m = re.search(r"sha256=([0-9a-f])", text)
        write(pinned, text[:m.start(1)] + ("0" if m.group(1) != "0" else "1") + text[m.end(1):])
        rc, report, _ = self.run_check(self.fx.base)
        self.assertEqual((rc, report["verdict"]), (2, "invalid"))
        self.assertFalse(report["base_verified"])
        self.assertFalse(report["base_checks"]["ppu"]["pinned"]["ok"])
        self.assertTrue(report["base_checks"]["spu"]["pinned"]["ok"])
        self.assertEqual(report["cpus"]["ppu"]["applied"], 4)  # per-lifter results are kept

    def test_mismatched_compare(self):
        carried = self.fx.root / "lift" / "ppu" / "ps3recomp" / PPU
        write(carried, carried.read_text(encoding="utf-8") + "drift\n")
        self.fx.tool(self.fx.root / "lift" / "ppu" / "pinned.py", "--write")  # the pin agrees; the rebuild does not
        rc, report, _ = self.run_check(self.fx.base)
        self.assertEqual(rc, 2)
        c = report["base_checks"]["ppu"]
        self.assertTrue(c["pinned"]["ok"])
        self.assertFalse(c["compare"]["ok"])
        self.assertEqual(c["compare"]["differs"], [PPU])

    def test_inconsistent_base_pins(self):
        pinned = self.fx.root / "lift" / "spu" / "PINNED.txt"
        write(pinned, re.sub(r"(?m)^toolkit [0-9a-f]+$", "toolkit " + "0" * 40, pinned.read_text(encoding="utf-8")))
        rc, report, _ = self.run_check(self.fx.base)
        self.assertEqual(rc, 2)
        self.assertIn("different toolkit commits", report["errors"][0])

    def test_identical_basenames_in_different_series(self):
        rc, report, _ = self.run_check(self.fx.base)
        self.assertEqual(self.statuses(report, "ppu")[3], ("1166-same.patch", "applied"))
        self.assertEqual(self.statuses(report, "spu")[1], ("1166-same.patch", "applied"))
        rc, report, _ = self.run_check(self.fx.candidate({SPU: line(SPU, 15, "spu 15 upstream")}))
        self.assertEqual(rc, 1)
        self.assertEqual(self.statuses(report, "ppu")[3], ("1166-same.patch", "applied"))
        self.assertEqual(self.statuses(report, "spu")[1], ("1166-same.patch", "failed"))
        self.assertEqual(report["first_failure"], {"cpu": "spu", "patch": "1166-same.patch", "path": None,
                                                    "reason": "patch_failed"})

    def test_one_cpu_failure(self):
        rc, report, out = self.run_check(self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")}))
        self.assertEqual((rc, report["verdict"]), (1, "incompatible"))
        self.assertEqual(self.statuses(report, "spu"), [("0001-s.patch", "failed"), ("1166-same.patch", "not_run")])
        self.assertEqual(report["cpus"]["ppu"]["applied"], 4)
        self.assertIsNone(report["cpus"]["ppu"]["reason"])
        self.assertIn("first=0001-s.patch", out)

    def test_two_roots_give_identical_bytes(self):
        other = Fixture(Path(self.tmp) / "elsewhere" / "b")
        change = {SPU: line(SPU, 5, "spu 5 upstream")}
        cand_a, cand_b = self.fx.candidate(change), other.candidate(change)
        self.assertEqual(cand_a, cand_b)
        self.run_check(cand_a)
        self.run_check(cand_b, fx=other)
        a = (self.fx.out / "report.json").read_bytes()
        self.assertEqual(a, (other.out / "report.json").read_bytes())
        text = a.decode("utf-8")
        self.assertNotIn(self.tmp, text)
        self.assertNotIn("error", text.replace('"errors"', ""))  # no git message text
        self.assertEqual(text, json.dumps(json.loads(text), sort_keys=True, indent=1) + "\n")

    def test_output_inside_a_source_tree_is_refused(self):
        for where in (self.fx.root / "report.json", self.fx.toolkit / "report.json", self.fx.toolkit / ".git" / "r.json"):
            rc, report, out = self.run_check(self.fx.base, json_path=where)
            self.assertEqual(rc, 2, where)
            self.assertIsNone(report)
            self.assertIn("outside", out)
        rc, _, _ = self.run_check(self.fx.base, extra=["--log", str(self.fx.root / "x.log")])
        self.assertEqual(rc, 2)

    # --- licence and missing paths ---
    def test_missing_license_is_incompatible(self):
        rc, report, out = self.run_check(self.fx.candidate({"LICENSE": None}))
        self.assertEqual((rc, report["verdict"]), (1, "incompatible"), out)
        self.assertEqual(self.classes(report)["LICENSE"], "missing")
        self.assertEqual(report["path_problems"], [{"path": "LICENSE", "class": "missing", "reason": "missing_input"}])
        self.assertEqual(report["first_failure"], {"cpu": None, "patch": None, "path": "LICENSE",
                                                   "reason": "missing_input"})

    def test_changed_license_is_incompatible(self):
        rc, report, _ = self.run_check(self.fx.candidate({"LICENSE": "Another licence.\n"}))
        self.assertEqual((rc, report["verdict"]), (1, "incompatible"))
        self.assertEqual(report["path_problems"], [{"path": "LICENSE", "class": "changed", "reason": "license_changed"}])
        self.assertEqual(report["cpus"]["ppu"]["applied"], 4)  # the series itself still applies

    # --- the caller's git environment is not passed through ---
    def baseline(self, cand):
        self.run_check(cand)
        return (self.fx.out / "report.json").read_bytes()

    def test_exported_git_dir_and_work_tree_are_ignored(self):
        cand = self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")})
        want = self.baseline(cand)
        rc, _, _ = self.run_check(cand, env={"GIT_DIR": str(self.fx.toolkit / ".git"),
                                             "GIT_WORK_TREE": str(self.fx.toolkit)})
        self.assertEqual(rc, 1)
        self.assertEqual((self.fx.out / "report.json").read_bytes(), want)

    def test_caller_protocol_allow_list_is_ignored(self):
        cand = self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")})
        want = self.baseline(cand)
        rc, _, _ = self.run_check(cand, env={"GIT_ALLOW_PROTOCOL": "file"})
        self.assertEqual(rc, 1)
        self.assertEqual((self.fx.out / "report.json").read_bytes(), want)

    def test_caller_global_config_is_ignored(self):
        cand = self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")})
        want = self.baseline(cand)
        cfg = self.fx.out / "global.gitconfig"
        write(cfg, "[protocol \"file\"]\n\tallow = always\n[apply]\n\twhitespace = error-all\n")
        rc, _, _ = self.run_check(cand, env={"GIT_CONFIG_GLOBAL": str(cfg)})
        self.assertEqual(rc, 1)
        self.assertEqual((self.fx.out / "report.json").read_bytes(), want)

    def test_every_child_gets_a_clean_git_environment(self):
        seen, configs, real = [], [], subprocess.Popen

        def spy(*args, **kw):
            env = kw.get("env")
            seen.append(env)
            configs.append(env and Path(env["GIT_CONFIG_GLOBAL"]).read_bytes())
            return real(*args, **kw)
        # The values written out, not taken from check.py: a value changed there must fail here.
        fixed = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "loom-no-protocol", "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
                 "GIT_CONFIG_KEY_0": "protocol.allow", "GIT_CONFIG_VALUE_0": "never"}
        caller = {"GIT_DIR": str(self.fx.toolkit / ".git"), "GIT_ALLOW_PROTOCOL": "https:ssh", "GIT_CONFIG_COUNT": "3",
                  "GIT_CONFIG_GLOBAL": str(self.fx.out / "x"), "GIT_EXEC_PATH_EXTRA": "y", "GIT_TRACE": "1"}
        before = self.fx.snapshot()
        with mock.patch.dict(os.environ, caller), mock.patch.object(check.subprocess, "Popen", spy), \
                redirect_stdout(io.StringIO()):
            rc = check.main(["--toolkit", str(self.fx.toolkit), "--candidate", self.fx.base, "--json",
                             str(self.fx.out / "report.json"), "--root", str(self.fx.root)])
        self.assertEqual(self.fx.snapshot(), before)
        self.assertEqual(rc, 0)
        self.assertTrue(seen)
        self.assertEqual(set(configs), {b""}, "the global config is not an empty file")
        for env in seen:
            self.assertIsNotNone(env, "a child inherited the caller's environment")
            git_env = {k: v for k, v in env.items() if k.startswith("GIT_")}
            self.assertLessEqual(set(git_env), check.GIT_ALLOWED)
            count = int(git_env.pop("GIT_CONFIG_COUNT"))
            self.assertNotEqual(git_env.pop("GIT_CONFIG_GLOBAL"), caller["GIT_CONFIG_GLOBAL"])
            self.assertEqual([git_env.pop(f"GIT_CONFIG_KEY_{i}") for i in range(1, count)],
                             ["safe.directory"] * (count - 1))
            safe = [git_env.pop(f"GIT_CONFIG_VALUE_{i}") for i in range(1, count)]
            self.assertEqual(git_env, fixed)
            self.assertIn(str(self.fx.toolkit.resolve()), safe)
            self.assertIn(str(self.fx.root.resolve()), safe)
            self.assertNotIn("*", safe)

    def test_trees_owned_by_another_user_are_read_and_no_others(self):
        # A toolkit or Loom tree owned by another uid (a NAS mapping, a shared clone, a root-owned CI tree): git refuses
        # it as dubious unless safe.directory names it. The empty global config holds no safe.directory, so the tool
        # names the exact trees it reads. GIT_TEST_ASSUME_DIFFERENT_OWNER makes git treat every tree as another
        # user's; the tool drops the caller's GIT_* variables, so the test passes it to the children through GIT_ENV.
        cand = self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")})
        want = self.baseline(cand)
        other = Path(self.tmp) / "unlisted"
        write(other / "f.txt", "x\n")
        git(other, "-c", "init.defaultBranch=main", "init", "-q")
        probe, real_classify = [], check.classify

        def classify(*args):  # mid-run: a tree the tool does not read must still be refused
            probe.append(check.git(other, "rev-parse", "--git-dir"))
            return real_classify(*args)
        owner = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}
        with mock.patch.dict(check.GIT_ENV, owner), mock.patch.object(check, "classify", classify):
            rc, report, out = self.run_check(cand, env=owner)
        self.assertEqual(rc, 1, out)
        self.assertEqual((self.fx.out / "report.json").read_bytes(), want)
        self.assertEqual(len(probe), 1)
        self.assertNotEqual(probe[0].returncode, 0)
        self.assertIn(b"dubious ownership", probe[0].stderr)

    # --- errors ---
    def test_an_unexpected_exception_exits_2_without_a_report(self):
        with mock.patch.object(check, "classify", side_effect=RuntimeError("boom")):
            rc, report, out = self.run_check(self.fx.base)
        self.assertEqual(rc, 2)
        self.assertIsNone(report)
        self.assertEqual(out.strip(), "UPSTREAM ERROR RuntimeError: boom")

    def test_an_invalid_guard_prints_invalid(self):
        with mock.patch.object(check, "guarded_trees", side_effect=check.Invalid("no guard")):
            rc, report, out = self.run_check(self.fx.base)
        self.assertEqual(rc, 2)
        self.assertIsNone(report)
        self.assertEqual(out.strip(), "UPSTREAM INVALID no guard")

    def test_a_checkout_whose_git_fails_is_invalid_not_unguarded(self):
        # The script's own folder holds .git, but git cannot read it: its checkout cannot be guarded, so nothing runs.
        own = Path(self.tmp) / "own-broken"
        write(own / ".git", "gitdir: a-folder-that-does-not-exist\n")
        where = own / "out.json"
        with mock.patch.object(check, "LOOM", own):
            rc, report, out = self.run_check(self.fx.base, json_path=where)
        self.assertEqual(rc, 2, out)
        self.assertIsNone(report)
        self.assertFalse(where.exists())
        self.assertTrue(out.startswith("UPSTREAM INVALID"), out)

    def test_a_broken_pin_series_is_invalid_input(self):
        for body in ("def broken(:\n", "import loom_module_that_does_not_exist\n"):
            write(self.fx.root / "lift" / "ppu" / "pin_series.py", body)
            rc, report, _ = self.run_check(self.fx.base)
            self.assertEqual((rc, report["verdict"]), (2, "invalid"), body)
            self.assertIn("pin_series.py", report["errors"][0])

    def test_tool_output_that_is_not_utf8_is_read(self):
        script = self.fx.out / "bytes.py"
        write(script, "import sys\nsys.stdout.buffer.write(b'PINNED OK \\xff\\n')\n")
        rc, lines = check.run_tool([script], [])
        self.assertEqual(rc, 0)
        self.assertTrue(lines[0].startswith("PINNED OK"))

    def test_an_unreadable_object_is_invalid_not_incompatible(self):
        cand = self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")})
        blob = git(self.fx.toolkit, "rev-parse", f"{cand}:{SPU}")
        (self.fx.toolkit / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
        rc, report, _ = self.run_check(cand)
        self.assertEqual((rc, report["verdict"]), (2, "invalid"))
        self.assertTrue(any("unreadable" in e for e in report["errors"]), report["errors"])

    # --- where outputs and temporary files may go ---
    def test_outputs_inside_an_enclosing_checkout_are_refused(self):
        wt = Path(self.tmp) / "toolkit-worktree"
        git(self.fx.toolkit, "worktree", "add", "-q", "--detach", str(wt), self.fx.base)
        # The script's own checkout: a stand-in git checkout holding a subfolder as the script's folder.
        own = Path(self.tmp) / "own-checkout"
        write(own / "lift" / "README.md", "stand-in\n")
        git(own, "-c", "init.defaultBranch=main", "init", "-q")
        for where in (self.fx.toolkit / "elsewhere.json", own / "out.json"):
            with mock.patch.object(check, "LOOM", own / "lift"):
                rc, report, out = self.run_check(self.fx.base, json_path=where, toolkit=wt)
            self.assertEqual(rc, 2, where)
            self.assertIsNone(report)
            self.assertFalse(where.exists())
            self.assertIn("outside", out)

    def test_a_temporary_folder_inside_a_tree_is_refused(self):
        with mock.patch.object(tempfile, "tempdir", str(self.fx.root / "tmp")):
            rc, report, out = self.run_check(self.fx.base)
        self.assertEqual(rc, 2)
        self.assertIn("temporary", out)

    @unittest.skipIf(os.name == "nt", "process groups: POSIX only (Windows kills the tool alone)")
    def test_a_tool_that_hangs_is_stopped_with_its_children(self):
        pids = self.fx.out / "pids"
        write(self.fx.root / "lift" / "ppu" / "pinned.py", HANG.replace("@PIDS@", repr(str(pids))))
        started = time.monotonic()
        try:
            with mock.patch.object(check, "TOOL_TIMEOUT", 2):
                rc, report, out = self.run_check(self.fx.base)
            self.assertEqual(rc, 2, out)
            self.assertLess(time.monotonic() - started, 30)
            self.assertTrue(any("time limit" in e for e in report["errors"]), report["errors"])
            recorded = [int(x) for x in pids.read_text(encoding="utf-8").split()]
            self.assertEqual(len(recorded), 2)
            for pid in recorded:
                self.assertTrue(gone(pid), f"process {pid} still runs")
        finally:
            if pids.exists():  # stop by its own PID whatever the test left (the two processes this test started)
                for pid in [int(x) for x in pids.read_text(encoding="utf-8").split()]:
                    if not gone(pid, wait=0):
                        os.kill(pid, signal.SIGKILL)

    @unittest.skipIf(os.name == "nt", "process groups: POSIX only (Windows kills the tool alone)")
    def test_a_stopped_tool_leaves_nothing_in_the_callers_tmpdir(self):
        # A tool stopped on its time limit gets no chance to remove its own temporary folder (pin_series.py's
        # finally does not run on SIGTERM): children get a TMPDIR inside the run's own folder, which the run removes.
        pids, caller_tmp = self.fx.out / "pids", Path(self.tmp) / "caller-tmp"
        caller_tmp.mkdir()
        write(self.fx.root / "lift" / "ppu" / "pinned.py",
              "import tempfile\ntempfile.mkdtemp(prefix='pin-series-')\n" + HANG.replace("@PIDS@", repr(str(pids))))
        try:
            with mock.patch.object(check, "TOOL_TIMEOUT", 5), mock.patch.object(tempfile, "tempdir", str(caller_tmp)):
                rc, report, out = self.run_check(self.fx.base, env={"TMPDIR": str(caller_tmp)})
            self.assertEqual(rc, 2, out)
            self.assertTrue(any("time limit" in e for e in report["errors"]), report["errors"])
            self.assertEqual(sorted(os.listdir(caller_tmp)), [])
        finally:
            if pids.exists():  # stop by its own PID whatever the test left (the two processes this test started)
                for pid in [int(x) for x in pids.read_text(encoding="utf-8").split()]:
                    if not gone(pid, wait=0):
                        os.kill(pid, signal.SIGKILL)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_an_interrupt_stops_the_running_group(self):
        # A KeyboardInterrupt while run_bounded waits: the tool and its child are stopped, not left running in their
        # own session (where the terminal's SIGINT and SIGHUP no longer reach them).
        pids, script = self.fx.out / "pids", self.fx.out / "hang.py"
        write(script, HANG.replace("@PIDS@", repr(str(pids))))

        def interrupt(signum, frame):
            if len(read_pids(pids)) == 2:
                raise KeyboardInterrupt
            signal.setitimer(signal.ITIMER_REAL, 0.2)  # not started yet: look again shortly

        old = signal.signal(signal.SIGALRM, interrupt)
        try:
            signal.setitimer(signal.ITIMER_REAL, 0.5)
            with self.assertRaises(KeyboardInterrupt):
                check.run_bounded([sys.executable, "-I", "-B", script], 120, "test")
            signal.setitimer(signal.ITIMER_REAL, 0)
            self.assertEqual(len(read_pids(pids)), 2)
            for pid in read_pids(pids):
                self.assertTrue(gone(pid), f"process {pid} still runs")
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
            kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_sigterm_or_sighup_to_the_check_stops_its_tool(self):
        # check.py as its own process, a pin tool hanging: SIGTERM or SIGHUP stops the tool's group, prints
        # UPSTREAM ERROR stopped by SIG..., exits 2 and writes no report.
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name):
                pids, out = self.fx.out / f"pids-{sig.name}", self.fx.out / f"{sig.name}.json"
                write(self.fx.root / "lift" / "ppu" / "pinned.py", HANG.replace("@PIDS@", repr(str(pids))))
                before = self.fx.snapshot()
                proc = subprocess.Popen([sys.executable, "-I", "-B", str(HERE / "check.py"), "--toolkit",
                                         str(self.fx.toolkit), "--candidate", self.fx.base, "--json", str(out),
                                         "--root", str(self.fx.root)],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                try:
                    end = time.monotonic() + 60
                    while len(read_pids(pids)) != 2 and time.monotonic() < end and proc.poll() is None:
                        time.sleep(0.1)
                    self.assertEqual(len(read_pids(pids)), 2, "the hanging tool did not start")
                    proc.send_signal(sig)
                    text, _ = proc.communicate(timeout=30)
                    self.assertEqual(proc.returncode, 2, text)
                    self.assertEqual(text.strip(), f"UPSTREAM ERROR stopped by {sig.name}")
                    self.assertFalse(out.exists())
                    for pid in read_pids(pids):
                        self.assertTrue(gone(pid), f"process {pid} still runs after {sig.name}")
                    self.assertEqual(self.fx.snapshot(), before)
                finally:
                    if proc.poll() is None:
                        proc.kill()  # by its own PID
                        proc.wait(timeout=10)
                    if proc.stdout:
                        proc.stdout.close()
                    kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_second_sigterm_during_the_stop_still_ends_a_stubborn_tool(self):
        # The tool ignores SIGTERM (it only notes it), so the check is waiting to send KILL when the second comes.
        pids, out = self.fx.out / "pids", self.fx.out / "report.json"
        term = Path(str(pids) + ".term")
        write(self.fx.root / "lift" / "ppu" / "pinned.py",
              f"import signal\nsignal.signal(signal.SIGTERM, lambda *a: open({str(term)!r}, 'w').close())\n"
              + HANG.replace("@PIDS@", repr(str(pids))))
        proc = subprocess.Popen([sys.executable, "-I", "-B", str(HERE / "check.py"), "--toolkit", str(self.fx.toolkit),
                                 "--candidate", self.fx.base, "--json", str(out), "--root", str(self.fx.root)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for path in (pids, term):
                end = time.monotonic() + 60
                while not path.exists() and time.monotonic() < end and proc.poll() is None:
                    time.sleep(0.02)
                self.assertTrue(path.exists(), path)
                proc.send_signal(signal.SIGTERM)
            text, _ = proc.communicate(timeout=30)
            self.assertEqual((proc.returncode, text.strip()), (2, "UPSTREAM ERROR stopped by SIGTERM"))
            self.assertFalse(out.exists())
            self.assertEqual(len(read_pids(pids)), 2)
            for pid in read_pids(pids):
                self.assertTrue(gone(pid), f"process {pid} still runs after the second SIGTERM")
        finally:
            if proc.poll() is None:
                proc.kill()  # by its own PID
                proc.wait(timeout=10)
            if proc.stdout:
                proc.stdout.close()
            kill_left(pids)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_signal_right_after_the_start_stops_the_child(self):
        # The signal comes the moment the child exists, before anything has been waited for.
        real = subprocess.Popen
        for sig, handler, raised in ((signal.SIGINT, signal.default_int_handler, KeyboardInterrupt),
                                     (signal.SIGTERM, check.on_signal, check.Stopped),
                                     (signal.SIGHUP, check.on_signal, check.Stopped)):
            started = []

            def start(*args, **kw):
                started.append(real(*args, **kw))
                os.kill(os.getpid(), sig)
                return started[-1]

            old = signal.signal(sig, handler)
            try:
                with self.subTest(sig=sig.name):
                    with mock.patch.object(subprocess, "Popen", start), self.assertRaises(raised):
                        check.run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(300)"], 120, "test")
                    self.assertTrue(gone(started[0].pid), "the child still runs")
                    self.assertIs(signal.getsignal(sig), handler)
            finally:
                signal.signal(sig, old)
                for p in started:
                    if p.poll() is None:
                        p.kill()  # by its own PID
                        p.wait(timeout=10)
                    check.close_pipes(p)

    @unittest.skipIf(os.name == "nt", "process groups and signals: POSIX only")
    def test_a_child_that_survives_sigkill_is_named_also_after_a_second_signal(self):
        # As the next test, with a SIGTERM during each of the two waits of the stop: the error still names the child.
        procs, real_wait = [], subprocess.Popen.wait

        def never_exits(self, timeout=None):
            procs.append(self)
            os.kill(os.getpid(), signal.SIGTERM)
            raise subprocess.TimeoutExpired(self.args, timeout)

        old = signal.signal(signal.SIGTERM, check.on_signal)
        try:
            with mock.patch.object(subprocess.Popen, "wait", never_exits):
                with self.assertRaises(check.Stuck) as cm:
                    check.run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(300)"], 1, "test")
            self.assertEqual(str(cm.exception), f"child {procs[0].pid} did not exit after SIGKILL")
            self.assertEqual(len(procs), 2)
        finally:
            signal.signal(signal.SIGTERM, old)
            for p in {id(p): p for p in procs}.values():
                if p.returncode is None:
                    p.kill()  # by its own PID; already dead after the group's SIGKILL
                    real_wait(p, timeout=10)

    @unittest.skipIf(os.name == "nt", "process groups: POSIX only")
    def test_a_leader_that_survives_sigkill_is_an_error_without_an_unbounded_wait(self):
        # Stands in for a process stuck in uninterruptible sleep: every bounded wait times out. run_bounded must
        # report it and return, never wait without a limit. The real process does die; the test reaps it after.
        procs, real_wait = [], subprocess.Popen.wait

        def never_exits(self, timeout=None):
            procs.append(self)
            if timeout is None:
                raise AssertionError("an unbounded wait")
            raise subprocess.TimeoutExpired(self.args, timeout)

        started = time.monotonic()
        try:
            with mock.patch.object(subprocess.Popen, "wait", never_exits):
                with self.assertRaises(getattr(check, "Stuck", check.Invalid)) as cm:
                    check.run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(300)"], 1, "test")
            self.assertLess(time.monotonic() - started, 30)
            pid = procs[0].pid
            self.assertEqual(str(cm.exception), f"child {pid} did not exit after SIGKILL")
        finally:
            for p in {id(p): p for p in procs}.values():
                if p.returncode is None:
                    p.kill()  # by its own PID; already dead after the group's SIGKILL
                    real_wait(p, timeout=10)
        # Through main: one UPSTREAM ERROR line, exit 2, no report.
        with mock.patch.object(check, "classify", side_effect=check.Stuck("child 1 did not exit after SIGKILL")):
            rc, report, out = self.run_check(self.fx.base)
        self.assertEqual((rc, report, out.strip()), (2, None, "UPSTREAM ERROR child 1 did not exit after SIGKILL"))

    def test_apply_matches_pin_series(self):
        ps = check.load_pin_series(LOOM)
        seen = []
        with mock.patch.object(ps.subprocess, "run",
                               lambda cmd, **kw: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")):
            ps.git_apply("T", "P.patch", ["a", "b"], ["--check", "-R"])
        self.assertEqual(seen, [check.apply_argv("P.patch", ["a", "b"], ["--check", "-R"])])

    def test_cli_and_log(self):
        cand = self.fx.candidate({SPU: line(SPU, 5, "spu 5 upstream")})
        out, log = self.fx.out / "cli.json", self.fx.out / "cli.log"
        before = self.fx.snapshot()
        r = subprocess.run([sys.executable, "-I", "-B", str(HERE / "check.py"), "--toolkit", str(self.fx.toolkit),
                            "--candidate", cand, "--json", str(out), "--log", str(log), "--root", str(self.fx.root)],
                           capture_output=True, text=True)
        self.assertEqual(self.fx.snapshot(), before)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("UPSTREAM INCOMPATIBLE"), r.stdout)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["verdict"], "incompatible")
        text = log.read_text(encoding="utf-8")
        self.assertIn("0001-s.patch", text)
        self.assertIn("PIN-SERIES OK", text)


class Paths(unittest.TestCase):
    def test_case_is_folded_on_darwin_and_windows_only(self):
        a, b = "/loom-upstream-no-such-folder/Tree/X.json", "/loom-upstream-no-such-folder/tree/x.JSON"
        for platform, same in (("darwin", True), ("win32", True), ("linux", False)):
            with mock.patch.object(check.sys, "platform", platform):
                self.assertEqual(check.norm(a) == check.norm(b), same, platform)


class Adapters(unittest.TestCase):
    """The thin adapters read the pin tools' exit code and output together."""
    SHA = "a" * 64

    def test_pin_series(self):
        ok = ["loom:0001-a.patch\tapplied", f"{self.SHA}  tools/x.py\tsame", "PIN-SERIES OK 1 patches"]
        self.assertTrue(check.parse_pin_series(0, ok)["ok"])
        self.assertFalse(check.parse_pin_series(1, ok)["ok"])  # an OK line with a failing exit is a failure
        fail = ["loom:0001-a.patch\tFAILED error: patch failed", "PIN-SERIES FAIL loom:0001-a.patch: does not apply"]
        self.assertFalse(check.parse_pin_series(1, fail)["ok"])
        self.assertEqual(check.parse_pin_series(1, fail)["applied"], 0)
        differs = [f"{self.SHA}  tools/x.py\tDIFFERS", "PIN-SERIES OK 0 patches (a --compare file DIFFERS)"]
        r = check.parse_pin_series(1, differs)
        self.assertEqual((r["ok"], r["differs"]), (False, ["tools/x.py"]))
        self.assertFalse(check.parse_pin_series(0, differs)["ok"])
        self.assertFalse(check.parse_pin_series(0, [])["ok"])

    def test_pinned(self):
        self.assertEqual(check.parse_pinned(0, ["PINNED OK (3 entries)"]), {"ok": True, "exit": 0, "differs": 0})
        self.assertFalse(check.parse_pinned(1, ["PINNED OK (3 entries)"])["ok"])
        r = check.parse_pinned(1, ["PINNED differs: now patch a", "PINNED differs: recorded patch a", "PINNED FAIL (3 entries)"])
        self.assertEqual(r, {"ok": False, "exit": 1, "differs": 2})


if __name__ == "__main__":
    unittest.main()
