#!/usr/bin/env python3
"""The job status table: every job key in a title's SPU layout, what the port registered for it, and its gate result.

    job_status.py --layout spu-layout.json --manifest local/jobs/manifest.json
                  [--results local/devjobs/results] [--allow jobs-allow.json] [--milestone M3]
                  [--require-all] [--json local/jobs/status.json] [--quiet] [--titles lift/spu/titles.json]

Inputs:
  --layout    the title's "loom.spu-carve/1" layout. Its `pm` and `images` rows are the keys (local ids). Two kinds
              are known keys but never required jobs: the policy module (`pm` rows) and an SPU ELF that only wraps a
              job (its VA is a `job_wrapped` row's VA less scan.wrapper.payload_off; the payload is the job). They are
              listed only when something is registered for them, and --require-all doesn't ask for them. A plain SPU
              ELF is a job, since a SPURS task can have a native body. The title tag from titles.json makes the full
              key, tag << 24 | id, printed tt:llllll.
  --manifest  the registry as the port registered it, "loom.job-manifest/1", written by pk_jobs_write_manifest (or
              `devjobs manifest FILE`) after pk_jobs_freeze. Its `abi` must be this Loom's job ABI
              (PK_JOB_ABI_VERSION in addons/port_kit/native/spurs/pk_job.h) and `frozen` must be true; otherwise the
              run fails and no native job counts as gated.
  --results   a folder of gate results, "loom.gate-result/1", written by `devjobs gate ... --result-dir DIR`
              (searched recursively). A gate is one run: a plain result and both controls with the same `build`
              (the SHA-256 of the executable holding the compiled body) and `records_digest` (the record set's
              identity). Per key, the newest result (by `utc`) names the run, and only results with its identities
              count; results from another build or record set are stale and never fill in a missing control.
  --allow     the title's tracked allow file, "loom.jobs-allow/1": the placeholders the title still allows, each with
              its key, kind (stopgap, null_zero or null), reason and the milestone it must be gone by (`until`, M<n>).

Kinds: native, stopgap, null_zero and null come from the body's flags. A body with none of them, or with native and a
placeholder flag together, is a problem: every registered body says what it is.

The run fails (exit 1, "JOBS FAIL") when:
  - a registered key is not in the layout (a wrong tag, or a job the layout doesn't know);
  - a placeholder (stopgap, null_zero or null) is registered without an allow entry of the same kind
    ("unexpected stopgap");
  - an allow entry no longer matches: its key is not in the layout, or the job is not registered as that kind;
  - with --milestone M<n>: an allow entry's `until` is M<n> or earlier (after M3, KZ3's allow file must be empty);
  - the manifest's ABI is not this Loom's, or it was written before the registry was frozen;
  - with --results: a native body has no passing gate. A gate passes when its plain run and both must-fail controls
    (flip and noop) of one run passed. Without --results, gates are not checked.
    Gate states: pass; fail (a result of the run failed); partial (a control was never run); stale (a control, or the
    plain run, exists only for another build or record set); unbound (the newest result carries no identities: a
    result from an older devjobs, or one that could not read its executable); ambiguous (the newest results, at the
    same second, come from more than one run); none. The problem line gives the reason;
  - with --require-all: a layout key has no registered body at all (a "missing native job").
Bad input files exit 2. Only key numbers, job names and counts are read or written, never game data; keep --json
output in the port's ignored local/ folder all the same.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PK_JOB_H = os.path.join(HERE, "..", "..", "addons", "port_kit", "native", "spurs", "pk_job.h")
CONTROLS = ("plain", "flip", "noop")
PLACEHOLDERS = ("stopgap", "null_zero", "null")
KINDS = ("native",) + PLACEHOLDERS


class InputError(Exception):
    pass


def key_str(key):
    return f"{key >> 24:02x}:{key & 0xFFFFFF:06x}"


def parse_key(text, where):
    m = re.fullmatch(r"([0-9a-f]{2}):([0-9a-f]{6})", str(text))
    if not m:
        raise InputError(f"{where}: key {text!r} is not tt:llllll (lower-case hex)")
    return int(m.group(1), 16) << 24 | int(m.group(2), 16)


def load_json(path, schema):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise InputError(f"{path}: {e}") from None
    if not isinstance(data, dict) or data.get("schema") != schema:
        raise InputError(f"{path}: not a {schema} file")
    return data


def milestone_number(text, where):
    m = re.fullmatch(r"M(\d+)", str(text))
    if not m:
        raise InputError(f"{where}: milestone {text!r} is not M<number>")
    return int(m.group(1))


def load_layout(path, titles_path):
    layout = load_json(path, "loom.spu-carve/1")
    titles = load_json(titles_path, "loom.titles/1").get("titles", {})
    title = layout.get("title")
    if title not in titles:
        raise InputError(f"{path}: title {title!r} has no tag in {titles_path}")
    tag = titles[title]
    if not isinstance(tag, int) or not 0 <= tag <= 0xFF:
        raise InputError(f"{titles_path}: tag {tag!r} of {title} is not a byte")
    def va(row, what):
        value = row.get("va")
        try:
            return int(value, 0) if isinstance(value, str) else int(value)
        except (TypeError, ValueError):
            raise InputError(f"{path}: {what} has no va") from None
    payload_off = layout.get("scan", {}).get("wrapper", {}).get("payload_off", 0x80)
    payload_off = int(payload_off, 0) if isinstance(payload_off, str) else payload_off
    wrappers = {va(r, f"job_wrapped row {r.get('name')!r}") - payload_off
                for r in layout.get("images", []) if r.get("kind") == "job_wrapped"}
    jobs, not_jobs = {}, set()
    for group in ("pm", "images"):
        for row in layout.get(group, []):
            local = row.get("key")
            if not isinstance(local, int) or not 0 <= local <= 0xFFFFFF:
                raise InputError(f"{path}: {group} row {row.get('name')!r} has no 24-bit key")
            key = tag << 24 | local
            if key in jobs:
                raise InputError(f"{path}: key {key_str(key)} given twice")
            jobs[key] = row.get("name") or f"{group} {local}"
            if group == "pm" or (row.get("kind") == "spu_elf" and va(row, f"row {row.get('name')!r}") in wrappers):
                not_jobs.add(key)                           # the policy module, a wrapper ELF: never required
    return title, jobs, not_jobs


def kind_of(flags):
    marks = [k for k in KINDS if k in flags]
    if len(marks) == 1:
        return marks[0], None
    if not marks:
        return "unmarked", "has none of the flags native, stopgap, null_zero or null"
    return "conflicting", "has conflicting flags " + ", ".join(marks)


def job_abi(header=PK_JOB_H):
    """PK_JOB_ABI_VERSION from pk_job.h: the ABI a manifest must have been written with."""
    try:
        with open(header, encoding="utf-8") as f:
            m = re.search(r"^#define PK_JOB_ABI_VERSION (\d+)u?\b", f.read(), re.M)
    except OSError as e:
        raise InputError(f"{header}: {e}") from None
    if not m:
        raise InputError(f"{header}: no PK_JOB_ABI_VERSION")
    return int(m.group(1))


def manifest_problems(path):
    """Problems with the manifest as a whole: a registry from another job ABI, or one written before the freeze."""
    data = load_json(path, "loom.job-manifest/1")
    problems = []
    abi = job_abi()
    if data.get("abi") != abi or isinstance(data.get("abi"), bool):
        problems.append(f"manifest: job ABI {data.get('abi')!r}, but this Loom's job ABI is {abi} (write it again "
                        "with this Loom's pk_jobs_write_manifest)")
    if data.get("frozen") is not True:
        problems.append("manifest: written before pk_jobs_freeze (frozen is not true), so it may not list every body")
    return problems


def load_manifest(path):
    data = load_json(path, "loom.job-manifest/1")
    out = {}
    for i, job in enumerate(data.get("jobs", [])):
        key = parse_key(job.get("key"), f"{path} job {i}")
        if key in out:
            raise InputError(f"{path}: key {key_str(key)} registered twice")
        out[key] = {"name": job.get("name"), "flags": list(job.get("flags", []))}
    return out


def load_results(folder):
    """{key: [result, ...]}: every whole-job result in the folder, with its control ("plain" when none)."""
    found = {}
    if not os.path.isdir(folder):
        raise InputError(f"{folder}: no such folder")
    for dirpath, _, files in os.walk(folder):
        for name in sorted(files):
            if not name.endswith(".json"):
                continue
            path = os.path.join(dirpath, name)
            r = load_json(path, "loom.gate-result/1")
            if not r.get("key"):
                continue  # an adapter unit, not a whole job
            key = parse_key(r["key"], path)
            control = r.get("control") or "plain"
            if control not in CONTROLS:
                raise InputError(f"{path}: unknown control {control!r}")
            found.setdefault(key, []).append(dict(r, control=control))
    return found


def identity(r):
    """(build, records_digest), or None when the result doesn't carry both."""
    build, records = r.get("build"), r.get("records_digest")
    if not isinstance(build, str) or not build or not isinstance(records, str) or not records:
        return None
    return build, records


def gate_state(results):
    """(state, reason) for one key's results: the newest result names the run; only that run's results count."""
    if not results:
        return "none", None
    newest = max(str(r.get("utc", "")) for r in results)
    ids = {identity(r) for r in results if str(r.get("utc", "")) == newest}
    if None in ids:
        return "unbound", ("the newest result has no build or record-set identity (run the gate and both controls "
                           "again with this Loom's devjobs)")
    if len(ids) > 1:
        return "ambiguous", "the newest results come from more than one run (same second, other identities)"
    run = ids.pop()
    mine = {}
    for r in results:
        if identity(r) == run and str(r.get("utc", "")) >= str(mine.get(r["control"], {}).get("utc", "")):
            mine[r["control"]] = r
    failed = [c for c in CONTROLS if c in mine and not mine[c].get("pass")]
    if failed:
        return "fail", ", ".join(failed) + " failed"
    stale, missing = {}, []
    for c in CONTROLS:
        if c in mine:
            continue
        others = [identity(r) for r in results if r["control"] == c and identity(r) is not None]
        if any(o[1] == run[1] for o in others):
            stale.setdefault("another build of the body", []).append(c)
        elif any(o[0] == run[0] for o in others):
            stale.setdefault("another record set", []).append(c)
        elif others or any(r["control"] == c for r in results):
            stale.setdefault("another build and record set", []).append(c)
        else:
            missing.append(c)
    reasons = [", ".join(cs) + " from " + why for why, cs in stale.items()]
    if missing:
        reasons.append(", ".join(missing) + " not run")
    if stale:
        return "stale", "; ".join(reasons)
    if missing:
        return "partial", "; ".join(reasons)
    return "pass", None


def load_allow(path, title):
    data = load_json(path, "loom.jobs-allow/1")
    if data.get("title") != title:
        raise InputError(f"{path}: title {data.get('title')!r}, but the layout is {title!r}")
    out = {}
    for i, entry in enumerate(data.get("allow", [])):
        where = f"{path} entry {i}"
        key = parse_key(entry.get("key"), where)
        if key in out:
            raise InputError(f"{where}: key {key_str(key)} allowed twice")
        if entry.get("kind") not in PLACEHOLDERS:
            raise InputError(f"{where}: kind {entry.get('kind')!r} is not one of {', '.join(PLACEHOLDERS)}")
        if not str(entry.get("reason", "")).strip():
            raise InputError(f"{where}: no reason")
        milestone_number(entry.get("until"), where)
        out[key] = entry
    return out


def build(args):
    title, layout, not_jobs = load_layout(args.layout, args.titles)
    manifest = load_manifest(args.manifest)
    manifest_bad = manifest_problems(args.manifest)
    results = load_results(args.results) if args.results else None
    allow = load_allow(args.allow, title) if args.allow else {}
    milestone = milestone_number(args.milestone, "--milestone") if args.milestone else None

    problems, rows = list(manifest_bad), []
    for key in sorted(set(layout) | set(manifest)):
        if key in not_jobs and key not in manifest:
            continue
        name = layout.get(key) or manifest.get(key, {}).get("name")
        reg = manifest.get(key)
        kind = "missing"
        if reg:
            kind, bad = kind_of(reg["flags"])
            if bad:
                problems.append(f"{key_str(key)} {name}: {bad}")
        if key not in layout:
            problems.append(f"{key_str(key)} {name}: registered, but not in the layout")
        gate, why = gate_state(results.get(key, [])) if results is not None else ("-", None)
        if results is not None and kind == "native" and gate != "pass":
            problems.append(f"{key_str(key)} {name}: native body without a passing gate (gate {gate}"
                            + (f": {why})" if why else ")"))
        entry = allow.get(key)
        if kind in PLACEHOLDERS and (not entry or entry["kind"] != kind):
            problems.append(f"{key_str(key)} {name}: unexpected {kind} (no allow entry of that kind)")
        if args.require_all and kind == "missing":
            problems.append(f"{key_str(key)} {name}: missing native job (nothing registered)")
        rows.append({"key": key_str(key), "name": name, "kind": kind, "gate": gate, "gate_reason": why,
                     "allowed_until": entry["until"] if entry and entry["kind"] == kind else None})
    for key, entry in sorted(allow.items()):
        where = f"{key_str(key)} allow entry ({entry['kind']}, until {entry['until']})"
        if key not in layout:
            problems.append(f"{where}: the key is not in the layout")
            continue
        reg = manifest.get(key)
        if not reg or kind_of(reg["flags"])[0] != entry["kind"]:
            problems.append(f"{where}: stale, the job is not registered as {entry['kind']}")
        if milestone is not None and milestone_number(entry["until"], where) <= milestone:
            problems.append(f"{where}: expired at {args.milestone}")

    counts = {"layout": len(layout) - len(not_jobs), "not_jobs": len(not_jobs), "registered": len(manifest)}
    for k in KINDS + ("missing", "unmarked", "conflicting"):
        counts[k] = sum(1 for r in rows if r["kind"] == k)
    if results is not None:
        counts["native_gated"] = 0 if manifest_bad else sum(1 for r in rows if r["kind"] == "native" and r["gate"] == "pass")
    counts["problems"] = len(problems)
    return {"schema": "loom.job-status/1", "title": title, "milestone": args.milestone, "counts": counts,
            "rows": rows, "problems": problems}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--layout", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--results")
    ap.add_argument("--allow")
    ap.add_argument("--milestone")
    ap.add_argument("--require-all", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--titles", default=os.path.join(HERE, "titles.json"))
    args = ap.parse_args(argv)
    try:
        status = build(args)
    except InputError as e:
        print(f"job_status: {e}", file=sys.stderr)
        return 2
    if not args.quiet:
        for r in status["rows"]:
            until = f" until {r['allowed_until']}" if r["allowed_until"] else ""
            print(f"{r['key']}  {r['kind']:<11} gate {r['gate']:<7} {r['name']}{until}")
    for p in status["problems"]:
        print(f"PROBLEM {p}")
    c = status["counts"]
    print("JOBS " + status["title"] + " " + " ".join(f"{k}={v}" for k, v in c.items()))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(status, f, indent=1)
            f.write("\n")
    ok = not status["problems"]
    print("JOBS PASS" if ok else "JOBS FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
