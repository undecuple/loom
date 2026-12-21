#!/usr/bin/env python3
"""Reproducible-build check: two builds from the same dump must give byte-identical output, so a player's build can be
compared with a known-good one and bugs can't hide in build differences.

    repro.py twice --a DIR --b DIR [FILTERS] [--json FILE] -- BUILD COMMAND ...
    repro.py compare A B [FILTERS] [--json FILE]
    repro.py fingerprint DIR [FILTERS] [--out FILE]
    FILTERS: [--include GLOB ...] [--ignore GLOB ...] [--require GLOB ...] [--allow-empty]

twice runs the build command once per folder, with every "{work}" in it replaced by that folder (DIR A, then DIR B;
neither may exist yet, and the two should have different names and depths, so a path that leaks into the output
shows up), then compares them. The folders are kept.

compare takes two build folders, or a folder and a fingerprint file (or two fingerprints). Files are matched by their
path inside the folder; --include limits the comparison to matching paths (default: everything) and --ignore leaves
paths out (a build system's own files, caches keyed by absolute paths). Globs use "/" and "**" spans folders.
--require names an output that must exist: each one must match a compared path on both sides (and in a fingerprint
when it is written). With more than one --include, at least one --require is needed, so a mistyped pattern or a
missing output can't hide behind the others. A selection of no files fails (REPRO EMPTY) unless --allow-empty is
given: two empty folders, or a mistyped --include, prove nothing. For each difference it says:
  - only in A / only in B;
  - a differing lift source (ppu_recomp*.cpp/.c/.h and other C/C++ files): the functions that differ, by name, through
    lift/diff;
  - a differing binary or other file: its size in each, the first differing byte, and whether it holds its own build
    folder's path (a path leak: the player's folder inside the library, and the usual cause of a difference).
The folder roots are never printed; they read <A> and <B>. Prints REPRO SAME <n> files, REPRO DIFFERS <k> of <n>,
REPRO MISSING <k> of <n> required outputs or REPRO EMPTY; --json writes loom.repro-result/2.

fingerprint writes the SHA-256 and size of every compared file (schema loom.repro-fingerprint/1), to compare a
player's build with a known-good one later. The hashes come from the player's game, so the file stays out of git:
the default is local/repro-fingerprint.json, and a path git tracks, or one inside a work tree that git doesn't
ignore, is refused.

Exit 0 when the same (or after fingerprint), 1 when they differ, a required output is missing, nothing was selected
or a build fails, 2 on bad usage. Standard library
only; the compared folders are only read.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "lift", "diff"))
sys.path.insert(0, os.path.join(ROOT, "lift", "ppu"))
import lift_diff  # noqa: E402
from override_check import untracked_problem  # noqa: E402

SCHEMA = "loom.repro-fingerprint/1"
RESULT_SCHEMA = "loom.repro-result/2"
DEFAULT_FINGERPRINT = os.path.join("local", "repro-fingerprint.json")
SOURCE_EXT = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".inc")


class UsageError(Exception):
    pass


def glob_re(pattern):
    """A path glob: "**" spans folders, "*" and "?" stay inside one."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def selector(include, ignore):
    inc = [glob_re(g) for g in include]
    ign = [glob_re(g) for g in ignore]

    def wanted(rel):
        if inc and not any(p.match(rel) for p in inc):
            return False
        return not any(p.match(rel) for p in ign)
    return wanted


def walk(root, wanted):
    files = {}
    for d, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            full = os.path.join(d, n)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.isfile(full) and wanted(rel):
                files[rel] = full
    return files


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Side:
    """One side of a comparison: a build folder (files on disk) or a fingerprint (hashes only)."""

    def __init__(self, path, wanted):
        self.path = path
        if os.path.isdir(path):
            self.root, self.files = os.path.abspath(path), walk(path, wanted)
            self.prints = None
        elif os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
                raise UsageError(f"{path}: neither a folder nor a {SCHEMA} file")
            self.root, self.files = None, None
            self.prints = {rel: v for rel, v in doc["files"].items() if wanted(rel)}
        else:
            raise UsageError(f"{path}: no such folder or file")

    def names(self):
        return set(self.files if self.files is not None else self.prints)

    def digest(self, rel):
        if self.prints is not None:
            return self.prints[rel]["sha256"], self.prints[rel]["size"]
        return sha256(self.files[rel]), os.path.getsize(self.files[rel])


def leaks(side, rel):
    """Does this file hold its own build folder's path?"""
    if side.files is None:
        return None
    with open(side.files[rel], "rb") as f:
        data = f.read()
    roots = {side.root, os.path.realpath(side.root)}
    return any(r.encode() in data for r in roots)


def first_difference(a, b):
    with open(a, "rb") as fa, open(b, "rb") as fb:
        offset = 0
        while True:
            x, y = fa.read(1 << 16), fb.read(1 << 16)
            if x != y:
                for i, (p, q) in enumerate(zip(x, y)):
                    if p != q:
                        return offset + i
                return offset + min(len(x), len(y))
            if not x:
                return None
            offset += len(x)


def source_detail(a_path, b_path):
    name_re = re.compile(lift_diff.DEFAULT_NAME)
    try:
        with open(a_path, encoding="utf-8", errors="replace") as f:
            ta = f.read()
        with open(b_path, encoding="utf-8", errors="replace") as f:
            tb = f.read()
        ua = {n: ta[s:e] for n, s, e in lift_diff.split_units(ta, name_re)}
        ub = {n: tb[s:e] for n, s, e in lift_diff.split_units(tb, name_re)}
    except lift_diff.InputError:
        return "a source that differs (not split into functions)"
    changed = sorted(n for n in set(ua) & set(ub) if ua[n] != ub[n])
    added, removed = sorted(set(ub) - set(ua)), sorted(set(ua) - set(ub))
    if not (changed or added or removed):
        return "differs outside its functions"
    parts = []
    for label, names in (("functions differ", changed), ("only in B", added), ("only in A", removed)):
        if names:
            parts.append(f"{label}: {', '.join(names[:8])}" + (f" and {len(names) - 8} more" if len(names) > 8 else ""))
    return "; ".join(parts)


def compare(a, b):
    """[(rel, kind, detail)] for every difference, and the number of compared paths."""
    names_a, names_b = a.names(), b.names()
    rows = [(rel, "only in A", "") for rel in sorted(names_a - names_b)]
    rows += [(rel, "only in B", "") for rel in sorted(names_b - names_a)]
    for rel in sorted(names_a & names_b):
        (ha, sa), (hb, sb) = a.digest(rel), b.digest(rel)
        if ha == hb and sa == sb:
            continue
        detail = f"sizes {sa} and {sb}"
        if a.files is not None and b.files is not None:
            if rel.endswith(SOURCE_EXT):
                detail = source_detail(a.files[rel], b.files[rel])
            else:
                at = first_difference(a.files[rel], b.files[rel])
                detail += f", first difference at byte {at}"
                leak = [s for s, side in (("A", a), ("B", b)) if leaks(side, rel)]
                if leak:
                    detail += f"; holds its own build folder's path ({' and '.join(leak)}): a path leak"
        rows.append((rel, "differs", detail))
    return rows, len(names_a | names_b)


def missing_required(required, sides):
    """[(glob, [side labels])] for each required glob that matches no compared path on some side."""
    missing = []
    for g in required:
        p = glob_re(g)
        absent = [label for label, names in sides if not any(p.match(n) for n in names)]
        if absent:
            missing.append((g, absent))
    return missing


def verdict(total, missing, n_required, allow_empty):
    """The failing result line for an empty selection or a missing required output, or None."""
    for g, absent in missing:
        print(f"  missing   {g}: no file in {' or '.join(absent)}")
    if not total and not allow_empty:
        return "REPRO EMPTY 0 files selected: check --include and --ignore (or pass --allow-empty)"
    if missing:
        return f"REPRO MISSING {len(missing)} of {n_required} required outputs"
    return None


def report(rows, total, json_path=None, missing=(), n_required=0, allow_empty=False):
    for rel, kind, detail in rows[:200]:
        print(f"  {kind:9} {rel}" + (f": {detail}" if detail else ""))
    if len(rows) > 200:
        print(f"  ... and {len(rows) - 200} more")
    failed = verdict(total, missing, n_required, allow_empty)
    print(failed or (f"REPRO DIFFERS {len(rows)} of {total}" if rows else f"REPRO SAME {total} files"))
    ok = not failed and not rows
    if json_path:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump({"schema": RESULT_SCHEMA, "pass": ok, "files": total,
                       "missing": [{"glob": g, "sides": absent} for g, absent in missing],
                       "differences": [{"path": r, "kind": k, "detail": d} for r, k, d in rows]}, f, indent=1)
            f.write("\n")
    return 0 if ok else 1


def compare_sides(a, b, args):
    rows, total = compare(a, b)
    missing = missing_required(args.require, [("A", a.names()), ("B", b.names())])
    return report(rows, total, args.json, missing, len(args.require), args.allow_empty)


def add_filters(p):
    p.add_argument("--include", action="append", default=[], metavar="GLOB")
    p.add_argument("--ignore", action="append", default=[], metavar="GLOB")
    p.add_argument("--require", action="append", default=[], metavar="GLOB",
                   help="an output that must exist on each side (needed with more than one --include)")
    p.add_argument("--allow-empty", action="store_true", help="accept a selection of no files")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    command = []
    if "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    t = sub.add_parser("twice")
    t.add_argument("--a", required=True)
    t.add_argument("--b", required=True)
    t.add_argument("--json")
    add_filters(t)
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--json")
    add_filters(c)
    f = sub.add_parser("fingerprint")
    f.add_argument("dir")
    f.add_argument("--out", default=DEFAULT_FINGERPRINT)
    add_filters(f)
    a = ap.parse_args(argv)
    wanted = selector(a.include, a.ignore)
    try:
        if len(a.include) > 1 and not a.require:
            raise UsageError("more than one --include: name the outputs that must exist with --require GLOB")
        if a.mode == "twice":
            if not command or not any("{work}" in x for x in command):
                raise UsageError("twice needs a build command after --, with {work} where the folder goes")
            if os.path.abspath(a.a) == os.path.abspath(a.b):
                raise UsageError("--a and --b must differ")
            for d in (a.a, a.b):
                if os.path.exists(d):
                    raise UsageError(f"{d} exists; twice builds into new folders")
            for label, d in (("A", a.a), ("B", a.b)):
                r = subprocess.run([x.replace("{work}", d) for x in command])
                if r.returncode != 0:
                    print(f"REPRO FAIL build {label} exited {r.returncode}")
                    return 1
            return compare_sides(Side(a.a, wanted), Side(a.b, wanted), a)
        if a.mode == "compare":
            return compare_sides(Side(a.a, wanted), Side(a.b, wanted), a)
        why = untracked_problem(a.out, what="the fingerprint holds hashes of the game's build output")
        if why:
            raise UsageError(why)
        if not os.path.isdir(a.dir):
            raise UsageError(f"{a.dir}: not a folder")
        files = walk(a.dir, wanted)
        failed = verdict(len(files), missing_required(a.require, [("the folder", files)]), len(a.require),
                         a.allow_empty)
        if failed:
            print(failed + "; no fingerprint written")
            return 1
        doc = {"schema": SCHEMA, "files": {rel: {"sha256": sha256(p), "size": os.path.getsize(p)}
                                           for rel, p in files.items()}}
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True)
            fh.write("\n")
        print(f"REPRO fingerprint of {len(files)} files written")
        return 0
    except (OSError, ValueError, UsageError) as e:
        print(f"repro: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
