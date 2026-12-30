# Switch and stand-in register

Keep `switches.json` at the root of a port. Give each temporary implementation, switch and test aid an owner, a
review date and a concrete condition for turning it on or removing it. Run the check when the source changes and
use the table to plan reviews.

```sh
python3 localbuild/switches/switches.py port/switches.json
python3 localbuild/switches/switches.py port/switches.json --list
python3 localbuild/switches/switches.py port/switches.json --due 7 --today 2032-02-28
```

`--list` prints rows in review order. `--due DAYS` includes overdue rows and reviews through the last day,
inclusive. Use `--due 0` for today and earlier. Both views still check the entire register. A review expires the
day **after** its date. The clock uses the local date unless you pass `--today YYYY-MM-DD`.

The final line starts with `CHECK PASS` (exit 0) or `CHECK FAIL` (exit 1, details on standard error).
Bad command arguments give usage and exit 2.

## Player builds

Set `player-build` to `"yes"` or `"no"` on every row, independently of its kind and default. A run script
can run the check without a table option. Stop on a nonzero exit. On success, read the lines starting with
`PLAYER-DENY ` and refuse to set any ID following that prefix in a player's build. Each denied ID appears
once, in sorted order. The template below prints these lines before the verdict.

```text
PLAYER-DENY --trace-load
PLAYER-DENY skip
```

The two table views show the permission on each displayed row. A due-date filter can hide a denied ID, so
use the default check for the complete list.

## Template

This made-up port reads `DEMO_CACHE` in `use_cache`, accepts `--trace-load` and has a temporary `skip_load` body.
Replace the names, patterns, dates and evidence with the port's own.

```json
{
  "schema": "loom.switches/1",
  "scan": {
    "globs": ["src/**/*.c"],
    "env": ["getenv\\(\"(DEMO_[A-Z0-9_]+)\"\\)"],
    "options": ["--trace-[a-z-]+"]
  },
  "rows": [
    {
      "id": "DEMO_CACHE", "kind": "switch",
      "hides": "The faster reader is off until its output matches.",
      "where": {"file": "src/build.c", "symbol": "use_cache"},
      "default": "off", "player-build": "yes", "owner": "storage",
      "proof-missing": "Compare a cold read with a warm read.",
      "ends-when": "Enable after both reads give the same bytes.",
      "review-by": "2032-03-01", "cost": "M 2 ms per read"
    },
    {
      "id": "skip", "kind": "stand-in",
      "hides": "The preview skips loading empty tiles.",
      "where": {"file": "stub.h", "symbol": "skip_load"},
      "default": "on", "player-build": "no", "owner": "preview",
      "proof-missing": "Load an empty tile with the regular reader.",
      "ends-when": "Remove when an empty tile draws a blank square.",
      "review-by": "2032-02-28", "cost": "unmeasured"
    },
    {
      "id": "--trace-load", "kind": "test-only",
      "hides": "Tracing changes load times.",
      "where": {"file": "src/build.c", "symbol": "flag"},
      "default": "off", "player-build": "no", "owner": "tests",
      "proof-missing": "Reproduce a double read without tracing.",
      "ends-when": "Remove once the double read has a regression test.",
      "review-by": "2032-02-29", "cost": "G 1 ms per trace"
    }
  ]
}
```

## What the check covers

- Use the fields shown above. Each row has a unique `id`. Use the exact switch name, including leading dashes
  for options. A stand-in without a switch can have its own descriptive ID. Row values other than `where` are
  nonblank, single-line strings. Give `cost` as `M` (measured) or `G` (guess) followed by a space and detail,
  or use `unmeasured`.
- Paths are relative to the register's folder. Each `where.file` must be a readable UTF-8 source file inside
  that folder, even if the globs omit it. Use a literal identifier for `where.symbol`. The check looks for that
  text with no adjoining letters, digits or underscores.
- Each `scan.globs` pattern must match at least one source file. Use `**/` to include subfolders. The two
  pattern lists use Python regular expressions. One list can be empty. The checker compares each match with
  the row IDs, using the whole match or the single capture group if present. Use `(?:...)` for grouping
  without capturing. Empty names fail.
- Scanning is line by line and case sensitive by default. Comments and string literals count. Choose globs
  and patterns that cover the port's conventions. The check cannot tell whether a symbol runs, whether a
  default changed or whether a name is assembled at run time.

Run the synthetic tests with `python3 -W error::ResourceWarning -m unittest discover -s localbuild/switches`.
