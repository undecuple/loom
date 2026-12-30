"""Tests for result.py on synthetic logs."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import result  # noqa: E402

H = "0123456789abcdfghijklmnpqrsvwxyz"     # a store hash: 32 characters


def ran(count, **not_run):
    return count, not_run, []


class Result(unittest.TestCase):
    def test_pass(self):
        line, passed = result.render(0, "", "abc123", 1500, ran(31), 4)
        self.assertTrue(passed)
        self.assertEqual(line, "CHECK PASS nix flake check at abc123: 31 checks built (build server, 4 cores, 25 min)\n")

    def test_fail_names_the_checks(self):
        log = (f"loom-repro> REPRO DIFFERS 1 of 14\nerror: builder for '/nix/store/{H}-loom-repro.drv' failed\n"
               f"error: Cannot build '/nix/store/{H}-loom-port_kit.drv'.\n"
               f"error: builder for '/nix/store/{H}-loom-repro.drv' failed with exit code 1\n")
        text, passed = result.render(1, log, "abc123", 30, ran(31), 4)
        self.assertFalse(passed)
        first = text.splitlines()[0]
        self.assertEqual(first, "CHECK FAIL nix flake check at abc123: port_kit, repro failed (build server, 4 cores, "
                                "1 min)")
        self.assertIn("REPRO DIFFERS 1 of 14", text)
        self.assertIn("<details>", text)

    def test_evaluation_failure_and_long_log(self):
        log = "\n".join(f"line {i}" for i in range(200)) + "\nerror: attribute 'x' missing\n"
        text, _ = result.render(1, log, "abc123", 10, None, 4)
        self.assertIn("evaluation failed", text.splitlines()[0])
        self.assertIn("error: attribute 'x' missing", text)
        self.assertNotIn("line 100\n", text)                       # only the tail

    def test_fences_in_the_log_cannot_break_the_block(self):
        text, _ = result.render(1, "```\nerror\n", "abc", 10, None, 4)
        self.assertEqual(text.count("```"), 2)

    def test_a_check_that_did_not_run_is_named(self):
        line, passed = result.render(0, "", "abc", 60, ran(23, sandbox="user namespaces unavailable here"), 8)
        self.assertTrue(passed)
        self.assertEqual(line, "CHECK PASS nix flake check at abc: 22 of 23 checks built, NOT RUN: sandbox (user "
                               "namespaces unavailable here) (build server, 8 cores, 1 min)\n")
        # Planted: a second check that did not run, alone or beside sandbox, is a failure although Nix succeeded.
        for not_run in ({"repro": "no time"}, {"repro": "no time", "sandbox": "no namespaces"}):
            text, passed = result.render(0, "", "abc", 60, ran(23, **not_run), 8)
            self.assertFalse(passed)
            self.assertTrue(text.startswith("CHECK FAIL nix flake check at abc: repro did not run; NOT RUN: repro (no time)"),
                            text)
        # A real failure keeps its place, and the check that did not run is still named.
        log = f"error: Cannot build '/nix/store/{H}-loom-pad.drv'.\n"
        text, passed = result.render(1, log, "abc", 60, ran(23, sandbox="no namespaces"), 8)
        self.assertFalse(passed)
        self.assertIn(": pad failed; NOT RUN: sandbox (no namespaces) (build", text)

    def test_outputs_that_cannot_be_read_are_no_pass(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "outputs.json")
            for text, why in ((None, "list of checks"), ("", "list of checks"), ("[]", "list of checks"),
                              ("{}", "list of checks"), (json.dumps({"pad": os.path.join(d, "gone")}), "no output of pad")):
                if text is not None:
                    with open(path, "w") as f:
                        f.write(text)
                line, passed = result.render(0, "", "abc", 60, result.read_outputs(path), 8)
                self.assertFalse(passed, text)
                self.assertIn(why, line)

    def test_cli_writes_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            out, outputs = os.path.join(d, "result.md"), os.path.join(d, "outputs.json")
            stores = {n: os.path.join(d, n) for n in ("pad", "repro", "sandbox")}
            for path in stores.values():
                open(path, "w").close()
            with open(outputs, "w") as f:
                json.dump(stores, f)
            args = ["--rc", "0", "--log", os.path.join(d, "missing.log"), "--sha", "s", "--seconds", "61",
                    "--outputs", outputs, "--cores", "4", "--out", out]
            self.assertEqual(result.main(args), 0)
            with open(out) as f:
                self.assertTrue(f.read().startswith("CHECK PASS nix flake check at s: 3 checks built"))
            with open(stores["repro"], "w") as f:
                f.write("NOT RUN: planted\n")
            self.assertEqual(result.main(args), 1)

    def test_jobs_and_a_stopped_run(self):
        text, passed = result.render(0, "", "abc", 1500, ran(31), 8, jobs=3)
        self.assertTrue(passed)
        self.assertIn("(build server, 8 cores, 3 at once, 25 min)", text)
        log = f"error: builder for '/nix/store/{H}-loom-repro.drv' failed\n"
        text, passed = result.render(1, log, "abc", 60, None, 8, 3, "the build folder /build ran full")
        self.assertFalse(passed)
        self.assertTrue(text.startswith("CHECK FAIL nix flake check at abc: the build folder /build ran full; repro "
                                        "failed (build server"), text)
        text, passed = result.render(0, "", "abc", 60, ran(31), 8, 3, "stopped")   # planted: exit 0 is still no pass
        self.assertFalse(passed)
        self.assertTrue(text.startswith("CHECK FAIL nix flake check at abc: stopped ("), text)


# The stand-ins name bash by its path: Nix's build sandbox has no /usr/bin/env.
SHEBANG = f"#!{os.path.realpath(shutil.which('bash') or '/bin/sh')}\n"
FAKE_NIX = SHEBANG + """# A stand-in for nix: `flake check` writes a log and exits FAKE_RC; `eval` lists three checks and their outputs, of
# which the one named FAKE_NOT_RUN did not run. FAKE_FULL: `fast` logs a full disk;
# `slow` waits for the signal that a full build folder must bring, then exits 0.
if [ "$1" = flake ]; then echo "$*" > "$FAKE_DIR/args"; echo "loom-repro> REPRO DIFFERS 1 of 14"
  if [ "$FAKE_FULL" = fast ]; then echo "clang: error: No space left on device"; exit "$FAKE_RC"; fi
  if [ "$FAKE_FULL" = slow ]; then trap 'touch "$FAKE_DIR/stopped"; exit 0' TERM; echo 1 > "$FAKE_DIR/free"
    for _ in $(seq 100); do sleep .1; done; exit 0; fi
  [ "$FAKE_RC" = 0 ] || echo "error: builder for '/nix/store/0123456789abcdfghijklmnpqrsvwxyz-loom-repro.drv' failed"
  exit "$FAKE_RC"; fi
if [ "$1" = eval ]; then [ -z "$FAKE_EVAL_FAILS" ] || { echo '{"repro"'; exit 1; }
  for n in repro sample sandbox; do : > "$FAKE_DIR/$n"; done
  [ -z "$FAKE_NOT_RUN" ] || echo "NOT RUN: planted reason" > "$FAKE_DIR/$FAKE_NOT_RUN"
  printf '{"repro":"%s/repro","sample":"%s/sample","sandbox":"%s/sandbox"}\\n' "$FAKE_DIR" "$FAKE_DIR" "$FAKE_DIR"; fi
"""
# stat and df for a build folder that is a tmpfs with as much free space as the file `free` says, in MB.
FAKE_STAT = SHEBANG + """echo "${FAKE_FSTYPE:-tmpfs}"
"""
FAKE_DF = SHEBANG + """echo Filesystem blocks Used Available; echo "x 1 1 $(cat "$FAKE_DIR/free")"
"""
HERE = os.path.dirname(os.path.abspath(__file__))
AT = r"at [0-9a-f]{12} \(tree [0-9a-f]{12}\)"


def git(root, *args):
    return subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class CheckScript(unittest.TestCase):
    """check.sh from a synthetic repository that holds it and result.py, on a branch called main."""
    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base)
        self.root = os.path.join(self.base, "repo")
        os.makedirs(os.path.join(self.root, "ci", "runner"))
        for name in ("check.sh", "result.py"):
            shutil.copy(os.path.join(HERE, name), os.path.join(self.root, "ci", "runner"))
        git(self.root, "init", "-q", "-b", "main")
        self.commit("first")

    def commit(self, name):
        with open(os.path.join(self.root, name), "w") as f:
            f.write(name)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", name)

    def run_check(self, rc, min_free="0", tools=None, prepare=None, **more):
        with tempfile.TemporaryDirectory() as d:
            self.build = os.path.join(d, "build")
            for folder in ("bin", "build"):
                os.makedirs(os.path.join(d, folder))
            with open(os.path.join(d, "free"), "w") as f:
                f.write("9000")
            for name, text in dict({"nix": FAKE_NIX}, **(tools or {})).items():
                with open(os.path.join(d, "bin", name), "w") as f:
                    f.write(text)
                os.chmod(os.path.join(d, "bin", name), 0o755)
            env = dict(os.environ, PATH=os.path.join(d, "bin") + os.pathsep + os.environ["PATH"], FAKE_RC=str(rc),
                       FAKE_DIR=d, LOOM_CI_CORES="4", LOOM_CI_DISK=d, LOOM_CI_MIN_FREE_GB=min_free,
                       LOOM_CI_BUILD_DIR="", LOOM_CI_POLL_S=".1", FAKE_NOT_RUN="", FAKE_EVAL_FAILS="",
                       FAKE_FULL="", GITHUB_EVENT_PATH="")
            env.pop("LOOM_CI_JOBS", None)
            env.update({k: v.replace("@BUILD@", self.build) for k, v in more.items()})
            if prepare:
                prepare(self.build)
            p = subprocess.run(["bash", os.path.join(self.root, "ci", "runner", "check.sh")], cwd=d, env=env,
                               capture_output=True, text=True)
            self.args = ""
            if os.path.exists(os.path.join(d, "args")):
                with open(os.path.join(d, "args")) as f:
                    self.args = f.read()
            self.left = sorted(os.listdir(self.build))
            self.stopped = os.path.exists(os.path.join(d, "stopped"))
            with open(os.path.join(d, "result.md")) as f:
                return p.returncode, f.read()

    def in_memory(self, rc, **more):
        return self.run_check(rc, tools={"stat": FAKE_STAT, "df": FAKE_DF}, LOOM_CI_BUILD_DIR="@BUILD@", **more)

    def test_pass_and_fail(self):
        rc, text = self.run_check(0)
        self.assertEqual(rc, 0, text)
        self.assertRegex(text, rf"^CHECK PASS nix flake check {AT}: 3 checks built \(build server, 4 cores, 1 m")
        self.assertIn("--max-jobs 1 --cores 4", self.args)
        self.assertNotIn("build-dir", self.args)
        rc, text = self.run_check(1)                              # planted: a failing check
        self.assertEqual(rc, 1, text)
        self.assertIn(": repro failed (build server", text)

    def test_a_check_that_did_not_run(self):
        rc, text = self.run_check(0, FAKE_NOT_RUN="sandbox")
        self.assertEqual(rc, 0, text)
        self.assertIn(": 2 of 3 checks built, NOT RUN: sandbox (planted reason) (build server", text)
        rc, text = self.run_check(0, FAKE_NOT_RUN="repro")         # planted: only sandbox may say so
        self.assertEqual(rc, 1, text)
        self.assertIn("CHECK FAIL", text)
        self.assertIn(": repro did not run; ", text)
        rc, text = self.run_check(0, FAKE_EVAL_FAILS="1")          # planted: nothing to read the outputs from
        self.assertEqual(rc, 1, text)
        self.assertIn("the list of checks could not be read", text)

    def test_skips_when_the_disk_is_short(self):
        rc, text = self.run_check(0, min_free="999999")
        self.assertEqual(rc, 1)
        self.assertTrue(text.startswith("CHECK SKIPPED nix flake check at "), text)

    def test_a_build_folder_in_memory(self):
        rc, text = self.in_memory(0, LOOM_CI_CORES="8")
        self.assertEqual(rc, 0, text)
        self.assertIn("(build server, 8 cores, 3 at once, ", text)
        self.assertIn(f"--max-jobs 3 --cores 3 --option build-dir {self.build}", self.args)
        rc, text = self.in_memory(0, LOOM_CI_CORES="8", LOOM_CI_JOBS="2")
        self.assertIn("--max-jobs 2 --cores 4 ", self.args)
        rc, text = self.in_memory(1)                              # planted: a failing check
        self.assertEqual(rc, 1)
        self.assertIn(": repro failed (build server", text)

    def test_a_full_build_folder_is_a_failure_by_name(self):
        # Planted: the folder fills while nix runs, and nix would exit 0. It is stopped, and the run is no pass.
        rc, text = self.in_memory(0, FAKE_FULL="slow")
        self.assertEqual(rc, 1, text)
        self.assertTrue(self.stopped, "nix was not stopped")
        self.assertRegex(text, rf"^CHECK FAIL nix flake check {AT}: the build folder \S+ ran full \(1 MB free, ")
        self.assertNotIn("evaluation failed", text)
        # Planted: it filled and emptied between two looks; only the log knows.
        for nix_rc in (1, 0):
            rc, text = self.in_memory(nix_rc, FAKE_FULL="fast")
            self.assertEqual(rc, 1, text)
            self.assertIn(": a check ran out of space (build folder ", text)

    def test_leftovers_of_a_cancelled_run(self):
        def prepare(build):
            for name in ("nix-999999999-1", "nix-notes", "other"):
                os.makedirs(os.path.join(build, name, "src"))
            with open(os.path.join(build, "nix-999999999-1", "src", "file"), "w"):
                pass
            os.chmod(os.path.join(build, "nix-999999999-1", "src"), 0o500)      # as the copies of store files are
            os.symlink(build, os.path.join(build, "nix-999999998-2"))
            # A live process that is not nix has this PID: the folder is stale too.
            os.makedirs(os.path.join(build, f"nix-{os.getpid()}-3"))
        self.in_memory(0, prepare=prepare)
        self.assertEqual(self.left, ["nix-999999998-2", "nix-notes", "other"])

    @unittest.skipUnless(os.path.isdir("/proc/self"), "reads /proc")
    def test_a_running_nix_keeps_its_folder(self):
        for name in ("nix", "nix-build"):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                exe = os.path.join(d, name)
                with open(exe, "w") as f:                           # its process name is the script's
                    f.write(SHEBANG + "read -r line\n")
                os.chmod(exe, 0o755)
                live = subprocess.Popen([exe], stdin=subprocess.PIPE)
                try:
                    self.in_memory(0, prepare=lambda b: os.makedirs(os.path.join(b, f"nix-{live.pid}-4")))
                    self.assertEqual(self.left, [f"nix-{live.pid}-4"])
                finally:
                    self.assertIsNone(live.poll(), "the stand-in had already ended")
                    live.communicate()

    def event(self, data):
        path = os.path.join(self.base, "event.json")
        with open(path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def names(self, *commits):
        return [git(self.root, "rev-parse", "--short=12", c) for c in commits]

    def pull_request(self, main_moves):
        """main at GitHub's merge of the branch `work`; returns the event for it."""
        git(self.root, "checkout", "-q", "-b", "work")
        self.commit("change")
        git(self.root, "checkout", "-q", "main")
        if main_moves:
            self.commit("elsewhere")
        git(self.root, "merge", "-q", "--no-ff", "-m", "merge", "work")
        return self.event({"pull_request": {"head": {"sha": git(self.root, "rev-parse", "work")}}})

    def test_the_commit_and_tree_of_a_push(self):
        commit, tree = self.names("HEAD", "HEAD^{tree}")
        for path in ("", self.event({"after": "x"})):
            rc, text = self.run_check(0, GITHUB_EVENT_PATH=path)
            self.assertEqual(rc, 0, text)
            self.assertIn(f"check at {commit} (tree {tree}): 3 checks", text)

    def test_a_pull_request_with_the_tree_of_its_head(self):
        path = self.pull_request(main_moves=False)
        merge, tree, head = self.names("HEAD", "HEAD^{tree}", "work")
        self.assertNotEqual(merge, head)
        rc, text = self.run_check(0, GITHUB_EVENT_PATH=path)
        self.assertIn(f"check at {merge} (tree {tree}; pull request head {head}, equal to the tree of the head): 3 ", text)

    def test_a_pull_request_after_main_moved(self):
        path = self.pull_request(main_moves=True)
        merge, tree, head, head_tree = self.names("HEAD", "HEAD^{tree}", "work", "work^{tree}")
        rc, text = self.run_check(0, GITHUB_EVENT_PATH=path)
        self.assertIn(f"check at {merge} (tree {tree}; pull request head {head}, NOT the tree of the head ({head_tree})): "
                      "3 ", text)

    def test_a_head_that_the_checkout_does_not_hold(self):
        path = self.pull_request(main_moves=False)                 # equal in fact, but nothing here can tell
        merge, tree, head = self.names("HEAD", "HEAD^{tree}", "work")
        full = self.root
        self.root = os.path.join(self.base, "shallow")
        git(full, "-c", "protocol.file.allow=always", "clone", "-q", "--depth", "1", "--branch", "main", f"file://{full}",
            self.root)
        rc, text = self.run_check(0, GITHUB_EVENT_PATH=path)
        self.assertEqual(rc, 0, text)
        self.assertIn(f"check at {merge} (tree {tree}; pull request head {head}, tree of the head unknown): 3 ", text)
        for bad in ("", "{", {"pull_request": {}}, {"pull_request": {"head": {"sha": "HEAD"}}}):
            rc, text = self.run_check(0, GITHUB_EVENT_PATH=self.event(bad))
            self.assertIn("; pull request head unknown, tree of the head unknown): ", text)
        rc, text = self.run_check(0, GITHUB_EVENT_PATH=os.path.join(self.base, "gone"))
        self.assertIn("tree of the head unknown", text)

    def test_wrong_settings_fail_by_name(self):
        rc, text = self.run_check(0, tools={"stat": FAKE_STAT}, LOOM_CI_BUILD_DIR="@BUILD@", FAKE_FSTYPE="zfs")
        self.assertEqual(rc, 1)
        self.assertIn("is not a tmpfs", text)
        rc, text = self.run_check(0, LOOM_CI_JOBS="many")
        self.assertEqual(rc, 1)
        self.assertIn("'many' is not a count", text)


if __name__ == "__main__":
    unittest.main()
