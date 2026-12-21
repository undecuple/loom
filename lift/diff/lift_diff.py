#!/usr/bin/env python3
"""Compare two lift outputs function by function: which lifted functions changed, were added or were removed.

    lift_diff.py OLD_DIR NEW_DIR [--glob '*.cpp'] [--glob '*.c'] [--name REGEX] [--ignore-comments]
                 [--diff-dir DIR] [--json FILE] [--show N] [--expect-same]

Both folders hold a lifter's generated C or C++ (any number of chunk files). Every top-level function definition whose
name matches --name (default: the lifter's `<prefix>func_<address>` names) is one unit, found by brace matching that
skips comments, strings and character literals. Units are compared by name across all files, so moving a function
to another chunk is not a change. Text outside those functions (headers, tables, declarations) is compared per file.

Use it on every lifter change: lift the same executable with the old and the new lifter, then review exactly the
functions that differ. With --expect-same it is a determinism check (two lifts of the same input must be identical):
any difference exits 1. Otherwise the exit code is 0 for a finished comparison and 2 for bad input.

Prints counts and the --show largest changes (by changed lines). --diff-dir writes one unified diff per changed unit;
--json writes a "loom.lift-diff/1" report. Both hold lifted code or function addresses of a game, so they belong in
the port's ignored local/ folder.
"""
import argparse
import difflib
import fnmatch
import json
import os
import re
import sys

DEFAULT_NAME = r"\w*func_[0-9A-Fa-f]+\w*"


class InputError(Exception):
    pass


def _skip(text, i):
    """If a comment, string, character literal or preprocessor line starts at i, return the index after it."""
    if text[i] == "#" and text[text.rfind("\n", 0, i) + 1:i].strip() == "":
        j = i
        while True:
            j = text.find("\n", j)
            if j < 0:
                return len(text)
            if text[j - 1] != "\\":
                return j
            j += 1
    if text.startswith("//", i):
        j = text.find("\n", i)
        return len(text) if j < 0 else j
    if text.startswith("/*", i):
        j = text.find("*/", i + 2)
        return len(text) if j < 0 else j + 2
    if text[i] in "\"'":
        q, j = text[i], i + 1
        while j < len(text) and text[j] != q:
            j += 2 if text[j] == "\\" else 1
        return min(j + 1, len(text))
    return None


HEAD_WINDOW = 4096  # a function head is searched for in at most this many characters before its brace
_SIGNIFICANT = re.compile(r"""[{};#"'/]""")


def split_units(text, name_re):
    """[(name, start, end)] for every top-level function definition whose name matches, and the text outside them."""
    units, depth, i, n = [], 0, 0, len(text)
    # name(params) [qualifiers] {: no nested repetition (each qualifier starts with whitespace), so no backtracking
    head = re.compile(r"(\w+)\s*\((?:[^;{}()]|\([^;{}()]*\))*\)(?:\s+\w+)*\s*$")
    stmt_start = 0
    open_at = None
    while i < n:
        m = _SIGNIFICANT.search(text, i)  # jump to the next character that can matter
        if not m:
            break
        i = m.start()
        j = _skip(text, i)
        if j is not None:
            i = j
            continue
        c = text[i]
        if c == "{":
            if depth == 0:
                m = head.search(text, max(stmt_start, i - HEAD_WINDOW), i)
                # the unit starts at the line holding its name (comments and lines above it stay outside)
                open_at = ((m.group(1), text.rfind("\n", 0, m.start()) + 1)
                           if m and name_re.fullmatch(m.group(1)) else None)
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                raise InputError("unbalanced braces")
            if depth == 0:
                if open_at:
                    units.append((open_at[0], open_at[1], i + 1))
                open_at = None
                stmt_start = i + 1
        elif c == ";" and depth == 0:
            stmt_start = i + 1
        i += 1
    if depth:
        raise InputError("unbalanced braces")
    return units


def strip_comments(text):
    out, i, n = [], 0, len(text)
    while i < n:
        j = _skip(text, i)
        if j is not None:
            if text[i] in "\"'":
                out.append(text[i:j])
            i = j
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def normalise(text, ignore_comments):
    if ignore_comments:
        text = strip_comments(text)
    lines = [ln.rstrip() for ln in text.strip("\n").splitlines()]
    if ignore_comments:  # a removed comment leaves spaces and empty lines behind
        return [" ".join(ln.split()) for ln in lines if ln.strip()]
    return lines


def load_tree(root, globs, name_re, ignore_comments):
    if not os.path.isdir(root):
        raise InputError(f"{root}: not a folder")
    units, outside, files = {}, {}, 0
    for d, dirs, names in os.walk(root):
        dirs.sort()
        for f in sorted(names):
            if not any(fnmatch.fnmatch(f, g) for g in globs):
                continue
            path = os.path.join(d, f)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            try:
                found = split_units(text, name_re)
            except InputError as e:
                raise InputError(f"{path}: {e}") from None
            files += 1
            rest, last = [], 0
            for name, s, e in found:
                key = name
                k = 2
                while key in units:
                    key = f"{name}#{k}"
                    k += 1
                units[key] = normalise(text[s:e], ignore_comments)
                rest.append(text[last:s])
                last = e
            rest.append(text[last:])
            outside[rel] = normalise("".join(rest), ignore_comments)
    if not files:
        raise InputError(f"{root}: no files match {', '.join(globs)}")
    return units, outside, files


def compare(old, new, kind):
    rows = []
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        if a is None:
            rows.append({"kind": kind, "name": key, "change": "added", "lines": len(b), "diff": None})
            continue
        if b is None:
            rows.append({"kind": kind, "name": key, "change": "removed", "lines": len(a), "diff": None})
            continue
        diff = list(difflib.unified_diff(a, b, f"old/{key}", f"new/{key}", lineterm="", n=2))
        changed = sum(1 for ln in diff if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
        rows.append({"kind": kind, "name": key, "change": "changed", "lines": changed, "diff": diff})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--glob", action="append")
    ap.add_argument("--name", default=DEFAULT_NAME)
    ap.add_argument("--ignore-comments", action="store_true")
    ap.add_argument("--diff-dir")
    ap.add_argument("--json")
    ap.add_argument("--show", type=int, default=20)
    ap.add_argument("--expect-same", action="store_true")
    args = ap.parse_args(argv)
    globs = args.glob or ["*.cpp", "*.cc", "*.c", "*.h", "*.hpp"]
    try:
        name_re = re.compile(args.name)
        old_units, old_out, old_files = load_tree(args.old, globs, name_re, args.ignore_comments)
        new_units, new_out, new_files = load_tree(args.new, globs, name_re, args.ignore_comments)
    except (InputError, re.error, OSError) as e:
        print(f"lift_diff: {e}", file=sys.stderr)
        return 2
    rows = compare(old_units, new_units, "function") + compare(old_out, new_out, "outside")
    counts = {"files_old": old_files, "files_new": new_files, "functions_old": len(old_units),
              "functions_new": len(new_units)}
    for ch in ("changed", "added", "removed"):
        counts[ch] = sum(1 for r in rows if r["kind"] == "function" and r["change"] == ch)
    counts["same"] = len(set(old_units) & set(new_units)) - counts["changed"]
    counts["outside_changed"] = sum(1 for r in rows if r["kind"] == "outside")
    counts["changed_lines"] = sum(r["lines"] for r in rows if r["change"] == "changed")

    for r in sorted(rows, key=lambda r: (-r["lines"], r["name"]))[:max(args.show, 0)]:
        print(f"{r['change']:<8} {r['kind']:<8} {r['name']}  ({r['lines']} lines)")
    if args.diff_dir:
        os.makedirs(args.diff_dir, exist_ok=True)
        for r in rows:
            if r["diff"]:
                safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{r['kind']}-{r['name']}")
                with open(os.path.join(args.diff_dir, safe + ".diff"), "w", encoding="utf-8") as f:
                    f.write("\n".join(r["diff"]) + "\n")
    if args.json:
        report = {"schema": "loom.lift-diff/1", "counts": counts,
                  "units": [{k: r[k] for k in ("kind", "name", "change", "lines")} for r in rows]}
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1)
            f.write("\n")
    print("LIFTDIFF " + " ".join(f"{k}={v}" for k, v in counts.items()))
    if args.expect_same:
        same = not rows
        print("LIFTDIFF SAME" if same else "LIFTDIFF DIFFERENT")
        return 0 if same else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
