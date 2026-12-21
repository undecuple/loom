#!/usr/bin/env python3
"""Summarise a capture/bench.gd result and check it against a frame-time target.

    python3 capture/bench_report.py BENCH.json [BENCH.json ...] [--target-ms 16.7] [--percentile 99]
        [--expect-renderer gl_compatibility] [--expect-size 1920x1080] [--require-focus] [--markdown OUT.md]

For each view it reports the 50th, 95th and 99th percentile (nearest rank) of the frame interval and of the
viewport CPU and GPU render time, the worst frame, the number of frames over the target, and the median draw calls
and primitives. A run passes when every view's chosen percentile of the frame interval is at or under --target-ms,
and the run matches the --expect-* settings. --target-ms 0 reports without a target (for software-renderer CI,
where only the report's shape is tested).

The default target is the ports' performance bar: p99 at or under 16.7 ms at 1080p with the Compatibility
renderer. Give --expect-renderer and --expect-size so a run at another size or renderer can't pass by accident.
--require-focus fails a run with any sampled frame unfocused, and refuses (exit 2) a report whose unfocused_frames
is missing, null, not an integer or more than the sampled frames; without it, older reports are read for timing.

Exit 0 pass, 1 fail, 2 bad input (missing fields, too few samples, inconsistent rows, no valid focus count when
focus is required).
"""
import argparse
import json
import math
import re
import statistics
import sys

COLUMNS = ["interval_us", "cpu_ms", "gpu_ms", "draw_calls", "primitives", "video_bytes"]


class ReportError(ValueError):
    pass


def nearest_rank(values, percent):
    ordered = sorted(values)
    return ordered[max(math.ceil(percent / 100 * len(ordered)) - 1, 0)]


def validate(run):
    for key in ("renderer", "viewport", "samples", "warmup", "views", "columns", "vsync"):
        if key not in run:
            raise ReportError(f"missing field {key}")
    if run["columns"] != COLUMNS:
        raise ReportError("unknown column layout")
    if not isinstance(run["samples"], int) or run["samples"] < 10:
        raise ReportError("fewer than 10 samples per view")
    if not run["views"]:
        raise ReportError("no views")
    for index, rows in enumerate(run["views"]):
        if len(rows) != run["samples"] or any(len(row) != len(COLUMNS) for row in rows):
            raise ReportError(f"view {index}: row count or width does not match the header")
        if min(row[0] for row in rows) <= 0:
            raise ReportError(f"view {index}: a frame interval of zero or less")


def focus_count(run):
    """The report's count of sampled frames without window focus, checked: --require-focus can't pass on a count
    that is missing, null, not an integer or outside 0 to the number of sampled frames."""
    value = run.get("unfocused_frames")
    sampled = run["samples"] * len(run["views"])
    if value is None:
        raise ReportError("--require-focus: the report has no unfocused_frames count (an older or incomplete "
                          "report; it can still be read without --require-focus)")
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= sampled:
        raise ReportError(f"--require-focus: unfocused_frames {value!r} is not an integer from 0 to the "
                          f"{sampled} sampled frames")
    return value


def summarise(run, percentile=99, target_ms=16.7):
    validate(run)
    views = []
    for rows in run["views"]:
        interval = [row[0] / 1000 for row in rows]
        timing = {}
        for name, values in (("interval_ms", interval), ("cpu_ms", [r[1] for r in rows]), ("gpu_ms", [r[2] for r in rows])):
            timing[name] = ({f"p{p}": round(nearest_rank(values, p), 4) for p in (50, 95, 99)}
                            if max(values) > 0 else None)
        chosen = nearest_rank(interval, percentile)
        views.append(dict(timing, chosen=round(chosen, 4), worst_ms=round(max(interval), 4),
                          over_target=sum(t > target_ms for t in interval) if target_ms else None,
                          draw_calls=statistics.median(r[3] for r in rows),
                          primitives=statistics.median(r[4] for r in rows),
                          video_bytes=max(r[5] for r in rows) or None,
                          pass_target=(chosen <= target_ms) if target_ms else True))
    return views


def evaluate(run, args):
    views = summarise(run, args.percentile, args.target_ms)
    problems = []
    if args.expect_renderer and run["renderer"] != args.expect_renderer:
        problems.append(f"renderer {run['renderer']}, expected {args.expect_renderer}")
    if args.expect_size and list(run["viewport"]) != list(args.expect_size):
        problems.append(f"viewport {run['viewport'][0]}x{run['viewport'][1]}, expected "
                        f"{args.expect_size[0]}x{args.expect_size[1]}")
    if run["vsync"]:
        problems.append("vsync was on")
    if args.require_focus:
        unfocused = focus_count(run)
        if unfocused:
            problems.append(f"{unfocused} sampled frames without window focus")
    for index, view in enumerate(views):
        if not view["pass_target"]:
            problems.append(f"view {index}: p{args.percentile:g} {view['chosen']} ms over {args.target_ms} ms")
    return {"label": run.get("label", ""), "renderer": run["renderer"], "adapter": run.get("adapter", ""),
            "viewport": run["viewport"], "views": views, "problems": problems, "pass": not problems}


def markdown(results, args):
    target = f"p{args.percentile:g} <= {args.target_ms} ms" if args.target_ms else "no target (report only)"
    lines = [f"# Frame-time bench ({target})", "",
             "| Run | Renderer | Size | View | Interval p50 / p95 / p99 ms | CPU p50 / p95 / p99 ms "
             "| GPU p50 / p95 / p99 ms | Worst ms | Over target | Draw calls | Primitives | Result |",
             "| --- | --- | --- | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | --- |"]
    for r in results:
        for index, v in enumerate(r["views"]):
            cells = [" / ".join(f"{v[k][p]:.3f}" for p in ("p50", "p95", "p99")) if v[k] else "n/a"
                     for k in ("interval_ms", "cpu_ms", "gpu_ms")]
            over = "n/a" if v["over_target"] is None else v["over_target"]
            lines.append(f"| {r['label']} | {r['renderer']} | {r['viewport'][0]}x{r['viewport'][1]} | {index} | "
                         f"{' | '.join(cells)} | {v['worst_ms']:.3f} | {over} | {v['draw_calls']:g} | "
                         f"{v['primitives']:g} | {'pass' if v['pass_target'] else 'FAIL'} |")
    for r in results:
        for problem in r["problems"]:
            lines.append(f"- FAIL {r['label']}: {problem}")
    lines.append("")
    lines.append(f"Result: {'PASS' if all(r['pass'] for r in results) else 'FAIL'}")
    return "\n".join(lines) + "\n"


def size(text):
    match = re.fullmatch(r"(\d+)x(\d+)", text)
    if not match:
        raise argparse.ArgumentTypeError("use WxH, e.g. 1920x1080")
    return [int(match[1]), int(match[2])]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--target-ms", type=float, default=16.7)
    parser.add_argument("--percentile", type=float, default=99)
    parser.add_argument("--expect-renderer")
    parser.add_argument("--expect-size", type=size)
    parser.add_argument("--require-focus", action="store_true")
    parser.add_argument("--markdown")
    args = parser.parse_args(argv)
    if not 0 < args.percentile <= 100 or args.target_ms < 0:
        print("bench_report: --percentile must be in (0, 100] and --target-ms not negative", file=sys.stderr)
        return 2
    results = []
    for path in args.runs:
        try:
            with open(path, encoding="utf-8") as stream:
                run = json.load(stream)
            results.append(evaluate(run, args))
        except (OSError, json.JSONDecodeError, ReportError, TypeError, KeyError) as error:
            print(f"bench_report: {path}: {error}", file=sys.stderr)
            return 2
    text = markdown(results, args)
    sys.stdout.write(text)
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as stream:
            stream.write(text)
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
