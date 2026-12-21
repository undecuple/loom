#!/usr/bin/env python3
"""Build the shared lifter-only tree: one pinned ps3recomp commit plus an ordered patch series, restricted to the
lifter files, and say for every patch whether it applied.

    pin_series.py --toolkit REPO --commit SHA --files files.txt --series series.txt --dir kz3=DIR [--dir kz2=DIR]
                  [--out TREE] [--compare TREE] [--probe series2.txt]

REPO is a ps3recomp git checkout (read-only: only `git show COMMIT:path` is run in it). files.txt lists the toolkit
paths the lift needs (comments with #); a listed path that is not in the commit must be created by a patch of the
series. series.txt has one patch per line, "<tag> <file name>", applied in that order;
<tag> picks the folder from --dir. Each patch is applied with `git apply --include=<file>...` for the listed files
only, so a patch's runtime hunks are left out (the runtime is not part of the lifter pin).

--probe FILE: after the series, try each patch listed in FILE on the result, one at a time and independently, and say
"applies", "already-in" (it reverse-applies: the series already holds the same change) or "conflicts". Nothing is
kept from a probe.

--compare TREE: compare every listed file of the result with TREE/<path> ("same" or "DIFFERS").
--out TREE: copy the result there (a new or empty folder).

Prints one line per patch, then the SHA-256 of each resulting file, then one verdict line:
    PIN-SERIES OK <n> patches          or      PIN-SERIES FAIL <patch>: <reason>
Exit 0 on OK (and every --compare file the same), 1 on a failed patch or a differing file, 2 on usage errors.
Standard library only.
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile


def read_list(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                out.append(line)
    return out


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def git_apply(tree, patch, includes, extra=()):
    r = subprocess.run(["git", "apply", "--whitespace=nowarn"] + list(extra) + [f"--include={f}" for f in includes]
                       + [patch], cwd=tree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return r.returncode == 0, r.stdout.strip().splitlines()[:1]


def touches(patch, includes):
    """Does the patch change one of the listed files? Both `diff --git` and plain `diff -u` headers count."""
    with open(patch, encoding="utf-8", errors="surrogateescape") as f:
        text = f.read()
    changed = set()
    for line in text.splitlines():
        m = re.match(r"^diff --git a/(\S+) b/(\S+)", line) or re.match(r"^\+\+\+ [^/\s]+/([^\t\n]+?)(\t.*)?$", line)
        if m:
            changed.add(m.group(2) if line.startswith("diff") else m.group(1).strip())
    return bool(changed & set(includes))


def creates(patch, path):
    """Does the patch create `path` (a /dev/null source)?"""
    with open(patch, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    return any(lines[i] == "--- /dev/null" and lines[i + 1].split("\t")[0] in (f"+++ b/{path}", f"+++ {path}")
               for i in range(len(lines) - 1))


def resolve(entry, dirs):
    parts = entry.split()
    if len(parts) != 2 or parts[0] not in dirs:
        raise ValueError(f"series line {entry!r}: want '<tag> <file>' with tag in {sorted(dirs)}")
    p = os.path.join(dirs[parts[0]], parts[1])
    if not os.path.isfile(p):
        raise ValueError(f"missing patch {p}")
    return parts[0] + ":" + parts[1], os.path.abspath(p)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--toolkit", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--files", required=True)
    ap.add_argument("--series", required=True)
    ap.add_argument("--dir", action="append", default=[], help="tag=patch folder")
    ap.add_argument("--probe")
    ap.add_argument("--compare")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    try:
        dirs = dict(d.split("=", 1) for d in a.dir)
        files = read_list(a.files)
        series = [resolve(e, dirs) for e in read_list(a.series)]
        probes = [resolve(e, dirs) for e in read_list(a.probe)] if a.probe else []
    except (OSError, ValueError) as e:
        print(f"pin_series: {e}", file=sys.stderr)
        return 2
    root = tempfile.mkdtemp(prefix="pin-series-")
    tree = os.path.join(root, "tree")
    rc = 0
    try:
        for f in files:
            os.makedirs(os.path.join(tree, os.path.dirname(f)), exist_ok=True)
            r = subprocess.run(["git", "-C", a.toolkit, "show", f"{a.commit}:{f}"], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
            if r.returncode != 0:
                if not any(creates(path, f) for _, path in series):
                    print(f"pin_series: {f} not in {a.commit}, and no patch of the series creates it", file=sys.stderr)
                    return 2
                continue  # a patch of the series creates it (ppu_setjmp.h, patch 1116)
            with open(os.path.join(tree, f), "wb") as fh:
                fh.write(r.stdout)
        subprocess.run(["git", "init", "-q", "."], cwd=tree, check=True)
        for name, path in series:
            if not touches(path, files):
                print(f"{name}\tno lifter file")
                continue
            ok, msg = git_apply(tree, path, files)
            print(f"{name}\t{'applied' if ok else 'FAILED ' + ' '.join(msg)}")
            if not ok:
                print(f"PIN-SERIES FAIL {name}: does not apply after the patches above")
                return 1
        for name, path in probes:
            if not touches(path, files):
                print(f"probe {name}\tno lifter file")
                continue
            if git_apply(tree, path, files, ["--check", "-R"])[0]:
                state = "already-in"
            elif git_apply(tree, path, files, ["--check"])[0]:
                state = "applies"
            else:
                state = "conflicts"
            print(f"probe {name}\t{state}")
        for f in files:
            if not os.path.isfile(os.path.join(tree, f)):
                print(f"PIN-SERIES FAIL {f}: no patch of the series created it")
                return 1
            line = f"{sha(os.path.join(tree, f))}  {f}"
            if a.compare:
                other = os.path.join(a.compare, f)
                same = os.path.isfile(other) and sha(other) == sha(os.path.join(tree, f))
                line += "\tsame" if same else "\tDIFFERS"
                rc = rc or (0 if same else 1)
            print(line)
        if a.out:
            if os.path.exists(a.out) and os.listdir(a.out):
                print(f"pin_series: --out {a.out} is not empty", file=sys.stderr)
                return 2
            for f in files:
                os.makedirs(os.path.join(a.out, os.path.dirname(f)), exist_ok=True)
                shutil.copy2(os.path.join(tree, f), os.path.join(a.out, f))
        n = sum(1 for _, p in series if touches(p, files))
        print(f"PIN-SERIES OK {n} patches" + ("" if rc == 0 else " (a --compare file DIFFERS)"))
        return rc
    finally:
        shutil.rmtree(root)


if __name__ == "__main__":
    sys.exit(main())
