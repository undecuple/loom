#!/usr/bin/env python3
"""Compare alternating settings in one timed run, with scene and control checks."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, DecimalException
from fractions import Fraction
import re
from statistics import mean, median
import sys

SCHEMA = "loom.ride-blocks/1"
KEY = r"[A-Za-z_][\w.-]*"
FAILED_START = (r"(?i)\b(?:failed[ _-]+(?:to[ _-]+)?(?:start(?:up)?|launch)|"
                r"(?:start(?:up)?|launch)[ :=_-]+(?:fail(?:ed|ure)?|error))\b(?!\s*[=:]\s*(?:0|false)\b)")


class Incomplete(Exception):
    """The run lacks evidence that it started and lasted as scheduled."""


def number(text):
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
        raise ValueError(f"expected a finite number, got {text!r}")
    try:
        value = Decimal(text)
    except DecimalException as error:
        raise ValueError(f"invalid number: {text!r}") from error
    if not value:
        return Fraction(0)
    # Bound exponent expansion before turning the decimal into an exact fraction.
    if abs(value.adjusted()) > 308:
        raise ValueError(f"number out of range: {text!r}")
    return Fraction(value)


def keys(text):
    names = [name.strip() for name in text.split(",")]
    if not all(re.fullmatch(KEY, name) for name in names) or len(set(names)) != len(names):
        raise argparse.ArgumentTypeError("expected distinct comma-separated keys")
    return names


def condition(text):
    name, op, value = text.partition(">=")
    if not op or not re.fullmatch(KEY, name.strip()):
        raise argparse.ArgumentTypeError("expected KEY>=NUMBER")
    return name.strip(), number(value.strip())


@dataclass
class Block:
    start: Fraction
    index: int
    label: str
    rows: list = field(default_factory=list)


def schedule(stream):
    start = None
    end = None
    blocks = []
    for n, line in enumerate(stream, 1):
        parts = line.split()
        if not parts:
            continue
        if end is not None:
            raise ValueError(f"blocks line {n}: unexpected entry after end")
        if start is None and parts[1:] == ["start"]:
            start = number(parts[0])
            continue
        if blocks and parts[1:] == ["end"]:
            end = number(parts[0]) - start
            continue
        if start is None or len(parts) != 4 or parts[1] != "block" or not parts[2].isdecimal():
            raise ValueError(f"blocks line {n}: expected EPOCH start then EPOCH block N LABEL")
        block = Block(number(parts[0]) - start, int(parts[2]), parts[3])
        if block.start < 0 or (blocks and block.start <= blocks[-1].start):
            raise ValueError(f"blocks line {n}: times must increase from the start")
        if blocks and (block.index <= blocks[-1].index or block.label == blocks[-1].label):
            raise ValueError(f"blocks line {n}: numbers must increase and labels must alternate")
        blocks.append(block)
    if len(blocks) < 2:
        raise ValueError("need at least two blocks with different labels")
    if end is None:
        end = blocks[-1].start + (blocks[-1].start - blocks[-2].start)
    if end <= blocks[-1].start:
        raise ValueError("end must follow the last block start")
    return blocks, end


def collect(stream, blocks, end, args):
    starts = [block.start for block in blocks]
    columns = args.measure + args.control + args.scene
    wanted = set(columns) | {"t"} | {key for key, _ in args.where}
    previous = None
    last = None
    for n, line in enumerate(stream, 1):
        if args.failed_start.search(line):
            raise Incomplete(f"failed start on log line {n}")
        if not args.line.search(line):
            continue
        fields = {}
        for token in line.split():
            key, sep, value = token.partition("=")
            if sep and key in wanted:
                if key in fields:
                    raise ValueError(f"log line {n}: duplicate {key}")
                fields[key] = value
        try:
            t = number(fields["t"])
            if t < 0:
                continue
            if previous is None and args.first_within is not None and t > args.first_within:
                raise Incomplete(f"first sample at {display(t)}s exceeds --first-within {display(args.first_within)}s")
            if previous is not None and t <= previous:
                raise ValueError("t must increase within one run")
            previous = t
            if t >= end:
                continue
            last = t
            i = bisect_right(starts, t) - 1
            if i < 0 or t - starts[i] < args.settle:
                continue
            if all(number(fields[key]) >= limit for key, limit in args.where):
                blocks[i].rows.append({key: number(fields[key]) for key in columns})
        except (KeyError, ValueError) as error:
            raise ValueError(f"log line {n}: {error}") from error
    if last is None:
        raise Incomplete("no measured lines before the end")
    # Samples are one second apart. Require a sample in the final second of the final block.
    if last < max(starts[-1], end - 1):
        raise Incomplete(f"log stops at {display(last)}s before last block ends at {display(end)}s")


def averages(rows):
    return {key: mean(row[key] for row in rows) for key in rows[0]}


def display(value):
    # Only round at the point of printing. A repeating mean can land exactly on a threshold.
    return Decimal(value.numerator) / Decimal(value.denominator)


def ratio(value, base):
    return f"{display(value / base):.6f}" if base else "n/a"


def sign(delta):
    return (delta > 0) - (delta < 0)


def paired(blocks, labels, means, columns):
    """Compare every boundary in a consistent direction, even on the return switch."""
    order = {label: i for i, label in enumerate(labels)}
    pairs = defaultdict(list)
    by_block = [averages(block.rows) if block.rows else {} for block in blocks]
    for i, (a, b) in enumerate(zip(blocks, blocks[1:])):
        if not a.rows or not b.rows:
            print(f"PAIR {a.index},{b.index} skipped (empty block)")
            continue
        left, right = by_block[i], by_block[i + 1]
        if order[a.label] > order[b.label]:
            a, b = b, a
            left, right = right, left
        pairs[a.label, b.label].append({k: sign(right[k] - left[k]) for k in columns})
        values = " ".join(f"{k}={ratio(right[k], left[k])}" for k in columns)
        print(f"PAIR {b.index}/{a.index} {b.label}/{a.label} {values}")
    for (a, b), signs in pairs.items():
        for key in columns:
            direction = sign(means[b][key] - means[a][key])
            agree = sum(row[key] == direction for row in signs)
            print(f"AGREE {b}/{a} {key}={agree}/{len(signs)}")


def report(blocks, args):
    groups = {}
    for block in blocks:
        groups.setdefault(block.label, []).extend(block.rows)
    means = {}
    print(SCHEMA)
    for label, rows in groups.items():
        print(f"LABEL {label} count={len(rows)}")
        if rows:
            means[label] = averages(rows)
            for key, avg in means[label].items():
                mid = "" if key in args.scene else f" median={display(median(row[key] for row in rows)):.10g}"
                print(f"  {key} mean={display(avg):.10g}{mid}")

    columns = args.measure + args.control + args.scene
    paired(blocks, groups, means, columns)
    base = next(iter(groups))
    problems = [f"no samples for {label}" for label in groups if label not in means]
    if base in means:
        for key in args.measure + args.control:
            if not means[base][key]:
                problems.append(f"zero baseline for {key}")
    changes = []
    for label in means:
        if label == base or base not in means:
            continue
        ref, cur = means[base], means[label]
        values = " ".join(f"{k}={ratio(cur[k], ref[k])}" for k in columns)
        print(f"RATIO {label}/{base} {values}")
        scene = [k for k in args.scene if abs(cur[k] - ref[k]) > abs(ref[k]) * args.scene_tol]
        moved = [k for k in args.measure + args.control
                 if ref[k] and abs(cur[k] - ref[k]) >= abs(ref[k]) * args.ratio_bar]
        control = [k for k in args.control if k in moved]
        stable = not control and all(ref[k] for k in args.control)
        print(f"SCENE {label}/{base} {'mismatch' if scene else 'ok'}")
        print(f"CONTROL {label}/{base} {'ok' if stable else 'unstable'}")
        if scene:
            problems.append(f"{label} scene mismatch ({', '.join(scene)})")
        if control:
            problems.append(f"{label} control moved ({', '.join(control)})")
        changes.extend(f"{label}/{base} {key}" for key in args.measure if key in moved)

    if problems:
        print("VERDICT no verdict - " + ", ".join(problems))
        print("CHECK FAIL ride_blocks")
        return 1
    print("VERDICT difference - " + ", ".join(changes) if changes else "VERDICT no difference")
    print("CHECK PASS ride_blocks")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", metavar="LOG")
    parser.add_argument("blocks", metavar="BLOCKS")
    parser.add_argument("--line", required=True, metavar="REGEX", help="select sample lines by regex search")
    for name in ("measure", "control", "scene"):
        parser.add_argument("--" + name, required=True, type=keys, metavar="KEYS", help="comma-separated keys")
    parser.add_argument("--where", action="append", type=condition, default=[], metavar="KEY>=NUMBER")
    parser.add_argument("--failed-start", default=FAILED_START, metavar="REGEX", help="failure marker anywhere in LOG")
    parser.add_argument("--first-within", type=number, metavar="S", help="latest allowed first sample time")
    parser.add_argument("--settle", type=number, default="0", help="seconds to skip after each switch")
    parser.add_argument("--ratio-bar", type=number, default="0.05", help="minimum relative change (0.05)")
    parser.add_argument("--scene-tol", type=number, default="0.05", help="maximum relative scene change (0.05)")
    args = parser.parse_args(argv)
    columns = args.measure + args.control + args.scene
    if len(set(columns)) != len(columns):
        parser.error("measure, control and scene keys must be disjoint")
    if args.settle < 0 or args.ratio_bar <= 0 or args.scene_tol < 0:
        parser.error("need --settle >= 0, --ratio-bar > 0 and --scene-tol >= 0")
    if args.first_within is not None and args.first_within < 0:
        parser.error("need --first-within >= 0")
    try:
        args.line = re.compile(args.line)
        args.failed_start = re.compile(args.failed_start)
        with open(args.blocks, encoding="utf-8") as stream:
            blocks, end = schedule(stream)
        with open(args.log, encoding="utf-8") as stream:
            collect(stream, blocks, end, args)
        return report(blocks, args)
    except Incomplete as error:
        print(SCHEMA)
        print(f"VERDICT INCOMPLETE - {error}")
        print("CHECK FAIL ride_blocks")
        return 1
    except (OSError, ValueError, re.error, DecimalException, OverflowError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
