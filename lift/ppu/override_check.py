#!/usr/bin/env python3
"""Stale-override check: every typed override is pinned to the function it replaces, so a different dump or a lifter
change that alters that function fails the build instead of quietly running an override written for other code.

    override_check.py record --table T --elf E --functions F [--lift DIR] [--pins OUT]
    override_check.py check  --table T --elf E --functions F [--lift DIR] [--pins PINS] [--json FILE]
                             [--loom-pinned PINNED.txt] [--require-pinned]

--table is the lifter's --overrides file (rows `ADDR  # why`; `setjmp ADDR [status=OFF]` and `longjmp ADDR` rows are
pinned too, since their status offsets are read from the function's code). --functions is the function list the lift
used, --elf the player's executable, --lift the lift's output folder.

Each pinned row holds, for one address:
  code=SHA-256 of the function's bytes in the executable ([start, end) from --functions) and size=its length: changes
       when the dump differs;
  lift=SHA-256 of the lifted body (`<name>__lifted` for an override, the function itself for setjmp/longjmp rows),
       comments and spacing removed: changes when the lifter emits different code for it.
The pins file (schema loom.override-pins/1) is kept per title, default local/override-pins.txt. It holds addresses and
hashes only, never bytes, names or descriptions, but the hashes come from game code and its lift, so it is never
committed: both modes refuse a pins path that git tracks, or one inside a git work tree that git doesn't ignore (exit
2). Outside a git work tree (a player's machine without a checkout) any path is accepted.

check fails (exit 1) on: a changed code or lift hash, a row whose address starts no listed function, a row with no
pin (record it after writing the override), a pin with no row (remove it), or a row whose lifted body is missing.
Without --lift the lift hashes are not checked, and the output says so. A changed lift hash names the function; compare
the two lifts with lift/diff/lift_diff.py to see what changed, review the override against it, then record again.

Row pins: each row also records the lifter pin it was reviewed against, as the first word of its comment:
`ADDR  # ppu-pin=<id> why` (and `setjmp ADDR ...  # ppu-pin=<id>`), where <id> is pinned.py's lifter pin id
(`pinned.py --print-pin`). check refuses a row whose pin is not the current one (--loom-pinned, default this folder's
PINNED.txt), saying older or newer when the git history of that PINNED.txt tells, unknown otherwise: compare the lifts
with lift/diff, review the override, then set ppu-pin= to the current id. A row with no pin is a warning, and an error
when the table has a `# require-pinned` line or --require-pinned is given.

Prints one line per problem (and one `warning:` line per row without a pin), then OVERRIDES OK <n> or OVERRIDES FAIL
<k> problems. Exit 0, 1, or 2 on usage errors.
Standard library only; every input is only read.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "diff"))
import lift_diff  # noqa: E402
from lift_coverage import load_functions, load_segments  # noqa: E402

# This folder's pinned.py by path: another folder's pinned.py (lift/spu) may come first on a caller's sys.path.
_spec = importlib.util.spec_from_file_location("loom_ppu_pinned", os.path.join(HERE, "pinned.py"))
lifter_pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lifter_pins)

SCHEMA = "loom.override-pins/1"
DEFAULT_PINS = os.path.join("local", "override-pins.txt")
ROW_PIN = re.compile(r"^([a-z]+)-pin=(\S*)$")     # the first word of a row's comment
PIN_ID = re.compile(r"^[0-9a-f]{12}$")
REQUIRE = "require-pinned"
PIN_ROW = re.compile(r"^([0-9A-Fa-f]{8}) +(override|setjmp|longjmp) +code=([0-9a-f]{64}) +size=(\d+)"
                     r"(?: +lift=([0-9a-f]{64}))?$")


class UsageError(Exception):
    pass


def untracked_problem(path, what="the pins hold hashes of game code"):
    """Why a file of game-derived hashes could end up committed, or None. Git missing or no work tree: None."""
    folder = os.path.dirname(os.path.abspath(path))
    while not os.path.isdir(folder):
        folder = os.path.dirname(folder)

    def git(*args):
        try:
            return subprocess.run(["git", "-C", folder] + list(args), capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
    inside = git("rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        return None
    full = os.path.abspath(path)
    tracked = git("ls-files", "--error-unmatch", "--", full)
    if tracked is not None and tracked.returncode == 0:
        return f"{path}: git tracks this file; {what} and must stay untracked (local/)"
    ignored = git("check-ignore", "-q", "--", full)
    if ignored is not None and ignored.returncode != 0:
        return (f"{path}: inside a git work tree and not ignored, so it could be committed; use an ignored folder "
                f"such as local/")
    return None


def read_table(path):
    """{addr: kind} for every row of a lifter --overrides file."""
    rows = {}
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            w = line.split()
            kind, addr = ("override", w[0]) if w[0] not in ("setjmp", "longjmp") else (w[0], w[1] if len(w) > 1 else "")
            try:
                a = int(addr, 16)
            except ValueError:
                raise UsageError(f"{path}:{n}: not an address: {addr!r}") from None
            if a in rows:
                raise UsageError(f"{path}:{n}: 0x{a:08X} listed twice")
            rows[a] = kind
    return rows


def read_row_pins(path, lifter="ppu"):
    """The lifter pins a table's rows record: ({addr: id or None}, {addr: problem}, require), where require is True when
    the table has a `# require-pinned` line. Read after read_table, which checks the rows themselves."""
    pins, bad, require = {}, {}, False
    with open(path, encoding="utf-8") as f:
        for line in f:
            code, _, comment = line.partition("#")
            w = code.split()
            if not w:
                require = require or comment.strip() == REQUIRE
                continue
            addr = int(w[1] if w[0] in ("setjmp", "longjmp") and len(w) > 1 else w[0], 16)
            first = (comment.split() or [""])[0]
            m = ROW_PIN.match(first)
            pins[addr] = None
            if not m:
                continue
            if m.group(1) != lifter:
                bad[addr] = f"has {m.group(1)}-pin=, but the table is checked against lift/{lifter} ({lifter}-pin=)"
            elif not PIN_ID.match(m.group(2)):
                bad[addr] = f"{lifter}-pin={m.group(2)!r} is not a lifter pin id (12 lowercase hex digits)"
            else:
                pins[addr] = m.group(2)
    return pins, bad, require


def lifter_history(*pinned_paths):
    """The current pin id of the first PINNED.txt and the merged git history of all of them (oldest first)."""
    current = lifter_pins.lifter_pin(pinned_paths[0])
    order = []
    for path in dict.fromkeys(os.path.abspath(p) for p in pinned_paths):
        lifter_pins.merge_history(order, lifter_pins.pin_history(path))
    return current, lifter_pins.merge_history(order, [current])


def row_pin_problems(rows, pins, bad, require, current, history, lifter="ppu"):
    """(errors, warnings) for the table's row pins against the current lifter pin."""
    errors, warnings = [], []
    for addr in sorted(rows):
        label = f"0x{addr:08X} {rows[addr]}"
        if addr in bad:
            errors.append(f"{label}: {bad[addr]}")
            continue
        pin = pins.get(addr)
        if pin is None:
            (errors if require else warnings).append(
                f"{label}: has no {lifter}-pin= (the lifter pin it was reviewed against); review it at {current}, "
                f"then set {lifter}-pin={current} as the comment's first word")
            continue
        state = lifter_pins.pin_state(pin, current, history)
        if state != "ok":
            age = {"older": "older", "newer": "newer than this lifter",
                   "unknown": "unknown: not in this lifter's history"}[state]
            errors.append(f"{label}: was reviewed against lifter pin {pin} ({age}), the lifter is now {current}: "
                          f"compare the lifts (lift/diff), review the override, then set {lifter}-pin={current}")
    return errors, warnings


def read_pins(path):
    pins = {}
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    if not lines or lines[0].strip() != f"# {SCHEMA}":
        raise UsageError(f"{path}: not a {SCHEMA} file (first line must be '# {SCHEMA}')")
    for n, line in enumerate(lines[1:], 2):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = PIN_ROW.match(line)
        if not m:
            raise UsageError(f"{path}:{n}: not a pin row")
        pins[int(m.group(1), 16)] = {"kind": m.group(2), "code": m.group(3), "size": int(m.group(4)),
                                     "lift": m.group(5)}
    return pins


def code_bytes(segs, start, end):
    for vaddr, data, _flags in segs:
        if vaddr <= start and end <= vaddr + len(data):
            return data[start - vaddr:end - vaddr]
    return None


def lifted_bodies(lift_dir):
    """{name: normalised body} for every func_* definition in the lift (comments and spacing removed)."""
    try:
        units, _outside, _files = lift_diff.load_tree(lift_dir, ["*.cpp", "*.c", "*.cc"],
                                                      re.compile(lift_diff.DEFAULT_NAME), True)
    except lift_diff.InputError as e:
        raise UsageError(str(e)) from None
    return units


def body_name(units, addr, kind):
    """The lifted body to pin: <prefix>func_ADDR__lifted for an override, <prefix>func_ADDR otherwise."""
    want = re.compile(r"\w*func_%08X%s" % (addr, "__lifted" if kind == "override" else ""), re.I)
    found = [k for k in units if want.fullmatch(k)]
    return found[0] if len(found) == 1 else None


def measure(rows, segs, funcs, units):
    """{addr: measured pin} and a list of problems that make a row unmeasurable."""
    got, problems = {}, []
    for addr, kind in sorted(rows.items()):
        end = funcs.get(addr)
        if end is None:
            problems.append(f"0x{addr:08X} {kind}: not the start of a listed function")
            continue
        data = code_bytes(segs, addr, end)
        if data is None:
            problems.append(f"0x{addr:08X} {kind}: [0x{addr:08X}, 0x{end:08X}) is not inside one loaded segment")
            continue
        pin = {"kind": kind, "code": hashlib.sha256(data).hexdigest(), "size": len(data), "lift": None}
        if units is not None:
            name = body_name(units, addr, kind)
            if name is None:
                what = "func_%08X__lifted" % addr if kind == "override" else "func_%08X" % addr
                problems.append(f"0x{addr:08X} {kind}: no lifted body {what} in the lift (was it lifted with this "
                                f"table as --overrides?)")
                continue
            pin["lift"] = hashlib.sha256("\n".join(units[name]).encode()).hexdigest()
        got[addr] = pin
    return got, problems


def write_pins(path, got):
    lines = [f"# {SCHEMA}",
             "# ADDR kind code=SHA-256 of the function's bytes size=bytes [lift=SHA-256 of its normalised lifted body]",
             "# Written by lift/ppu/override_check.py record; hashes only."]
    for addr, p in sorted(got.items()):
        lines.append(f"{addr:08X} {p['kind']} code={p['code']} size={p['size']}" + (f" lift={p['lift']}" if p["lift"]
                                                                                       else ""))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def compare(rows, pins, got, with_lift):
    problems = []
    for addr in sorted(set(rows) - set(pins)):
        problems.append(f"0x{addr:08X} {rows[addr]}: no pin (record it after reviewing the override)")
    for addr in sorted(set(pins) - set(rows)):
        problems.append(f"0x{addr:08X} {pins[addr]['kind']}: pinned but not in the table (remove the pin)")
    for addr in sorted(set(rows) & set(pins) & set(got)):
        p, g = pins[addr], got[addr]
        if p["kind"] != g["kind"]:
            problems.append(f"0x{addr:08X}: pinned as {p['kind']}, listed as {g['kind']}")
        if (p["code"], p["size"]) != (g["code"], g["size"]):
            problems.append(f"0x{addr:08X} {g['kind']}: CODE CHANGED (size {p['size']} -> {g['size']}): the "
                            f"executable's function differs from the one the override was written for")
        if with_lift:
            if p["lift"] is None:
                problems.append(f"0x{addr:08X} {g['kind']}: the pin has no lift hash (record it with --lift)")
            elif p["lift"] != g["lift"]:
                problems.append(f"0x{addr:08X} {g['kind']}: LIFT CHANGED: the lifter now emits different code for "
                                f"it; compare the two lifts with lift_diff and review the override")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("record", "check"))
    ap.add_argument("--table", required=True, help="the lifter's --overrides file")
    ap.add_argument("--elf", required=True, help="the player's executable (only read)")
    ap.add_argument("--functions", required=True, help="the function list the lift used")
    ap.add_argument("--lift", help="the lift's output folder")
    ap.add_argument("--pins", default=DEFAULT_PINS,
                    help=f"the title's pins file, never committed (default {DEFAULT_PINS}; record writes it)")
    ap.add_argument("--json", help="check: write the result here")
    ap.add_argument("--loom-pinned", default=os.path.join(HERE, "PINNED.txt"),
                    help="check: the lifter's PINNED.txt the row pins are checked against (default: this folder's)")
    ap.add_argument("--require-pinned", action="store_true",
                    help="check: a row without a pin is an error (as a `# require-pinned` line in the table)")
    a = ap.parse_args(argv)
    try:
        why = untracked_problem(a.pins)
        if why:
            raise UsageError(why)
        rows = read_table(a.table)
        segs = load_segments(a.elf)
        funcs = load_functions(a.functions)
        units = lifted_bodies(a.lift) if a.lift else None
        pins = read_pins(a.pins) if a.mode == "check" else None
        if a.mode == "check":
            row_pins, bad_pins, require = read_row_pins(a.table)
            current, history = lifter_history(a.loom_pinned)
    except (OSError, ValueError, UsageError) as e:
        print(f"override_check: {e}", file=sys.stderr)
        return 2
    got, problems = measure(rows, segs, funcs, units)
    if a.mode == "record":
        if problems:
            for p in problems:
                print(p)
            print(f"OVERRIDES FAIL {len(problems)} problems (nothing recorded)")
            return 1
        os.makedirs(os.path.dirname(os.path.abspath(a.pins)), exist_ok=True)
        write_pins(a.pins, got)
        print(f"OVERRIDES recorded {len(got)} pins" + ("" if units is not None else " (code only: no --lift)"))
        return 0
    problems += compare(rows, pins, got, units is not None)
    pin_errors, warnings = row_pin_problems(rows, row_pins, bad_pins, require or a.require_pinned, current, history)
    problems += pin_errors
    for p in problems:
        print(p)
    for w in warnings:
        print(f"warning: {w}")
    if units is None:
        print("note: no --lift, so lift hashes were not checked")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"schema": "loom.override-check/1", "rows": len(rows), "lift_checked": units is not None,
                       "lifter_pin": current, "problems": problems, "warnings": warnings}, f, indent=1)
            f.write("\n")
    print(f"OVERRIDES FAIL {len(problems)} problems" if problems else f"OVERRIDES OK {len(rows)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
