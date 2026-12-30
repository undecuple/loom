"""Run the checker on a made-up port. Each fault starts from a passing register."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class Register(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "port"
        self.src = self.root / "src"
        self.src.mkdir(parents=True)
        self.source = self.src / "build.c"
        self.source.write_text('int use_cache() { return getenv("DEMO_CACHE") != 0; }\n'
                               'const char *flag = "--trace-load";\n', encoding="utf-8")
        self.stub = self.root / "stub.h"
        self.stub.write_text("void skip_load();\n", encoding="utf-8")
        self.register = self.root / "switches.json"
        self.scan = {"globs": ["src/**/*.c"], "env": [r'getenv\("(DEMO_\w+)"\)'],
                     "options": [r"--trace-[a-z-]+"]}
        self.rows = [
            self.row("DEMO_CACHE", "switch", "src/build.c", "use_cache", "2032-03-01", "M 2 ms"),
            self.row("skip", "stand-in", "stub.h", "skip_load", "2032-02-28", "unmeasured"),
            self.row("--trace-load", "test-only", "src/build.c", "flag", "2032-02-29", "G 1 ms"),
        ]
        self.data = {"schema": "loom.switches/1", "scan": self.scan, "rows": self.rows}

    @staticmethod
    def row(name, kind, file, symbol, review, cost):
        return {"id": name, "kind": kind, "where": {"file": file, "symbol": symbol},
                "owner": "storage", "default": "off", "player-build": "yes", "hides": "slow load",
                "proof-missing": "cold load timing", "ends-when": "cold load under budget",
                "review-by": review, "cost": cost}

    def run_tool(self, *args, code=0, raw=None):
        self.register.write_text(json.dumps(self.data) if raw is None else raw, encoding="utf-8")
        p = subprocess.run([sys.executable, "-W", "error", str(HERE / "switches.py"), str(self.register),
                            "--today", "2032-02-28", *args], cwd=self.root.parent, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        self.assertNotIn("Traceback", p.stderr)
        if code == 2:
            self.assertIn("usage:", p.stderr)
        else:
            verdicts = [line for line in p.stdout.splitlines() if line.startswith("CHECK ")]
            self.assertEqual(len(verdicts), 1)
            self.assertTrue(verdicts[0].startswith("CHECK FAIL " if code else "CHECK PASS "), p.stdout)
            if not code:
                self.assertEqual(p.stderr, "")
        return p

    def test_valid_register_and_list(self):
        self.assertEqual(self.run_tool().stdout, "CHECK PASS switches (3 rows)\n")
        table = self.run_tool("--list").stdout.splitlines()
        self.assertEqual([line.split()[3] for line in table[1:-1]], ["skip", "--trace-load", "DEMO_CACHE"])
        self.assertIn("storage", table[1])
        self.assertIn("M 2 ms", table[3])

    def test_readme_template(self):
        readme = (HERE / "README.md").read_text(encoding="utf-8")
        template = readme.split("```json\n", 1)[1].split("```", 1)[0]
        self.assertEqual(self.run_tool(raw=template).stdout.splitlines(),
                         ["PLAYER-DENY --trace-load", "PLAYER-DENY skip", "CHECK PASS switches (3 rows)"])

    def test_player_build_denials_follow_the_field(self):
        self.rows[0]["player-build"] = "no"
        self.assertEqual(self.run_tool().stdout.splitlines(), ["PLAYER-DENY DEMO_CACHE", "CHECK PASS switches (3 rows)"])
        self.assertIn("DEMO_CACHE  no  off", self.run_tool("--list").stdout)
        self.assertNotIn("PLAYER-DENY", self.run_tool("--today", "2032-03-02", code=1).stdout)

    def test_player_build_requires_explicit_yes_or_no(self):
        self.rows[0].pop("player-build")
        self.assertIn("player-build", self.run_tool(code=1).stderr)
        for value in ("maybe", True, 0):
            with self.subTest(value=value):
                self.rows[0]["player-build"] = value
                self.assertIn("player-build", self.run_tool(code=1).stderr)

    def test_due_includes_today_and_last_day(self):
        today = self.run_tool("--due", "0").stdout
        self.assertIn("skip", today)
        self.assertNotIn("--trace-load", today)
        tomorrow = self.run_tool("--due", "1").stdout
        self.assertIn("--trace-load", tomorrow)
        self.assertNotIn("DEMO_CACHE", tomorrow)

    def test_expired_review(self):
        p = self.run_tool("--today", "2032-02-29", "--due", "0", code=1)
        self.assertIn("skip review-by 2032-02-28 expired", p.stderr)
        self.assertIn("skip", p.stdout)
        self.assertNotIn("--trace-load", p.stderr)

    def test_missing_owner_or_date(self):
        for field in ("owner", "review-by"):
            with self.subTest(field=field):
                value = self.rows[0].pop(field)
                self.assertIn(field, self.run_tool(code=1).stderr)
                self.rows[0][field] = value

    def test_invalid_row_fields(self):
        for field, bad in (("owner", "  "), ("owner", 1), ("review-by", "2031-02-29"),
                           ("review-by", "20320301"), ("cost", "3 ms"), ("cost", "G "),
                           ("kind", "stub"), ("proof-missing", ""), ("ends-when", None),
                           ("hides", []), ("default", ""), ("where", {"file": "stub.h"})):
            with self.subTest(field=field, bad=bad):
                original = self.rows[0][field]
                self.rows[0][field] = bad
                self.assertIn(field, self.run_tool(code=1).stderr)
                self.rows[0][field] = original

    def test_duplicate_id(self):
        self.rows.append(self.rows[0])
        self.assertIn("duplicate id", self.run_tool(code=1).stderr)

    def test_bad_register(self):
        for raw in ("{", "[]", '{"schema":1,"schema":2}', json.dumps(dict(self.data, rows={})),
                    json.dumps(dict(self.data, schema="loom.switches/2"))):
            with self.subTest(raw=raw):
                self.run_tool(raw=raw, code=1)

    def test_missing_file_outside_scan(self):
        self.rows[1]["where"]["file"] = "gone.h"
        self.assertIn("gone.h", self.run_tool("--list", code=1).stderr)

    def test_symbol_must_be_whole_and_in_the_named_file(self):
        self.stub.write_text("void use_cache();\nvoid skip_load();\n", encoding="utf-8")
        code = self.source.read_text(encoding="utf-8")
        self.source.write_text(code.replace("use_cache", "use_cache_old"), encoding="utf-8")
        self.assertIn("missing symbol 'use_cache'", self.run_tool("--due", "0", code=1).stderr)

    def test_unregistered_env(self):
        nested = self.src / "other"
        nested.mkdir()
        (nested / "more.c").write_text('\ngetenv("DEMO_CACHE"); getenv("DEMO_NEW");\n', encoding="utf-8")
        self.assertIn("more.c:2 unregistered switch 'DEMO_NEW'", self.run_tool(code=1).stderr)

    def test_unregistered_option(self):
        self.rows.pop()
        self.assertIn("build.c:2 unregistered switch '--trace-load'", self.run_tool(code=1).stderr)

    def test_scan_uses_the_ports_patterns_and_globs(self):
        self.stub.write_text('void skip_load(); // "--trace-extra"\n', encoding="utf-8")
        self.run_tool()
        self.scan["globs"].append("*.h")
        self.assertIn("--trace-extra", self.run_tool(code=1).stderr)
        self.scan["options"] = [r'"(--trace-load)"']
        self.run_tool()

    def test_empty_register_still_scans(self):
        self.rows.clear()
        p = self.run_tool(code=1)
        self.assertIn("DEMO_CACHE", p.stderr)
        self.assertIn("--trace-load", p.stderr)
        self.source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        self.assertIn("0 rows", self.run_tool().stdout)

    def test_unreadable_source_text(self):
        (self.src / "more.c").write_bytes(b"\xff")
        self.assertIn("utf-8", self.run_tool(code=1).stderr)

    def test_bad_scan(self):
        for change in ({"env": ["("]}, {"options": ["(a)(b)"]}, {"globs": []}, {"env": [], "options": []},
                       {"options": ["a*"]}, {"globs": ["lost/*.c"]}, {"globs": ["../*.c"]}, {"env": "value"}):
            with self.subTest(change=change):
                self.data["scan"] = dict(self.scan, **change)
                self.run_tool(code=1)

    def test_paths_stay_inside_port(self):
        outside = self.root.parent / "outside.h"
        outside.write_text("void skip_load();\n", encoding="utf-8")
        for path in ("../outside.h", str(outside)):
            self.rows[1]["where"]["file"] = path
            self.run_tool(code=1)
        self.rows[1]["where"]["file"] = "stub.h"
        try:
            (self.src / "link.c").symlink_to(outside)
        except OSError:
            self.skipTest("cannot create a symbolic link here")
        self.assertIn("outside the port", self.run_tool(code=1).stderr)

    def test_usage(self):
        self.run_tool("--today", "2032-02-30", code=2)
        self.run_tool("--due", "-1", code=2)
        self.run_tool("--due", "2", "--list", code=2)


if __name__ == "__main__":
    unittest.main()
