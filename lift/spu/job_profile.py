#!/usr/bin/env python3
"""Read a job profile (schema "loom.job-profile/1", written by pk_jobprof_write) and print the top jobs.

    job_profile.py PROFILE.json [--by time|calls|bytes|wait|max|errors] [--top N] [--frames FIRST-LAST]
                   [--json OUT.json] [--quiet]

The profile holds, per closed frame, one row per job key that ran: calls, time in the body (time_ns), the longest
call (max_ns), bytes read and written through the job's io, atomics, time queued before a worker took it (wait_ns)
and calls that returned an error. This tool sums the rows over the frames (all of them, or --frames FIRST-LAST by
frame number) and ranks the keys, by default by time. Each row also gives calls per frame, mean and longest call,
and the key's share of all job time. Kinds (native, stopgap, null_zero, null) come from the registered flags.

--json writes every key's totals, ranked ("loom.job-profile-totals/1"); lift/spu/rewrite_triage.py and other tools
read profiles through load() and totals() here. Exit 0, or 2 for a file that isn't a valid profile or bad usage.
The profile holds key numbers, job names and counts only; keep it in the port's ignored local/ folder all the same.
"""
import argparse
import json
import re
import sys

SCHEMA = "loom.job-profile/1"
TOTALS_SCHEMA = "loom.job-profile-totals/1"
COUNTERS = ("calls", "time_ns", "max_ns", "bytes_in", "bytes_out", "atomics", "wait_ns", "errors")
KINDS = ("native", "stopgap", "null_zero", "null")
ORDER = {"time": "time_ns", "calls": "calls", "bytes": "bytes", "wait": "wait_ns", "max": "max_ns",
         "errors": "errors"}
KEY = re.compile(r"[0-9a-f]{2}:[0-9a-f]{6}")


class InputError(Exception):
    pass


def _count(value, where):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise InputError(f"{where}: expected a whole number of 0 or more, found {value!r}")
    return value


def _key(value, where):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise InputError(f"{where}: key {value!r} is not tt:llllll (lower-case hex)")
    return value


def validate(data, where="profile"):
    """Check a loaded profile; return it. Raises InputError naming the first problem."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise InputError(f"{where}: not a {SCHEMA} file")
    jobs, frames = data.get("jobs"), data.get("frames")
    if not isinstance(jobs, list) or not isinstance(frames, list):
        raise InputError(f"{where}: needs the lists jobs and frames")
    for i, job in enumerate(jobs):
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            raise InputError(f"{where}: jobs[{i}]: expected an object with a key and a name")
        _key(job.get("key"), f"{where}: jobs[{i}]")
        if not isinstance(job.get("flags", []), list):
            raise InputError(f"{where}: jobs[{i}]: flags is not a list")
    last = 0
    for i, frame in enumerate(frames):
        if not isinstance(frame, dict) or not isinstance(frame.get("jobs"), list):
            raise InputError(f"{where}: frames[{i}]: expected an object with a frame number and jobs")
        number = _count(frame.get("frame"), f"{where}: frames[{i}].frame")
        if number <= last:
            raise InputError(f"{where}: frames[{i}]: frame {number} does not follow frame {last}")
        last = number
        seen = set()
        for j, row in enumerate(frame["jobs"]):
            at = f"{where}: frames[{i}].jobs[{j}]"
            if not isinstance(row, dict):
                raise InputError(f"{at}: expected an object")
            key = _key(row.get("key"), at)
            if key in seen:
                raise InputError(f"{at}: key {key} twice in one frame")
            seen.add(key)
            for name in COUNTERS:
                _count(row.get(name), f"{at}.{name}")
            if row["max_ns"] > row["time_ns"] or (row["calls"] == 0 and row["time_ns"]):
                raise InputError(f"{at}: max_ns or time_ns doesn't fit the calls")
    return data


def load(path):
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as error:
        raise InputError(f"{path}: {error}") from None
    return validate(data, path)


def kind(flags):
    found = [k for k in KINDS if k in flags]
    return "+".join(found) if found else "-"


def parse_frames(text):
    m = re.fullmatch(r"(\d+)?-(\d+)?|(\d+)", text or "")
    if not m:
        raise InputError(f"--frames {text!r}: use FIRST-LAST, FIRST-, -LAST or one frame number")
    if m.group(3):
        return int(m.group(3)), int(m.group(3))
    return (int(m.group(1)) if m.group(1) else None), (int(m.group(2)) if m.group(2) else None)


def totals(profile, first=None, last=None):
    """Every key's counters summed over the frames numbered first..last (inclusive; None = open). Returns
    (rows, frame count): rows are dicts with key, name, image, kind, flags, the counters (max_ns is the longest call
    in any frame), bytes (in + out), frames (how many frames the key ran in) and share (of all time_ns)."""
    names = {job["key"]: job for job in profile["jobs"]}
    rows, count = {}, 0
    for frame in profile["frames"]:
        if (first is not None and frame["frame"] < first) or (last is not None and frame["frame"] > last):
            continue
        count += 1
        for row in frame["jobs"]:
            job = names.get(row["key"], {})
            total = rows.setdefault(row["key"], dict(
                {"key": row["key"], "name": job.get("name", "(not registered)"), "image": job.get("image"),
                 "flags": list(job.get("flags", [])), "kind": kind(job.get("flags", [])), "frames": 0},
                **{c: 0 for c in COUNTERS}))
            total["frames"] += 1
            for name in COUNTERS:
                if name == "max_ns":
                    total[name] = max(total[name], row[name])
                else:
                    total[name] += row[name]
    every = sum(r["time_ns"] for r in rows.values())
    for r in rows.values():
        r["bytes"] = r["bytes_in"] + r["bytes_out"]
        r["share"] = r["time_ns"] / every if every else 0.0
        r["calls_per_frame"] = r["calls"] / count if count else 0.0
        r["mean_ns"] = r["time_ns"] / r["calls"] if r["calls"] else 0.0
    return list(rows.values()), count


def rank(rows, by="time"):
    field = ORDER[by]
    return sorted(rows, key=lambda r: (-r[field], -r["time_ns"], r["key"]))


def table(rows, frames, profile, by, top):
    kept = [f["frame"] for f in profile["frames"]]
    span = f"frames {kept[0]}-{kept[-1]}" if kept else "no frames"
    total = sum(r["time_ns"] for r in rows)
    lines = [f"PROFILE frames={frames} ({span} kept, {profile.get('frames_dropped', 0)} dropped) "
             f"jobs={len(profile['jobs'])} ran={len(rows)} time={total / 1e6:.3f} ms by={by}"]
    if not rows:
        lines.append("no job calls in these frames")
        return "\n".join(lines) + "\n"
    lines.append(f"{'rank':>4} {'key':9} {'name':24} {'kind':9} {'calls':>8} {'per frame':>9} {'time ms':>10} "
                 f"{'share':>6} {'mean us':>9} {'max us':>9} {'in KiB':>9} {'out KiB':>9} {'wait ms':>9} {'errors':>6}")
    for i, r in enumerate(rank(rows, by)[:top], 1):
        lines.append(f"{i:4d} {r['key']} {r['name']:24} {r['kind']:9} {r['calls']:8d} {r['calls_per_frame']:9.2f} "
                     f"{r['time_ns'] / 1e6:10.3f} {100 * r['share']:5.1f}% {r['mean_ns'] / 1e3:9.1f} "
                     f"{r['max_ns'] / 1e3:9.1f} {r['bytes_in'] / 1024:9.1f} {r['bytes_out'] / 1024:9.1f} "
                     f"{r['wait_ns'] / 1e6:9.3f} {r['errors']:6d}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("profile")
    parser.add_argument("--by", choices=sorted(ORDER), default="time")
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--frames", help="FIRST-LAST frame numbers (either end may be left open)")
    parser.add_argument("--json", metavar="OUT", help="write every key's totals, ranked, as JSON")
    parser.add_argument("--quiet", action="store_true", help="print only the PROFILE line")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 2 if stop.code else 0
    try:
        if args.top < 1:
            raise InputError("--top must be 1 or more")
        first, last = parse_frames(args.frames) if args.frames else (None, None)
        profile = load(args.profile)
    except InputError as error:
        print(f"job_profile: {error}", file=sys.stderr)
        return 2
    rows, frames = totals(profile, first, last)
    text = table(rows, frames, profile, args.by, args.top)
    sys.stdout.write(text.splitlines()[0] + "\n" if args.quiet else text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as stream:
            json.dump({"schema": TOTALS_SCHEMA, "frames": frames, "by": args.by, "jobs": rank(rows, args.by)},
                      stream, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
