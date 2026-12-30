# lift/diff: compare two lift outputs function by function

`lift_diff.py` shows which lifted functions a lifter change touched: changed, added or removed, with a unified diff
for each. Every change to the lifter gets reviewed this way. Lift the same executable with the old and the new
lifter, then read exactly the functions that differ.

```sh
python3 lift/diff/lift_diff.py local/lift-old local/lift-new [--ignore-comments] [--diff-dir local/lift-diff] \
    [--json local/lift-diff.json] [--show 20] [--expect-same]
```

**How it splits the output:**
- Every top-level function definition whose name matches `--name` is one unit. The default matches the lifter's
  `<prefix>func_<address>` names.
- Functions are found by brace matching that skips comments, strings, character literals and preprocessor lines.
- Units are compared by name across all files, so moving a function to another chunk file is not a change.
- Text outside the functions (headers, tables, declarations) is compared per file.
- `--ignore-comments` drops comments and spacing differences before comparing.

**Exit codes:** 0 for a finished comparison and 2 for bad input (unbalanced braces, an empty or missing folder).
With `--expect-same` it is a determinism check: two lifts of the same input must be identical, and any difference
exits 1.

**Output:** the counts and the `--show` largest changes. `--diff-dir` writes one `.diff` per changed unit, and
`--json` writes a `loom.lift-diff/1` report. Both hold a game's lifted code or function addresses, so they belong in
the port's ignored `local/` folder, like the lift itself.

**Speed:** two synthetic trees of 100 MB each (40 chunk files, 200,000 functions) compare in about 6 seconds.

## Test

```sh
python3 -m unittest discover -s lift/diff   # 9 tests on synthetic lift outputs
```

The tests cover:
- braces inside comments, strings, character literals and macros;
- identical lifts;
- a function moved to another chunk;
- changed, added and removed functions, with the diff text and the JSON report;
- comment-only changes;
- changes outside functions;
- name prefixes and duplicate names;
- a macro before a brace, matched fast;
- bad input.
