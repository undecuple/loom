"""Independent checks of `devjobs bench` results for bench_test.sh (standard library only; synthetic data only).

    python3 bench_expect.py stats RESULT.json KEY RECORD_DIR ITERATIONS SCALE
        the job's calls, min, median and p95 equal those computed here from the demo bodies' tick costs
        (demo_jobs.h) and the records' parameter blocks
    python3 bench_expect.py ratio RESULT.json KEY RATIO [BAR|none]
        the job's ratio is RATIO (within 1e-9) and its bar is BAR (none = null)
    python3 bench_expect.py job RESULT.json KEY FIELD VALUE
        one field of a job, compared as JSON text (e.g. pass false, median_ns null)
    python3 bench_expect.py keys RESULT.json KEY...
        the jobs in the result, in this order
    python3 bench_expect.py schema RESULT.json
        the fields of "loom.job-bench/1" in their order, with their types
    python3 bench_expect.py agree RESULT.json RC LAST_LINE
        the verdict line, the exit code and the JSON say the same
    python3 bench_expect.py identity RESULT.json EXE FILE_OR_DIR...
        build is the SHA-256 of EXE; records_digest that of the record files' sorted SHA-256 lines, and each job's
        records_digest that of its own records' lines
    python3 bench_expect.py same A.json B.json
        two results are equal but for utc
Exit 0 when the check holds, 1 with a message when not."""
import glob
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "devjobs"))
import pkjr  # noqa: E402

TOP = [("schema", str), ("name", str), ("clock", str), ("warmup", int), ("iterations", int), ("build", (str, type(None))),
       ("records_digest", str), ("baseline", (str, type(None))), ("bars", (str, type(None))), ("records", int),
       ("skipped", int), ("unreadable", int), ("jobs", list), ("pass", bool), ("verdict", str), ("utc", str)]
JOB = [("key", str), ("name", (str, type(None))), ("records", int), ("records_digest", str), ("exact", int),
       ("diff", int), ("error", int),
       ("calls", int), ("min_ns", (int, type(None))), ("median_ns", (int, type(None))), ("p95_ns", (int, type(None))),
       ("baseline_median_ns", (int, type(None))), ("ratio", (float, int, type(None))),
       ("max_ratio", (float, int, type(None))), ("pass", bool), ("reason", (str, type(None)))]
COST = {1: (1000, 10), 2: (500, 20)}  # demo_jobs.h: base + per-word ticks


def load(path):
    with open(path) as f:
        return json.load(f)


def job(result, key):
    for j in result["jobs"]:
        if j["key"] == key:
            return j
    sys.exit(f"no job {key} in the result")


def sha(path):
    with open(path, "rb") as f:
        return "sha256:" + hashlib.sha256(f.read()).hexdigest()


def stats(args):
    result, key, rec_dir, iterations, scale = load(args[0]), args[1], args[2], int(args[3]), int(args[4])
    base, per = COST[int(key.split(":")[1], 16)]
    samples = []
    for p in sorted(glob.glob(os.path.join(rec_dir, "*.pkjr"))):
        count = struct.unpack(">I", pkjr.read(p).find("in.params")[3][4:8])[0]
        samples += [(base + per * count) * scale] * iterations
    samples.sort()
    n = len(samples)
    want = {"calls": n, "min_ns": samples[0], "median_ns": samples[(n - 1) // 2],
            "p95_ns": samples[-(-95 * n // 100) - 1]}
    j = job(result, key)
    got = {k: j[k] for k in want}
    if got != want:
        sys.exit(f"{key}: {got} != {want}")
    print(f"{key} " + " ".join(f"{k}={v}" for k, v in want.items()))


def ratio(args):
    j = job(load(args[0]), args[1])
    want, bar = float(args[2]), None if len(args) < 4 or args[3] == "none" else float(args[3])
    if j["ratio"] is None or abs(j["ratio"] - want) > 1e-9:
        sys.exit(f"{args[1]}: ratio {j['ratio']} != {want}")
    if (j["max_ratio"] is None) != (bar is None) or (bar is not None and abs(j["max_ratio"] - bar) > 1e-12):
        sys.exit(f"{args[1]}: bar {j['max_ratio']} != {bar}")


def field(args):
    j = job(load(args[0]), args[1])
    if json.dumps(j.get(args[2])) != args[3]:
        sys.exit(f"{args[1]}.{args[2]} = {json.dumps(j.get(args[2]))}, want {args[3]}")


def keys(args):
    got = [j["key"] for j in load(args[0])["jobs"]]
    if got != args[1:]:
        sys.exit(f"jobs {got} != {args[1:]}")


def check_fields(obj, spec, where):
    names = [k for k, _ in spec]
    if list(obj) != names:
        sys.exit(f"{where}: fields {list(obj)} != {names}")
    for k, t in spec:
        types = t if isinstance(t, tuple) else (t,)
        if isinstance(obj[k], bool) and bool not in types:
            sys.exit(f"{where}.{k}: a boolean where {t} is expected")
        if not isinstance(obj[k], types):
            sys.exit(f"{where}.{k}: {type(obj[k]).__name__} is not {t}")


def schema(args):
    r = load(args[0])
    check_fields(r, TOP, "result")
    if r["schema"] != "loom.job-bench/1":
        sys.exit(f"schema {r['schema']}")
    for j in r["jobs"]:
        check_fields(j, JOB, "job " + j.get("key", "?"))
    print(f"{len(TOP)} fields, {len(JOB)} per job, {len(r['jobs'])} jobs")


def agree(args):
    r, rc, line = load(args[0]), int(args[1]), args[2]
    if r["verdict"] != line:
        sys.exit(f"JSON verdict {r['verdict']!r} != printed {line!r}")
    if r["pass"] != (rc == 0) or line.startswith("BENCH PASS ") != (rc == 0) or rc not in (0, 1):
        sys.exit(f"pass={r['pass']} exit={rc} line={line!r} disagree")
    if not (line.startswith("BENCH PASS ") or line.startswith("BENCH FAIL ")):
        sys.exit(f"not a verdict line: {line!r}")


def identity(args):
    r, exe = load(args[0]), args[1]
    files = []
    for a in args[2:]:
        files += sorted(glob.glob(os.path.join(a, "*.pkjr"))) if os.path.isdir(a) else [a]
    lines = sorted(sha(p) for p in files)
    digest = "sha256:" + hashlib.sha256("".join(l + "\n" for l in lines).encode()).hexdigest()
    if (r["build"], r["records_digest"]) != (sha(exe), digest):
        sys.exit(f"{(r['build'], r['records_digest'])} != {(sha(exe), digest)}")
    by_job = {}
    for p in files:
        unit = pkjr.read(p).unit
        if unit.startswith("job:"):
            by_job.setdefault("%02x:%06x" % (int(unit[4:], 0) >> 24, int(unit[4:], 0) & 0xFFFFFF), []).append(sha(p))
    for j in r["jobs"]:
        lines = sorted(by_job.get(j["key"], []))
        want = "sha256:" + hashlib.sha256("".join(l + "\n" for l in lines).encode()).hexdigest()
        if j["records_digest"] != want:
            sys.exit(f"job {j['key']}: records_digest {j['records_digest']} != {want}")


def same(args):
    a, b = load(args[0]), load(args[1])
    a.pop("utc"), b.pop("utc")
    if a != b:
        sys.exit("the two results differ")


def main(argv):
    if not argv:
        sys.exit(__doc__)
    {"stats": stats, "ratio": ratio, "job": field, "keys": keys, "schema": schema, "agree": agree,
     "identity": identity, "same": same}[argv[0]](argv[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
