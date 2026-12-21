"""status.py: the queue, the section rules and their negative controls, on synthetic GOAL files."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import status  # noqa: E402

REPO = os.path.dirname(os.path.dirname(HERE))


def goal(header="## Campaign acceptance", done=0, n=7):
    lines = ["# Goal", "", header, "", "Intro text.", ""]
    lines += [f"{i}. [{'x' if i <= done else ' '}] **Check {i}.** Details." for i in range(1, n + 1)]
    lines += ["", "## Acceptance", "1. [x] **Fixture**", ""]
    return "\n".join(lines)


class Status(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="goals-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(text)
        return path

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = status.main(list(args))
        return rc, out.getvalue() + err.getvalue()

    def test_progress(self):
        self.assertEqual(status.progress("a", goal()), (0, "Check 1"))
        self.assertEqual(status.progress("a", goal(done=3)), (3, "Check 4"))
        self.assertEqual(status.progress("a", goal(done=7)), (7, None))
        self.assertEqual(status.progress("a", goal("## Campaign acceptance · 02 / 03", 1), 2, 3), (1, "Check 2"))
        self.assertEqual(status.progress("a", goal(n=4), checks=4), (0, "Check 1"))

    def test_bad_sections_are_errors(self):
        text = goal()
        for bad in (text.replace("2. [", "1. ["), text.replace("7. [ ] **Check 7.** Details.\n", ""),
                    text + "\n" + text, text.replace("## Campaign acceptance", "## Acceptance criteria"),
                    goal("## Campaign acceptance · 01 / 03")):
            with self.subTest(bad=bad[:60]), self.assertRaises(ValueError):
                status.progress("a", bad, 2, 3)

    def test_roster_queue(self):
        self.write("kz3/GOAL.md", goal("## Campaign acceptance · 01 / 03", done=7))
        self.write("kz2/GOAL.md", goal("## Campaign acceptance · 02 / 03", done=2))
        self.write("rc1/GOAL.md", goal(done=0))
        roster = self.write("roster.json", json.dumps({"goals": [
            {"id": "kz3", "goal": "kz3/GOAL.md"}, {"id": "kz2", "goal": "kz2/GOAL.md"},
            {"id": "rc1", "goal": "rc1/GOAL.md"}]}))
        rc, out = self.cli("--roster", roster)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines(), [
            "01  kz3      7/7  DONE    all checks signed off",
            "02  kz2      2/7  NEXT    Check 3",
            "03  rc1      0/7  QUEUED  Check 1"])
        rc, out = self.cli("--roster", roster, "--json")
        self.assertEqual(json.loads(out)[1]["state"], "NEXT")

    def test_roster_and_cli_errors(self):
        self.write("a/GOAL.md", goal("## Campaign acceptance · 02 / 02"))
        rc, out = self.cli(os.path.join(self.tmp, "a", "GOAL.md"))       # it is 01 / 01 here
        self.assertEqual(rc, 2)
        self.assertIn("02 / 02", out)
        for doc in ({"goals": []}, {"goals": [{"id": "a"}]}, {"goals": [{"id": "a", "goal": "a/GOAL.md"}] * 2}, []):
            roster = self.write("bad.json", json.dumps(doc))
            self.assertEqual(self.cli("--roster", roster)[0], 2, doc)
        self.assertEqual(self.cli()[0], 2)

    def test_template_parses(self):
        path = os.path.join(REPO, "docs", "goal-template.md")
        if not os.path.isfile(path):
            self.skipTest("not a full checkout")
        with open(path, encoding="utf-8") as stream:
            self.assertEqual(status.progress("template", stream.read()), (0, "Source and reference"))


if __name__ == "__main__":
    unittest.main()
