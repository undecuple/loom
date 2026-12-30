"""measure.py writes a failed phase's log to stderr: error lines counted, the tail, an explicit omitted-lines line.

A fake `cmake` on PATH stands in for the build: configure succeeds, the build prints linker errors and fails."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MEASURE = os.path.join(os.path.dirname(HERE), "measure.py")

FAKE_CMAKE = """#!/bin/sh
case "$*" in
  *--build*)
    [ "$FAKE_BUILD" = fail ] || exit 0
    i=0
    while [ $i -lt 50 ]; do echo "[$i/50] compiling chunk_$i.cpp"; i=$((i+1)); done
    echo "ld.lld: error: undefined symbol: ps3_alpha"
    echo ">>> referenced by chunk_1.o"
    echo "ld.lld: error: undefined symbol: ps3_beta"
    echo "ld.lld: error: undefined symbol: ps3_alpha"
    echo "ld.lld: error: undefined symbol: ps3_alpha"
    echo "chunk_2.cpp:3:1: error: unknown type name 'foo'"
    i=0
    while [ $i -lt 150 ]; do echo "trailing line $i"; i=$((i+1)); done
    exit 1 ;;
esac
exit 0
"""


class MeasureFailedLog(unittest.TestCase):
    def run_measure(self, mode, extra=()):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bin"))
            fake = os.path.join(tmp, "bin", "cmake")
            with open(fake, "w") as stream:
                stream.write(FAKE_CMAKE)
            os.chmod(fake, 0o755)
            env = dict(os.environ, PATH=os.path.join(tmp, "bin") + os.pathsep + os.environ["PATH"], FAKE_BUILD=mode)
            return subprocess.run([sys.executable, MEASURE, os.path.join(tmp, "build"), *extra, "--", "-DPORT_NAME=fake"],
                                  capture_output=True, text=True, env=env)

    def test_failure_lists_counted_errors_tail_and_omitted(self):
        r = self.run_measure("fail")
        self.assertEqual(r.returncode, 1)
        err = r.stderr
        self.assertIn("x3 ld.lld: error: undefined symbol: ps3_alpha", err)
        self.assertIn("x1 ld.lld: error: undefined symbol: ps3_beta", err)
        self.assertIn("x1 chunk_2.cpp:3:1: error: unknown type name 'foo'", err)
        self.assertEqual(err.count("undefined symbol: ps3_alpha"), 1)
        self.assertIn("trailing line 149", err)
        self.assertNotIn("trailing line 49\n", err)
        omitted = [l for l in err.splitlines() if "lines omitted" in l]
        self.assertEqual(len(omitted), 1, err)
        self.assertIn("full log at", omitted[0])
        self.assertRegex(omitted[0], r"measure: 106 lines omitted")  # 206 lines, last 100 shown

    def test_budget_overflow_is_reported_not_dropped(self):
        from importlib.machinery import SourceFileLoader
        measure = SourceFileLoader("measure", MEASURE).load_module()
        import io
        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, "x.log")
            with open(log, "w") as stream:
                for i in range(200):
                    stream.write(f"ld.lld: error: undefined symbol: sym_{i}\n")
            out = io.StringIO()
            measure.report_failure("link", log, out, budget=2000, tail=5)
        text = out.getvalue()
        self.assertRegex(text, r"measure: \d+ distinct error lines omitted")
        self.assertLessEqual(len(text), 2000 + 400)

    def test_passing_phases_print_nothing_extra(self):
        r = self.run_measure("pass")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, "")


if __name__ == "__main__":
    unittest.main()
