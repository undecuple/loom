#!/usr/bin/env python3
"""Rank where a port spends its time by guest function, from a system profiler's samples, and compare two runs.

    hot_funcs.py rank SAMPLES [--frames N] [--hz HZ] [--top 30] [--json FILE]
    hot_funcs.py diff A.json B.json [--top 30] [--max-rise POINTS]

SAMPLES is either `perf script` output (with or without call stacks, e.g. `perf record -F 999 -g` then
`perf script -F comm,tid,time,event,ip,sym,dso`) or collapsed stacks (`frame;frame;leaf COUNT`, one per line, as other
profilers and flame-graph tools write). The lifted functions are named func_XXXXXXXX, so every sample in lifted code
maps to its guest function with no lookup; other samples are counted under their native symbol.

rank lists every function seen, largest share of samples where it is the leaf ("self") first, with "incl", the
share of samples with the function anywhere on the stack, when the samples have stacks (a caller with no self
samples is listed by its incl share). With --frames (the number of
frames the run drew), it adds samples per frame, and with --hz (the sampling rate) milliseconds per frame. --json
writes loom.hot-functions/1.

diff compares two rank results: each function's self share in A and B and the change in points, largest rises
first. With --max-rise it exits 1 when a function's self share rose by more than that many points. Exit 2 on bad
usage. No sample data is kept besides the counts.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from native_map import guest  # noqa: E402

SCHEMA = "loom.hot-functions/1"
STACK_LINE = re.compile(r"^\s+([0-9a-fA-F]+)\s+(.*?)\s+\(([^()]*)\)\s*$")
IP_AFTER_COLON = re.compile(r":\s+([0-9a-fA-F]+)\s+(?=\S)")
SYM_DSO = re.compile(r"^(.+?)\s+\(([^()]*)\)\s*$")
COLLAPSED = re.compile(r"^(\S.*?)\s+(\d+)\s*$")
OFFSET = re.compile(r"\+0x[0-9a-fA-F]+$")


class Usage(Exception):
    pass


def frame_name(sym, dso):
    sym = OFFSET.sub("", sym.strip())
    if sym in ("", "[unknown]"):
        return f"[unknown] ({os.path.basename(dso)})" if dso else "[unknown]"
    return sym


def one_line(text):
    """(symbol, dso) of a one-line perf sample: the ip is the hex token after the last field ending in ':'
    (the time, or the event when it is printed), so the period, also a number, is never taken for it."""
    last = None
    for m in IP_AFTER_COLON.finditer(text):
        if SYM_DSO.match(text[m.end():]):
            last = m
    if last is None:
        return None
    sym, dso = SYM_DSO.match(text[last.end():]).groups()
    return sym, dso


def read_samples(text):
    """[(stack leaf first, weight)] from perf script output or collapsed stacks."""
    lines = text.splitlines()
    if any(l.strip() for l in lines) and all(COLLAPSED.match(l) for l in lines if l.strip()):
        out = []
        for l in lines:
            m = COLLAPSED.match(l)
            if m:
                out.append(([frame_name(f, "") for f in reversed(m.group(1).split(";"))], int(m.group(2))))
        if out:
            return out
    samples, stack = [], None
    for l in lines + [""]:
        if not l.strip():
            if stack:
                samples.append((stack, 1))
            stack = None
            continue
        m = STACK_LINE.match(l)
        if m and stack is not None:
            stack.append(frame_name(m.group(2), m.group(3)))
            continue
        one = None if l.startswith((" ", "\t")) else one_line(l)
        if stack:
            samples.append((stack, 1))
        stack = [frame_name(*one)] if one else []
    return [(s, w) for s, w in samples if s]


def rank(samples, frames=None, hz=None):
    total = sum(w for _, w in samples)
    if not total:
        raise Usage("no samples found")
    self_w, incl_w = {}, {}
    stacks = any(len(s) > 1 for s, _ in samples)
    for stack, w in samples:
        self_w[stack[0]] = self_w.get(stack[0], 0) + w
        for name in set(stack):
            incl_w[name] = incl_w.get(name, 0) + w
    rows = []
    for name in sorted(incl_w, key=lambda n: (-self_w.get(n, 0), -incl_w[n], n)):
        w = self_w.get(name, 0)
        g = guest(name)
        row = {"name": name, "guest": None if g is None else f"0x{g:08X}", "self": w,
               "self_share": round(100.0 * w / total, 3)}
        if stacks:
            row["incl_share"] = round(100.0 * incl_w[name] / total, 3)
        if frames:
            row["per_frame"] = round(w / frames, 3)
            if hz:
                row["ms_per_frame"] = round(1000.0 * w / hz / frames, 3)
        rows.append(row)
    lifted = sum(r["self"] for r in rows if r["guest"])
    return {"schema": SCHEMA, "samples": total, "frames": frames, "hz": hz, "stacks": stacks,
            "lifted_share": round(100.0 * lifted / total, 3), "functions": rows}


def show_rank(doc, top):
    print(f"{'self %':>7} {'incl %':>7} {'/frame':>8} {'ms/frame':>9}  function")
    for r in doc["functions"][:top]:
        label = f"guest {r['guest']}" if r["guest"] else f"{r['name']} (native)"
        print(f"{r['self_share']:7.2f} {r.get('incl_share', 0):7.2f} {r.get('per_frame', 0):8.2f} "
              f"{r.get('ms_per_frame', 0):9.3f}  {label}")
    print(f"HOT {doc['samples']} samples, {len(doc['functions'])} functions, {doc['lifted_share']:.1f}% in lifted "
          f"code" + (f", {doc['frames']} frames" if doc["frames"] else ""))


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise Usage(f"{path}: {e}")
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise Usage(f"{path}: schema must be {SCHEMA}")
    return doc


def diff(a, b, top, max_rise):
    sa = {r["name"]: r["self_share"] for r in a["functions"]}
    sb = {r["name"]: r["self_share"] for r in b["functions"]}
    rows = sorted(((sb.get(n, 0.0) - sa.get(n, 0.0), n) for n in set(sa) | set(sb)), key=lambda t: (-t[0], t[1]))
    print(f"{'A %':>7} {'B %':>7} {'change':>8}  function")
    for change, n in rows[:top]:
        g = guest(n)
        label = f"guest 0x{g:08X}" if g is not None else f"{n} (native)"
        print(f"{sa.get(n, 0.0):7.2f} {sb.get(n, 0.0):7.2f} {change:+8.2f}  {label}")
    risen = [n for change, n in rows if max_rise is not None and change > max_rise]
    if risen:
        print(f"HOT DIFF FAIL {len(risen)} functions rose by more than {max_rise} points")
        return 1
    print(f"HOT DIFF {len(rows)} functions compared" + (f", none rose by more than {max_rise} points"
                                                        if max_rise is not None else ""))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    r = sub.add_parser("rank")
    r.add_argument("samples")
    r.add_argument("--frames", type=int)
    r.add_argument("--hz", type=float)
    r.add_argument("--top", type=int, default=30)
    r.add_argument("--json")
    d = sub.add_parser("diff")
    d.add_argument("a")
    d.add_argument("b")
    d.add_argument("--top", type=int, default=30)
    d.add_argument("--max-rise", type=float)
    a = ap.parse_args(argv)
    try:
        if a.mode == "rank":
            if a.frames is not None and a.frames <= 0 or a.hz is not None and a.hz <= 0:
                raise Usage("--frames and --hz must be positive")
            try:
                with open(a.samples, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError as e:
                raise Usage(str(e))
            doc = rank(read_samples(text), a.frames, a.hz)
            show_rank(doc, a.top)
            if a.json:
                with open(a.json, "w", encoding="utf-8") as f:
                    json.dump(doc, f, indent=1)
                    f.write("\n")
            return 0
        return diff(load(a.a), load(a.b), a.top, a.max_rise)
    except Usage as e:
        print(f"hot_funcs: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
