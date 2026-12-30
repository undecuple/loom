"""Exit status guard on synthetic scripts. None of the scripts are run."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import endcodes


class Status(unittest.TestCase):
    def check(self, script, *expected):
        actual = list(endcodes.findings(script))
        self.assertEqual(len(actual), len(expected), (script, actual))
        for (line, message), (number, part) in zip(actual, expected):
            self.assertEqual(line, number, script)
            self.assertIn(part, message, script)

    def test_endings(self):
        for ending in ("echo done", "printf '%s' ok", "true", "exit 0"):
            with self.subTest(ending=ending):
                self.check("#!/bin/sh\n./suite\n" + ending + "  # trailing comment\n\n",
                           (3, "ends with " + ending.split()[0]))
        self.check("echo starting; ./suite; echo finished", (1, "ends with echo"))
        self.check("echo only a message")
        self.check("run_tests && echo done")
        self.check("run_tests; rc=$?; echo done; exit \"$rc\"")
        self.check("run_tests; exit 1")

    def test_swallowed(self):
        for fallback in ("true", ":"):
            self.check("run_tests||" + fallback, (1, "|| " + fallback))
            self.check("set -euo pipefail\nA=b python3 -m unittest 2>&1 \\\n"
                       "  | tee log | grep OK || " + fallback + "\ncheck_log", (3, "|| " + fallback))
        self.check("mkdir work || true\nrun_tests || exit $?")
        self.check('out="$(./suite)" || true', (1, "|| true"))
        self.check("run_tests || { echo failed; exit 1; }")

    def test_filters(self):
        for name in ("tail", "head", "tee", "grep"):
            with self.subTest(name=name):
                self.check("# setup\n./suite 2>&1|" + name + " log", (2, "into " + name))
        self.check("./suite | sed 's/x/y/' |\n tee log | head", (1, "into tee"))
        self.check("echo 'sample' | grep sample\n./suite")
        self.check("./suite | cat")

    def test_pipefail_scope(self):
        self.check("set -euo pipefail\nrun | tail\nset +o pipefail; run | head\n"
                   "set -o pipefail; run | grep ok", (3, "into head"))
        self.check("run | tee log\nset -o pipefail\nrun | tail", (1, "into tee"))
        self.check("(set -o pipefail; run | head)\nrun | tail", (2, "into tail"))
        self.check("set -o pipefail\n(set +o pipefail; run | tail)\nrun | head", (2, "into tail"))
        self.check("# set -o pipefail\necho 'set -o pipefail'\nrun |& tee log", (3, "into tee"))

    def test_conditional(self):
        self.check("set -e\nif ./suite; then echo passed; fi", (2, "in if"))
        self.check("set -o errexit\nif ready; then\n  ./suite\nfi", (3, "in if"))
        self.check("set -e\nif ./suite; then echo passed; else exit 1; fi")
        self.check("set -e\nif ! ./suite; then exit 1; fi")
        self.check("set -e\nif ready; then setup; fi\n./suite")
        self.check("set -e\nset +e\nif ./suite; then echo passed; fi")

    def test_exit_after_if(self):
        self.check('set -e\nif ./suite; then echo ok; fi\nexit "$?"', (2, "in if"))
        self.check('set -e\nif ./suite; then echo ok; else exit "$?"; fi')

    def test_subshell(self):
        self.check("set -eu\n( cd checks && ./suite )\ncleanup", (2, "subshell"))
        self.check("set -e\n(./suite) > log; cleanup", (2, "subshell"))
        self.check("set -e\n(./suite) | cat", (2, "subshell"))
        self.check("set -e\n(\n ./suite\n) &", (3, "subshell"))
        self.check("set -e\n(./suite) || :", (2, "|| :"))
        self.check("set -e\n(./suite)")
        self.check("set -e\n(./suite) || { echo failed; exit 1; }")
        self.check("set -e\n(./suite); rc=$?; cleanup; exit \"$rc\"")

    def test_background_wait(self):
        self.check("set -e\n(./suite) & wait", (2, "subshell"))
        self.check("set -e\n(./suite) &\nwait", (2, "subshell"))
        self.check('set -e\n(./suite) & wait "$!"')

    def test_grouped_fallback(self):
        for action in ("echo bad", ":", "true"):
            self.check("set -e\n(./suite) || { " + action + "; }", (2, "subshell"))
        self.check("set -e\n(./suite) || {\n echo bad\n exit 1\n}")
        self.check('set -e\n(./suite) || { exit "$?"; }')

    def test_traps(self):
        self.check("trap 'cleanup; exit 0' EXIT\nrun_tests", (1, "EXIT trap"))
        self.check('trap -- "exit 0" INT 0\nrun_tests', (1, "EXIT trap"))
        self.check("trap 'echo \"exit 0\"' EXIT\ntrap 'exit 0' TERM\nrun_tests")
        self.check("trap 'rc=$?; cleanup; exit \"$rc\"' EXIT\nrun_tests")

    def test_wrapper_waits(self):
        for launcher in ("setsid", "nohup"):
            self.check(launcher + ' ./suite > log 2>&1 & wait "$!"', (1, f"wait watches $! from {launcher}"))
            self.check(launcher + ' ./suite &\npid=$!\nwhile kill -0 "$pid"; do sleep 1; done',
                       (3, f"kill watches $! from {launcher}"))
        self.check('nohup ./suite & job="$!"\nother &\nwait "${job}"', (3, "from nohup on line 1"))
        self.check('setsid ./suite &\npid=$!\ntail --pid="$pid" -f log', (3, "tail watches"))
        self.check('setsid ./suite &\npid=$!\ntail --pid "$pid" -f log', (3, "tail watches"))
        self.check('check() { nohup ./suite & local pid=$!; wait "$pid"; }', (1, "from nohup"))
        self.check('env MODE=fast setsid ./suite & wait "$!"', (1, "from setsid"))
        self.check('nohup ./suite &\nwhile ps -p "$!" >/dev/null; do sleep 1; done', (2, "ps watches"))

    def test_wait_for_other_job(self):
        self.check('run_tests & wait "$!"')
        self.check('nohup ./suite &\nother &\nwait "$!"')
        self.check('setsid ./suite & pid=$!\npid=123\nwait "$pid"')
        self.check('nohup ./suite & pid=$!\nwait "$other"')
        self.check('echo "setsid ./suite &"\nwait "$!"')

    def test_literals(self):
        self.check("echo 'x | tail; exit 0' # || true\n"
                   "printf '%s' \"# | grep x\"; run_tests 'x; echo' \\| tail")
        self.check("cat <<'END'\nset -o pipefail\nrun | head\nEND\nrun | tail", (5, "into tail"))
        self.check("run_tests\necho done # ignored \\", (2, "ends with echo"))


class Tree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, text="run_tests\necho done\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_guard(self, code, *args):
        proc = subprocess.run([sys.executable, "-I", endcodes.__file__, *args],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        if code != 2:
            verdicts = [s for s in proc.stdout.splitlines() if s.startswith("CHECK ")]
            self.assertEqual(len(verdicts), 1)
            self.assertTrue(verdicts[0].startswith("CHECK FAIL" if code else "CHECK PASS"))
        return proc.stdout + proc.stderr

    def test_names_and_extra(self):
        names = ["run.sh", "sub/a_test_case.sh", "suites-fast.sh", "check-all.sh", "test.sh"]
        for name in names + ["manual", "build.sh", ".git/run.sh"]:
            self.write(name)
        output = self.run_guard(1, "--root", self.root, "manual", "run.sh")
        self.assertEqual(output.count("ENDCODES "), 6)
        for name in names + ["manual"]:
            self.assertIn(f"ENDCODES {name}:2:", output)
        self.assertNotIn("build.sh", output)
        self.assertNotIn(".git/", output)

    def exceptions(self, *rows):
        entries = [dict({"path": "run.sh", "line": "echo done", "reason": "checked separately"}, **row)
                   for row in rows]
        return self.write("exceptions", json.dumps({"schema": "loom.endcodes-allow/1", "entries": entries}))

    def test_allow_shift(self):
        allow = self.exceptions({})
        self.write("run.sh")
        self.run_guard(0, self.root, "--allow", allow)
        self.write("run.sh", "# moved\nrun_tests\necho done\n")
        self.run_guard(0, self.root, "--allow", allow)

    def test_allow_trim(self):
        self.write("run.sh", "run_tests\n  echo done\t\n")
        self.run_guard(0, self.root, "--allow", self.exceptions({"line": "\techo done "}))

    def test_allow_path(self):
        self.write("run.sh")
        self.write("check.sh")
        output = self.run_guard(1, "--root", self.root, "--allow", self.exceptions({}))
        self.assertIn("check.sh:2:", output)
        self.assertNotIn("run.sh:", output)

    def test_allow_edit(self):
        allow = self.exceptions({})
        for line in ("echo  done", "echo done # changed", "echo DONE"):
            with self.subTest(line=line):
                self.write("run.sh", f"run_tests\n{line}\n")
                output = self.run_guard(1, self.root, "--allow", allow)
                self.assertIn("run.sh:2: script ends with echo", output)
                self.assertIn("run.sh: stale allow entry 1", output)
                self.assertIn("2 findings", output)

    def test_allow_stale(self):
        allow = self.exceptions({})
        for count in (0, 1):
            if count:
                self.write("run.sh", "run_tests\n")
            output = self.run_guard(1, self.root, "--allow", allow)
            self.assertIn("run.sh: stale allow entry 1", output)
            self.assertIn("echo done", output)
            self.assertIn(f"1 findings in {count} scripts", output)

    def test_allow_occurrence(self):
        self.write("run.sh", "run_tests || true\n  run_tests || true\n")
        row = {"line": "run_tests || true"}
        second = dict(row, occurrence=2)
        for entry, remaining in ((row, 2), (second, 1)):
            output = self.run_guard(1, self.root, "--allow", self.exceptions(entry))
            self.assertIn(f"run.sh:{remaining}: test status discarded", output)
            self.assertIn("1 findings", output)
        self.run_guard(0, self.root, "--allow", self.exceptions(row, second))

    def test_allow_counts_physical_lines(self):
        self.write("run.sh", "echo done\nrun_tests\necho done\n")
        allow = self.exceptions({"occurrence": 2})
        self.run_guard(0, self.root, "--allow", allow)
        self.write("run.sh", "echo done\nrun_tests\n")
        output = self.run_guard(1, self.root, "--allow", allow)
        self.assertIn("stale allow entry 1: missing occurrence 2", output)

    def test_result_end(self):
        result = self.write("result.txt", "summary\nEND\r\n")
        self.assertNotIn("INCOMPLETE", self.run_guard(0, self.root, "--result-file", result))
        for text in ("", "no errors\n", "summary\nEN", "NOT END\n", "END\nnext run\n"):
            with self.subTest(text=text):
                output = self.run_guard(1, self.root, "--result-file", self.write("result.txt", text))
                self.assertIn("INCOMPLETE", output)
                self.assertIn("missing final END line", output)

    def test_result_missing(self):
        good = self.write("complete", "END\n")
        missing = self.root / "missing"
        output = self.run_guard(1, self.root, "--result-file", good, "--result-file", missing)
        self.assertIn(f"INCOMPLETE {missing}", output)
        self.assertIn("1 INCOMPLETE of 2 results", output.splitlines()[-1])
        self.assertNotIn("CHECK PASS", output)
        self.run_guard(0, self.root)

    def test_bad_allow_and_usage(self):
        for change in ({"reason": " "}, {"line": 2}, {"line": " "}, {"line": "a\nb"},
                       {"path": "../run.sh"}, {"occurrence": True}, {"occurrence": 0},
                       {"occurrence": "2"}, {"unknown": 1}):
            with self.subTest(change=change):
                self.assertIn("entry 1", self.run_guard(2, self.root, "--allow", self.exceptions(change)))
        duplicate = self.exceptions({}, {"line": " echo done ", "occurrence": 1})
        self.assertIn("entry 2 duplicates entry 1", self.run_guard(2, self.root, "--allow", duplicate))
        for bad in ("{", "[]", '{"schema":"loom.endcodes-allow/2","entries":[]}'):
            self.run_guard(2, self.root, "--allow", self.write("exceptions", bad))
        self.run_guard(2, "--root", self.root, "missing")
        self.run_guard(2, "--root", self.root / "missing")


if __name__ == "__main__":
    unittest.main()
