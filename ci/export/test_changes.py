"""changes.py: the repository's own CHANGELOG.md and docs/changes.json agree, and each kind of disagreement fails."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import changes  # noqa: E402

LOG = """# Changelog

## 0.2.0

### What a port will notice

- one changes its output (`rev-1234567/F1` again, on a line without its change)

### Changes

- `rev-1234567/F1` one (abc1234)
- `rev-1234567/F2` two, a long row that runs on
  to a second line *(PR #2)*

### Not yet addressed

- `rev-1234567/F3` three

## 0.1.0
"""


def row(n, status, change="abc1234"):
    return {"id": f"rev-1234567/F{n}", "title": str(n), "status": status, "change": change, "paths": ["a.py"],
            "test": "python3 -m unittest", "control": "a planted fault", "semantics": None, "limitation": "none"}


class Changes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "docs"))
        with open(os.path.join(self.root, "a.py"), "w") as f:
            f.write("")
        self.log = LOG
        self.rows = [row(1, "merged"), row(2, "open", "PR #2"),
                     dict(row(3, "not addressed", None), test=None, control=None)]

    def run_check(self, root=None):
        if root is None:
            with open(os.path.join(self.root, "CHANGELOG.md"), "w") as f:
                f.write(self.log)
            with open(os.path.join(self.root, "docs", "changes.json"), "w") as f:
                json.dump({"format": "loom.changes/1", "findings": self.rows}, f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = changes.main(["--root", root or self.root])
        return rc, out.getvalue()

    def assertFails(self, needle):
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn(needle, out)
        self.assertTrue(out.splitlines()[-1].startswith("CHANGES FAIL"), out)

    def test_repository_files_agree(self):
        rc, out = self.run_check(changes.ROOT)
        self.assertEqual(rc, 0, out)
        self.assertRegex(out.splitlines()[-1], r"^CHANGES OK \d+ findings")

    def test_synthetic_files_agree(self):
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.strip(), "CHANGES OK 3 findings in CHANGELOG.md and docs/changes.json")

    def test_unreleased_first_passes(self):
        self.log = LOG.replace("## 0.2.0", "## Unreleased\n\n- something new\n\n## 0.2.0", 1)
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)

    def test_duplicate_unreleased_heading_fails(self):
        self.log = LOG.replace("## 0.2.0", "## Unreleased\n\n- a\n\n## Unreleased\n\n- b\n\n## 0.2.0", 1)
        self.assertFails('release heading "## Unreleased" appears twice (lines 3 and 7)')

    def test_duplicate_version_heading_fails(self):
        self.log = LOG + "\n## 0.2.0 - 2026-12-20\n\n- again\n"
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertRegex(out.splitlines()[-1], r'^CHANGES FAIL CHANGELOG.md: release heading "## 0.2.0" appears '
                                               r"twice \(lines 3 and \d+\)")

    def test_unreleased_below_a_version_fails(self):
        self.log = LOG.replace("## 0.1.0", "## Unreleased\n\n- late\n\n## 0.1.0", 1)
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertRegex(out.splitlines()[-1], r'^CHANGES FAIL CHANGELOG.md: "## Unreleased" \(line \d+\) is not '
                                               r'the first release heading \("## 0.2.0" at line 3 comes first\)')

    def test_headings_in_code_blocks_are_not_release_headings(self):
        self.log = LOG.replace("## 0.1.0", "```\n## 0.2.0\n```\n\n## 0.1.0", 1)
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)

    def test_tilde_and_longer_fences_hide_headings(self):
        # CommonMark fences: three or more backticks or tildes, closed only by the same character at least as long.
        for name, block in (("tilde", "~~~\n## 0.2.0\n~~~"),
                            ("a shorter run does not close", "````\n```\n## 0.2.0\n````"),
                            ("the other character does not close", "~~~\n```\n## 0.2.0\n~~~"),
                            ("indented and with an info string", "   ~~~~ text\n## 0.2.0\n   ~~~~~  ")):
            with self.subTest(name):
                self.log = LOG.replace("## 0.1.0", block + "\n\n## 0.1.0", 1)
                rc, out = self.run_check()
                self.assertEqual(rc, 0, out)
        # Control: after a closed fence, a repeated heading still fails.
        self.log = LOG.replace("## 0.1.0", "~~~~\n~~~\n~~~~\n\n## 0.2.0\n\n## 0.1.0", 1)
        self.assertFails('release heading "## 0.2.0" appears twice (lines 3 and 23)')

    def test_bracketed_names_are_the_same_heading(self):
        # "## [Unreleased]" (Keep a Changelog's form) is "## Unreleased"; "## [0.2.0] - date" is "## 0.2.0".
        self.log = LOG.replace("## 0.2.0", "## [Unreleased]\n\n- a\n\n## Unreleased\n\n- b\n\n## 0.2.0", 1)
        self.assertFails('release heading "## Unreleased" appears twice (lines 3 and 7)')
        self.log = LOG.replace("## 0.1.0", "## [Unreleased]\n\n- late\n\n## 0.1.0", 1)
        self.assertFails('"## Unreleased" (line 19) is not the first release heading')
        self.log = LOG + "\n## [0.2.0](https://example.invalid/0.2.0) - 2026-12-20\n"
        self.assertFails('release heading "## 0.2.0" appears twice (lines 3 and 21)')

    def test_tabs_spaces_and_indentation_around_hashes(self):
        # A heading is up to three spaces, "##", then one or more spaces or tabs (as CommonMark reads it).
        for sep in ("\t", "   ", " \t"):
            with self.subTest(repr(sep)):
                self.log = LOG.replace("## 0.2.0", f"## Unreleased\n\n- a\n\n##{sep}Unreleased\n\n- b\n\n## 0.2.0", 1)
                self.assertFails('release heading "## Unreleased" appears twice (lines 3 and 7)')
        self.log = LOG.replace("## 0.1.0", "   ## 0.2.0\n\n## 0.1.0", 1)
        self.assertFails('release heading "## 0.2.0" appears twice (lines 3 and 19)')
        # Not headings: four spaces (an indented code block), no space after the hashes, or three hashes.
        self.log = LOG.replace("## 0.1.0", "    ## 0.2.0\n\n##0.2.0\n\n### 0.2.0\n\n## 0.1.0", 1)
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)

    def test_repository_release_headings_are_unique(self):
        with open(os.path.join(changes.ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            self.assertEqual(changes.heading_problems(f.read()), [])

    def test_id_only_in_the_changelog_fails(self):
        self.log = self.log.replace("three", "three, see also `rev-1234567/F4`")
        self.assertFails("rev-1234567/F4: in CHANGELOG.md, not in docs/changes.json")

    def test_id_only_in_the_index_fails(self):
        self.rows.append(row(5, "merged"))
        self.assertFails("rev-1234567/F5: in docs/changes.json, not in CHANGELOG.md")

    def test_merged_row_whose_commit_the_changelog_lacks_fails(self):
        self.rows[1] = row(2, "merged", "def5678")          # merged in the index, still marked PR #2 in the changelog
        self.assertFails("rev-1234567/F2: no CHANGELOG.md line names it with its change def5678")

    def test_open_row_must_name_a_pull_request(self):
        self.rows[1]["change"] = "def5678"
        self.assertFails("rev-1234567/F2: the change of a row that is open must be a pull request")

    def test_a_longer_pull_request_number_is_not_a_match(self):
        self.log = self.log.replace("*(PR #2)*", "*(PR #23)*")
        self.assertFails("rev-1234567/F2: no CHANGELOG.md line names it with its change PR #2")

    def test_unaddressed_finding_listed_as_a_change_fails(self):
        self.log = self.log.replace("- `rev-1234567/F3` three", "- three").replace(
            "two, a long", "two and `rev-1234567/F3`, a long")
        self.assertFails("rev-1234567/F3: not addressed in docs/changes.json, but CHANGELOG.md lists it outside")

    def test_fixed_finding_under_not_yet_addressed_fails(self):
        self.log = self.log.replace("- `rev-1234567/F3` three", "- `rev-1234567/F3` three, and `rev-1234567/F1`")
        self.assertFails("rev-1234567/F1: merged in docs/changes.json, but under \"Not yet addressed\"")

    def test_unknown_status_fails(self):
        self.rows[0]["status"] = "done"
        self.assertFails("status 'done'")

    def test_fixed_row_without_a_control_fails(self):
        self.rows[0]["control"] = None
        self.assertFails("rev-1234567/F1: a merged row needs a control")

    def test_missing_field_fails(self):
        del self.rows[2]["limitation"]
        self.assertFails("row 2: needs the fields")

    def test_path_not_in_the_tree_fails(self):
        self.rows[0]["paths"] = ["gone.py"]
        self.assertFails("rev-1234567/F1: path gone.py is not in the tree")

    def test_duplicate_row_fails(self):
        self.rows.append(row(1, "merged"))
        self.assertFails("rev-1234567/F1: listed twice")

    def test_missing_index_is_usage(self):
        root = os.path.join(self.root, "empty")
        os.makedirs(root)
        rc, out = self.run_check(root)
        self.assertEqual(rc, 2, out)


if __name__ == "__main__":
    unittest.main()
