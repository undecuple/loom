#!/usr/bin/env python3
"""Rewrite triage: which placeholder jobs to rewrite as native bodies first, by what they cost at run time.

    rewrite_triage.py --status local/jobs/status.json --profile local/jobs/profile.json
                      [--kinds stopgap,null_zero] [--frames FIRST-LAST] [--top N] [--json OUT.json] [--quiet]

Inputs:
  --status   the job status report, "loom.job-status/1", written by job_status.py --json: every job key with its kind
             (native, stopgap, null_zero, null) and allow entry.
  --profile  a job profile, "loom.job-profile/1", written by pk_jobprof_write during a run (read with job_profile.py).

Every job whose kind is in --kinds (default stopgap and null_zero) is ranked by its score:

    score = share x calls per frame

where share is the job's part of all job time in the profile (0 to 1) and calls per frame its calls over the frames
read. A job that is both costly and frequent comes first. Ties go to the longer total time, then the key. A
placeholder that never ran in the profile scores 0 and is listed last, as "not run": the profile didn't exercise it.

Fails (exit 1, "TRIAGE FAIL") when the two files disagree on a key's kind: the profile's registered flags and the
status report must come from the same build. Exit 2: a file that isn't valid, or bad usage. Prints one line per
ranked job and "TRIAGE <title> PASS ...". The files hold key numbers, job names and counts only.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import job_profile  # noqa: E402

SCHEMA = "loom.rewrite-triage/1"
PLACEHOLDERS = ("stopgap", "null_zero", "null")


class InputError(Exception):
    pass


def load_status(path):
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as error:
        raise InputError(f"{path}: {error}") from None
    if not isinstance(data, dict) or data.get("schema") != "loom.job-status/1" or not isinstance(data.get("rows"), list):
        raise InputError(f"{path}: not a loom.job-status/1 report")
    for i, row in enumerate(data["rows"]):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not isinstance(row.get("kind"), str):
            raise InputError(f"{path}: rows[{i}]: expected an object with a key, a name and a kind")
        try:
            job_profile._key(row.get("key"), f"{path}: rows[{i}]")
        except job_profile.InputError as error:
            raise InputError(str(error)) from None
    return data


def triage(status, profile, kinds=("stopgap", "null_zero"), first=None, last=None):
    """The ranked placeholder rows and any kind mismatches between the two files."""
    totals, frames = job_profile.totals(profile, first, last)
    ran = {r["key"]: r for r in totals}
    registered = {j["key"]: job_profile.kind(j.get("flags", [])) for j in profile["jobs"]}
    mismatches = []
    for row in status["rows"]:
        if row["key"] in registered and row["kind"] in job_profile.KINDS and registered[row["key"]] != row["kind"]:
            mismatches.append(f"{row['key']} {row['name']}: {row['kind']} in the status report, "
                              f"{registered[row['key']]} in the profile")
    jobs = []
    for row in status["rows"]:
        if row["kind"] not in kinds:
            continue
        r = ran.get(row["key"])
        entry = {"key": row["key"], "name": row["name"], "kind": row["kind"],
                 "allowed_until": row.get("allowed_until"), "ran": r is not None}
        for field in ("calls", "time_ns", "max_ns", "bytes_in", "bytes_out", "wait_ns", "errors", "frames"):
            entry[field] = r[field] if r else 0
        entry["share"] = r["share"] if r else 0.0
        entry["calls_per_frame"] = r["calls_per_frame"] if r else 0.0
        entry["score"] = entry["share"] * entry["calls_per_frame"]
        jobs.append(entry)
    jobs.sort(key=lambda j: (not j["ran"], -j["score"], -j["time_ns"], j["key"]))
    for i, job in enumerate(jobs, 1):
        job["rank"] = i
    return jobs, frames, mismatches


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--status", required=True, help="loom.job-status/1 (job_status.py --json)")
    parser.add_argument("--profile", required=True, help="loom.job-profile/1 (pk_jobprof_write)")
    parser.add_argument("--kinds", default="stopgap,null_zero",
                        help="comma-separated placeholder kinds to rank (stopgap, null_zero, null)")
    parser.add_argument("--frames", help="FIRST-LAST frame numbers of the profile (either end may be left open)")
    parser.add_argument("--top", type=int, default=0, help="print only the first N (default: all)")
    parser.add_argument("--json", metavar="OUT", help="write the ranking as JSON (loom.rewrite-triage/1)")
    parser.add_argument("--quiet", action="store_true", help="print only problems and the result line")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 2 if stop.code else 0
    try:
        kinds = tuple(k.strip() for k in args.kinds.split(",") if k.strip())
        bad = [k for k in kinds if k not in PLACEHOLDERS]
        if not kinds or bad:
            raise InputError(f"--kinds: {', '.join(bad) or 'none given'}; choose from {', '.join(PLACEHOLDERS)}")
        if args.top < 0:
            raise InputError("--top must be 0 (all) or more")
        first, last = job_profile.parse_frames(args.frames) if args.frames else (None, None)
        status = load_status(args.status)
        profile = job_profile.load(args.profile)
    except (InputError, job_profile.InputError) as error:
        print(f"rewrite_triage: {error}", file=sys.stderr)
        return 2
    jobs, frames, mismatches = triage(status, profile, kinds, first, last)
    title = status.get("title") or "?"
    if not args.quiet:
        print(f"{'rank':>4} {'key':9} {'name':24} {'kind':9} {'score':>9} {'share':>6} {'per frame':>9} "
              f"{'calls':>8} {'time ms':>10} {'until':>5}")
        for job in jobs[:args.top or None]:
            score = f"{job['score']:9.4f}" if job["ran"] else f"{'not run':>9}"
            print(f"{job['rank']:4d} {job['key']} {job['name']:24} {job['kind']:9} {score} "
                  f"{100 * job['share']:5.1f}% {job['calls_per_frame']:9.2f} {job['calls']:8d} "
                  f"{job['time_ns'] / 1e6:10.3f} {job['allowed_until'] or '-':>5}")
    for text in mismatches:
        print(f"PROBLEM kind mismatch: {text}")
    ran = [j for j in jobs if j["ran"]]
    if args.json:
        with open(args.json, "w", encoding="utf-8") as stream:
            json.dump({"schema": SCHEMA, "title": title, "frames": frames, "kinds": list(kinds), "jobs": jobs,
                       "problems": mismatches}, stream, indent=1)
    verdict = "FAIL" if mismatches else "PASS"
    first_job = f" first={ran[0]['key']}" if ran else ""
    print(f"TRIAGE {title} {verdict} placeholders={len(jobs)} ran={len(ran)} not_run={len(jobs) - len(ran)} "
          f"frames={frames}{first_job}" + (f" problems={len(mismatches)}" if mismatches else ""))
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
