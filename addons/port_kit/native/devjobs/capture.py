#!/usr/bin/env python3
"""Collect job I/O records from replay runs, gate the native bodies on each, and shrink every record that fails.

    capture.py collect OUT RUN_DIR...                    gather records into OUT/records/<unit>/
    capture.py gate OUT --devjobs BIN [--unit UNIT]... [--no-shrink] [--max-tries N]
    capture.py run OUT --devjobs BIN RUN_DIR... [gate options]       collect, then gate

Developer-only. A replay run of a port's developer build writes one PKJREC01 record per job call it captures
(pk_capture.h: pkdev::capture_job), with the body it runs today as the reference.

collect  finds every *.pkjr under the run folders and copies it to OUT/records/<unit>/<sha256 prefix>.pkjr, so
         identical calls from several runs are kept once. A file that isn't a PKJREC01 record stops the run (exit 2)
         and nothing more is copied.
gate     runs `BIN gate <unit> OUT/records/<unit> --result-dir OUT/results` per unit (BIN is the title's devjobs
         tool, with its native bodies) and reads one verdict per record: EXACT, DIFF or ERROR with its detail. Each
         record that fails is then shrunk (unless --no-shrink) into OUT/shrunk/<unit>/.
         The result goes to OUT/capture.json ("loom.capture-gate/1").

Shrinking keeps the failure exactly as it was: the same verdict and the same first difference or error. It removes
what the failure doesn't need:
  1. whole blobs other than outputs: meta notes, in.consts, whole in.mem segments;
  2. in.mem bytes, by halving: a range whose removal keeps the failure goes; otherwise its halves are tried, down
     to single bytes.
A body that reads a removed byte gets a miss, which is another failure, so every byte it reads stays. Inputs are
only removed, never changed: the reference outputs were made from these input values and must still apply to
them. The result is the smallest record on which the native body still fails the same way, with a
meta.shrunk_from note. --max-tries (default 4000) caps the gate runs per record; a capped shrink is still written,
and is still a failing record.

Prints "FAIL <unit> <record> <verdict> <detail>" and "SHRUNK ..." lines, then "CAPTURE PASS records=N units=U" or
"CAPTURE FAIL records=N exact=E failing=F shrunk=S". Exit 0 when every record passes, 1 when any fails, 2 for bad
usage, a bad record or a devjobs tool that can't be run. Records of a real run hold game bytes: keep OUT in the
port's ignored local/ folder.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pkjr  # noqa: E402

SCHEMA = "loom.capture-gate/1"
LINE = re.compile(r"^R (.*) (EXACT|DIFF|ERROR)(?: (.*))?$")


class UsageError(Exception):
    pass


def safe(unit):
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in unit)


# --- collect --------------------------------------------------------------------------------------------------------

def collect(out, runs):
    """Copy every record under the run folders into out/records/<unit>/. Returns (found, new)."""
    files = []
    for run in runs:
        if not os.path.isdir(run):
            raise UsageError(f"{run}: not a folder")
        for base, dirs, names in os.walk(run):
            dirs.sort()
            files += [os.path.join(base, n) for n in sorted(names) if n.endswith(".pkjr")]
    plan = []
    for path in files:
        try:
            record = pkjr.read(path)
            with open(path, "rb") as f:
                data = f.read()
        except (OSError, ValueError, struct.error) as error:
            raise UsageError(f"{path}: not a PKJREC01 record ({error})") from None
        plan.append((record.unit, hashlib.sha256(data).hexdigest()[:16], data))
    new = 0
    for unit, digest, data in plan:
        folder = os.path.join(out, "records", safe(unit))
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, digest + ".pkjr")
        if not os.path.exists(target):
            with open(target + ".tmp", "wb") as f:
                f.write(data)
            os.replace(target + ".tmp", target)
            new += 1
    return len(files), new


# --- gate -----------------------------------------------------------------------------------------------------------

def run_gate(devjobs, unit, paths, result_dir=None):
    """{path: (verdict, detail)} from one devjobs gate run over paths (files or folders)."""
    cmd = [devjobs, "gate", unit, *paths]
    if result_dir:
        cmd += ["--result-dir", result_dir]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as error:
        raise UsageError(f"cannot run {devjobs}: {error}") from None
    if done.returncode not in (0, 1):
        raise UsageError(f"{devjobs} gate {unit} exited {done.returncode}: {(done.stderr or done.stdout).strip()}")
    verdicts = {}
    for line in done.stdout.splitlines():
        m = LINE.match(line)
        if m:
            path = m.group(1)
            detail = (m.group(3) or "").replace(path, "<record>")
            verdicts[path] = (m.group(2), detail)
    return verdicts


def in_bytes(record):
    return sum(len(b[3]) for b in record.blobs if b[0] == "in.mem")


def shrink(record, signature, failing, max_tries=4000):
    """The smallest record (by dropping blobs and in.mem bytes) on which failing(record) still returns `signature`.
    Returns (record, tries, dropped blob names)."""
    tries = 0
    dropped = []

    def keeps(candidate):
        nonlocal tries
        if tries >= max_tries:
            return False
        tries += 1
        return failing(candidate) == signature

    def rebuild(blobs, mem):
        r = pkjr.Record(record.unit)
        r.blobs = [b for b in blobs if b[0] != "in.mem"] + [("in.mem", 0, ea, bytes(data)) for ea, data in mem]
        return r

    blobs = list(record.blobs)
    mem = [(b[2], b[3]) for b in blobs if b[0] == "in.mem"]
    others = [b for b in blobs if b[0] != "in.mem"]
    # 1. whole blobs: notes and constant blobs, then whole memory segments
    for blob in [b for b in others if b[0].startswith("meta.") or (b[0].startswith("in.") and b[0] != "in.params")]:
        trial = [b for b in others if b is not blob]
        if keeps(rebuild(trial, mem)):
            others = trial
            dropped.append(blob[0])
    for seg in list(mem):
        trial = [s for s in mem if s is not seg]
        if keeps(rebuild(others, trial)):
            mem = trial
            dropped.append(f"in.mem@0x{seg[0]:x}")
    # 2. bytes, by halving: (ea, length) ranges of what is still kept
    keep = {}  # ea -> byte
    for ea, data in mem:
        for i, v in enumerate(data):
            keep[ea + i] = v
    pending = [(ea, len(data)) for ea, data in mem]

    def as_segments(addresses):
        out = []
        for a in sorted(addresses):
            if out and out[-1][0] + len(out[-1][1]) == a:
                out[-1][1].append(keep[a])
            else:
                out.append((a, bytearray([keep[a]])))
        return out

    while pending:
        ea, length = pending.pop(0)
        trial = {a: v for a, v in keep.items() if not ea <= a < ea + length}
        if len(trial) == len(keep):
            continue
        saved = keep
        keep = trial
        if keeps(rebuild(others, as_segments(keep))):
            continue
        keep = saved
        if length > 1:
            half = length // 2
            pending += [(ea, half), (ea + half, length - half)]
    return rebuild(others, as_segments(keep)), tries, dropped


def gate(out, devjobs, units=None, do_shrink=True, max_tries=4000):
    records_dir = os.path.join(out, "records")
    if not os.path.isdir(records_dir):
        raise UsageError(f"{records_dir}: nothing collected (run collect first)")
    by_unit = {}
    for folder in sorted(os.listdir(records_dir)):
        path = os.path.join(records_dir, folder)
        files = sorted(os.path.join(path, n) for n in os.listdir(path) if n.endswith(".pkjr"))
        if files:
            unit = pkjr.read(files[0]).unit
            if units and unit not in units:
                continue
            by_unit[unit] = files
    if units:
        missing = [u for u in units if u not in by_unit]
        if missing:
            raise UsageError(f"no records for {', '.join(missing)}")
    results = os.path.join(out, "results")
    os.makedirs(results, exist_ok=True)
    report = {"schema": SCHEMA, "units": {}, "records": []}
    lines = []
    work = os.path.join(out, "shrink-work")
    for unit, files in by_unit.items():
        verdicts = run_gate(devjobs, unit, [os.path.join(records_dir, safe(unit))], results)
        counts = {"records": len(files), "exact": 0, "failing": 0}
        for path in files:
            verdict, detail = verdicts.get(path, ("ERROR", "no verdict from the gate"))
            entry = {"file": os.path.relpath(path, out), "unit": unit, "verdict": verdict, "detail": detail}
            if verdict == "EXACT":
                counts["exact"] += 1
            else:
                counts["failing"] += 1
                lines.append(f"FAIL {unit} {entry['file']} {verdict} {detail}".rstrip())
                if do_shrink:
                    entry["shrunk"] = shrink_one(devjobs, unit, path, (verdict, detail), out, work, max_tries)
                    s = entry["shrunk"]
                    lines.append(f"SHRUNK {entry['file']} -> {s['file']}: in.mem {s['in_bytes'][0]} -> "
                                 f"{s['in_bytes'][1]} bytes, blobs {s['blobs'][0]} -> {s['blobs'][1]}, "
                                 f"{s['tries']} tries" + (" (capped)" if s["capped"] else ""))
            report["records"].append(entry)
        report["units"][unit] = counts
    if os.path.isdir(work):
        shutil.rmtree(work)
    with open(os.path.join(out, "capture.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    total = len(report["records"])
    failing = sum(u["failing"] for u in report["units"].values())
    exact = total - failing
    if not total:
        lines.append("CAPTURE FAIL records=0 (no records: nothing proven)")
        return lines, 1
    if failing:
        shrunk = sum(1 for r in report["records"] if "shrunk" in r)
        lines.append(f"CAPTURE FAIL records={total} exact={exact} failing={failing} shrunk={shrunk}")
        return lines, 1
    lines.append(f"CAPTURE PASS records={total} units={len(by_unit)}")
    return lines, 0


def shrink_one(devjobs, unit, path, signature, out, work, max_tries):
    os.makedirs(work, exist_ok=True)
    candidate = os.path.join(work, "candidate.pkjr")

    def failing(record):
        record.write(candidate)
        return run_gate(devjobs, unit, [candidate]).get(candidate, ("ERROR", "no verdict from the gate"))

    original = pkjr.read(path)
    small, tries, dropped = shrink(original, signature, failing, max_tries)
    blobs_after = len(small.blobs)
    small.meta("shrunk_from", os.path.basename(path))
    folder = os.path.join(out, "shrunk", safe(unit))
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, os.path.basename(path))
    small.write(target)
    kept = failing(pkjr.read(target)) == signature
    if not kept:
        raise UsageError(f"{target}: the shrunk record no longer fails the same way")
    return {"file": os.path.relpath(target, out), "in_bytes": [in_bytes(original), in_bytes(small)],
            "blobs": [len(original.blobs), blobs_after], "dropped": dropped, "tries": tries,
            "capped": tries >= max_tries}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect")
    c.add_argument("out")
    c.add_argument("runs", nargs="+")
    for name in ("gate", "run"):
        p = sub.add_parser(name)
        p.add_argument("out")
        if name == "run":
            p.add_argument("runs", nargs="+")
        p.add_argument("--devjobs", required=True, help="the title's devjobs tool")
        p.add_argument("--unit", action="append", help="gate only this unit (repeatable)")
        p.add_argument("--no-shrink", action="store_true")
        p.add_argument("--max-tries", type=int, default=4000)
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 2 if stop.code else 0
    try:
        if args.command in ("collect", "run"):
            found, new = collect(args.out, args.runs)
            print(f"COLLECT records={found} new={new} into {os.path.join(args.out, 'records')}")
        if args.command == "collect":
            return 0
        if args.max_tries < 1:
            raise UsageError("--max-tries must be 1 or more")
        lines, code = gate(args.out, args.devjobs, args.unit, not args.no_shrink, args.max_tries)
    except UsageError as error:
        print(f"capture: {error}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
