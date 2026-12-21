#!/usr/bin/env python3
"""Real-title check: run a Loom checkout's lift tools on each title's own inputs and compare counts between runs.

    check_titles.py run --config local/titles-check.json --out DIR [--loom CHECKOUT] [--title NAME ...]
    check_titles.py compare A/results.json B/results.json

A change to a lift tool (carve, job status, the lift report, the import list) is checked against synthetic inputs in
its own tests; this tool also runs it on the titles' real inputs, which only the machines holding the player's game
files have. Run it once with main's checkout and once with the branch's (`--loom`), each into its own output folder,
then `compare` the two results.

The config (schema loom.title-check/1) names each title's inputs; every section is optional, and a missing one skips
its step:

    {"schema": "loom.title-check/1", "titles": {"demo": {
      "elf": "/data/demo/EBOOT.ELF",
      "spu": {"layout": "/data/demo/spu-layout.json", "manifest": "/data/demo/jobs-manifest.json",
              "allow": "/data/demo/jobs-allow.json"},
      "lift": {"functions": "...", "recomp_dir": "...", "code_end": "0x...", "toc": "0x...", "baseline": "..."},
      "imports": {"registry": "/data/demo/import-registry.json"}}}}

| Step | Runs | Counts kept |
|---|---|---|
| carve | lift/spu/spu_carve.py carve (elf, spu.layout) | images per kind, const blobs; a digest of the carved bytes |
| jobs | lift/spu/job_status.py --require-all (spu.layout, spu.manifest or an empty one, spu.allow) | its counts |
| lift | lift/ppu/lift_coverage.py --json (elf, lift.*) | its counts and gate failures |
| imports | lift/imports/elf_imports.py, then import_status.py with imports.registry if given | modules, imports and its counts |

Everything a step writes (carved images, logs, reports) goes into OUT/<title>/, and OUT/results.json (schema
loom.title-check-result/1) holds each step's exit code, counts and digest. The output is derived from the game: the
output folder and the config must not be where git would commit them (a tracked or unignored path is refused), and
real titles' output belongs on the storage that already holds their game files. Only counts, exit codes and "same" or
"changed" for the digest are printed; never a path's contents, a hash or game data.

Exit codes: run 0 when every step ran (a step's own failure shows in its exit code and counts), 2 on bad usage;
compare 0 when everything matches, 1 when something differs.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "lift", "ppu"))
from override_check import untracked_problem  # noqa: E402

CONFIG = "loom.title-check/1"
RESULT = "loom.title-check-result/1"
EMPTY_MANIFEST = {"schema": "loom.job-manifest/1", "abi": 1, "frozen": True, "jobs": []}


class Usage(Exception):
    pass


def load(path, schema):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise Usage(f"{path}: {e}")
    if not isinstance(doc, dict) or doc.get("schema") != schema:
        raise Usage(f"{path}: schema must be {schema}")
    return doc


def tool(loom, *parts):
    path = os.path.join(loom, *parts)
    if not os.path.isfile(path):
        raise Usage(f"{loom} has no {'/'.join(parts)}")
    return [sys.executable, "-I", path]


def call(argv, log):
    with open(log, "w", encoding="utf-8") as f:
        return subprocess.run(argv, stdout=f, stderr=subprocess.STDOUT).returncode


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def numbers(d):
    return {k: v for k, v in (d or {}).items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def step_carve(loom, t, out):
    dest = os.path.join(out, "carve")
    rc = call(tool(loom, "lift", "spu", "spu_carve.py") + ["carve", "--layout", t["spu"]["layout"], "--elf", t["elf"],
                                                         "--out", dest], os.path.join(out, "carve.log"))
    index = read_json(os.path.join(dest, "index.json")) or {}
    counts = {}
    for img in index.get("images", []):
        counts[f"images {img['kind']}"] = counts.get(f"images {img['kind']}", 0) + 1
    counts["consts"] = len(index.get("consts", []))
    h = hashlib.sha256()
    for img in sorted(index.get("images", []), key=lambda i: i["key"]):
        h.update(f"{img['key']} {img['sha256']}\n".encode())
    for c in sorted(index.get("consts", []), key=lambda c: c["name"]):
        h.update(f"{c['name']} {c['sha256']}\n".encode())
    return {"rc": rc, "counts": counts, "digest": h.hexdigest() if index else None}


def step_jobs(loom, t, out):
    manifest = t["spu"].get("manifest")
    if not manifest:
        manifest = os.path.join(out, "empty-manifest.json")
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump(EMPTY_MANIFEST, f)
    report = os.path.join(out, "jobs.json")
    argv = tool(loom, "lift", "spu", "job_status.py") + ["--layout", t["spu"]["layout"], "--manifest", manifest,
                                                        "--require-all", "--json", report, "--quiet"]
    if t["spu"].get("allow"):
        argv += ["--allow", t["spu"]["allow"]]
    rc = call(argv, os.path.join(out, "jobs.log"))
    return {"rc": rc, "counts": numbers((read_json(report) or {}).get("counts"))}


def step_lift(loom, t, out):
    lift = t["lift"]
    report = os.path.join(out, "lift.json")
    argv = tool(loom, "lift", "ppu", "lift_coverage.py") + [
        "--elf", t["elf"], "--functions", lift["functions"], "--recomp-dir", lift["recomp_dir"],
        "--code-end", str(lift["code_end"]), "--toc", str(lift["toc"]), "--json", report]
    if lift.get("baseline"):
        argv += ["--baseline", lift["baseline"]]
    rc = call(argv, os.path.join(out, "lift.log"))
    doc = read_json(report) or {}
    counts = numbers(doc.get("counts"))
    if isinstance(doc.get("gate"), dict):
        counts["gate failures"] = len(doc["gate"].get("failures", []))
    return {"rc": rc, "counts": counts}


def step_imports(loom, t, out):
    table = os.path.join(out, "elf-imports.json")
    rc = call(tool(loom, "lift", "imports", "elf_imports.py") + [t["elf"], "--out", table],
              os.path.join(out, "elf-imports.log"))
    doc = read_json(table) or {}
    modules = doc.get("modules", [])
    counts = {"modules": len(modules), "imported functions": len(doc.get("imports", []))}
    registry = (t.get("imports") or {}).get("registry")
    if rc == 0 and registry:
        report = os.path.join(out, "imports.json")
        rc = call(tool(loom, "lift", "imports", "import_status.py") + ["--registry", registry, "--imports", table,
                                                                     "--json", report, "--quiet"],
                  os.path.join(out, "imports.log"))
        counts.update({f"status {k}": v for k, v in numbers((read_json(report) or {}).get("counts")).items()})
    return {"rc": rc, "counts": counts}


STEPS = [("carve", lambda t: t.get("elf") and (t.get("spu") or {}).get("layout"), step_carve),
         ("jobs", lambda t: (t.get("spu") or {}).get("layout"), step_jobs),
         ("lift", lambda t: t.get("elf") and t.get("lift"), step_lift),
         ("imports", lambda t: t.get("elf"), step_imports)]


def summary(counts):
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no counts"


def run(args):
    for path, what in ((args.config, "the config names the game's files"),
                       (args.out, "the output is derived from the game")):
        why = untracked_problem(path, what=what)
        if why:
            raise Usage(why)
    if os.path.exists(args.out) and os.listdir(args.out):
        raise Usage(f"{args.out} must be new or empty")
    config = load(args.config, CONFIG)
    titles = config.get("titles") or {}
    names = args.title or sorted(titles)
    unknown = [n for n in names if n not in titles]
    if unknown:
        raise Usage(f"no title {', '.join(unknown)} in the config")
    loom = os.path.abspath(args.loom)
    rev = subprocess.run(["git", "-C", loom, "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True)
    results = {"schema": RESULT, "loom": rev.stdout.strip() if rev.returncode == 0 else None, "titles": {}}
    for name in names:
        t = titles[name]
        out = os.path.join(args.out, name)
        os.makedirs(out, exist_ok=True)
        results["titles"][name] = {}
        for step, wanted, fn in STEPS:
            if not wanted(t):
                continue
            r = fn(loom, t, out)
            results["titles"][name][step] = r
            digest = "" if "digest" not in r else ", carved bytes recorded" if r["digest"] else ", nothing carved"
            print(f"{name} {step}: exit {r['rc']}; {summary(r['counts'])}{digest}")
    with open(os.path.join(args.out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1, sort_keys=True)
        f.write("\n")
    print(f"TITLES RUN {len(names)} titles with Loom {results['loom'] or '(not a git checkout)'}")
    return 0


def compare(args):
    a, b = load(args.a, RESULT), load(args.b, RESULT)
    diffs, lines = 0, []
    for name in sorted(set(a["titles"]) | set(b["titles"])):
        sa, sb = a["titles"].get(name, {}), b["titles"].get(name, {})
        for step in sorted(set(sa) | set(sb)):
            ra, rb = sa.get(step), sb.get(step)
            if ra is None or rb is None:
                diffs += 1
                lines.append(f"{name} {step}: only in {'B' if ra is None else 'A'}")
                continue
            changes = []
            if ra["rc"] != rb["rc"]:
                changes.append(f"exit {ra['rc']} -> {rb['rc']}")
            for k in sorted(set(ra["counts"]) | set(rb["counts"])):
                va, vb = ra["counts"].get(k, "-"), rb["counts"].get(k, "-")
                if va != vb:
                    changes.append(f"{k} {va} -> {vb}")
            if ra.get("digest") != rb.get("digest"):
                changes.append("carved bytes changed")
            if changes:
                diffs += 1
            lines.append(f"{name} {step}: " + ("; ".join(changes) if changes else "same"))
    for line in lines:
        print(line)
    print(f"TITLES DIFFER in {diffs} steps (A {a.get('loom')}, B {b.get('loom')})" if diffs
          else f"TITLES SAME (A {a.get('loom')}, B {b.get('loom')})")
    return 1 if diffs else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    r = sub.add_parser("run")
    r.add_argument("--config", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--loom", default=ROOT, help="the Loom checkout whose tools run (default: this one)")
    r.add_argument("--title", action="append", default=[])
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    args = ap.parse_args(argv)
    try:
        return run(args) if args.mode == "run" else compare(args)
    except Usage as e:
        print(f"check_titles: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
