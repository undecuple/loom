#!/usr/bin/env python3
"""Check a Weft replay stream against the independent model (replay_model.py).

    python3 samples/weft/test/check_replay.py packets FILE    # "tick b0 .. b8" per line, from a pad driver
    python3 samples/weft/test/check_replay.py trace FILE      # "tick function x y state signal", from the replay probe

The stream's shape is checked first: one LF-terminated row per tick, ticks 0..119 in order. A missing, duplicate,
reordered, extra or malformed row is a sequence error, reported before any state is compared, and nothing
resynchronises. Then each row is compared with the model, and the first difference is named: its tick and field,
the expected and observed values, and the last good tick. A packet stream must also hold 1,080 bytes and 71 active
packets, counted from the stream itself. Exit 0 on a match, 1 otherwise.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay_model as rm  # noqa: E402

PACKET_ROW = re.compile(r"\A(0|[1-9][0-9]*)(?: (0|[1-9][0-9]*)){9}\Z")
TRACE_ROW = re.compile(r"\A(0|[1-9][0-9]*) (0|[1-9][0-9]*) [0-9a-f]{16} [0-9a-f]{16} [0-9a-f]{16} [0-9a-f]{4}\Z")


def shape(text, row, width):
    """The rows as lists of fields, or an error naming the first shape or sequence problem."""
    if text and not text.endswith("\n"):
        return None, "malformed: the last row has no LF (truncated)"
    lines = text.split("\n")[:-1] if text else []
    rows = []
    for i, line in enumerate(lines):
        if not row.match(line):
            return None, f"malformed row {i + 1}: {line!r}"
        rows.append(line.split(" "))
    ticks = [int(r[0]) for r in rows]
    for i, t in enumerate(ticks):
        if i >= rm.TICKS:
            return None, f"sequence error: extra row {i + 1} (tick {t}) after tick {rm.TICKS - 1}"
        if t == i:
            continue
        if i and t == ticks[i - 1]:
            return None, f"sequence error: duplicate tick {t} at row {i + 1}"
        if t > i and i not in ticks[i + 1:]:
            return None, f"sequence error: missing tick {i} (row {i + 1} holds tick {t})"
        if t > i:
            return None, f"sequence error: reordered, tick {t} at row {i + 1} before tick {i}"
        return None, f"sequence error: reordered, tick {t} at row {i + 1} after tick {ticks[i - 1]}"
    if len(rows) < rm.TICKS:
        return None, f"sequence error: missing tick {len(rows)} (the stream ends after {len(rows)} rows)"
    if any(len(r) != width for r in rows):
        return None, "malformed: wrong field count"
    return rows, None


def first_difference(rows, want, names, as_text):
    for t, (got, exp) in enumerate(zip(rows, want)):
        for k, name in enumerate(names):
            if as_text(got[k]) != as_text(exp[k]):
                good = f"last good tick {t - 1}" if t else "no good tick before it"
                return f"tick {t} field {name}: expected {exp[k]}, observed {got[k]} ({good})"
    return None


def check_packets(text):
    rows, error = shape(text, PACKET_ROW, 10)
    if error:
        return error
    packets = [tuple(int(v) for v in r[1:]) for r in rows]
    if any(b > 255 for p in packets for b in p):
        return "malformed: a packet byte over 255"
    diff = first_difference(packets, rm.hand_packets(), rm.FIELDS, int)
    if diff:
        return "packet mismatch: " + diff
    count = sum(len(p) for p in packets)
    live = sum(1 for p in packets if p[0] or p[1] or p[2])
    if count != rm.BYTES or live != rm.ACTIVE:
        return f"counts: {count} bytes and {live} active packets, expected {rm.BYTES} and {rm.ACTIVE}"
    return None


def check_trace(text, want=None):
    rows, error = shape(text, TRACE_ROW, 6)
    if error:
        return error
    want = [r.split(" ") for r in (rm.trace() if want is None else want)]
    diff = first_difference(rows, want, rm.TRACE_FIELDS, str)
    return "record mismatch: " + diff if diff else None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in ("packets", "trace"):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    with open(argv[1], newline="") as f:
        text = f.read()
    error = check_packets(text) if argv[0] == "packets" else check_trace(text)
    if error:
        print(f"weft replay {argv[0]}: FAIL: {error}")
        return 1
    if argv[0] == "packets":
        print(f"weft replay packets: PASS ({rm.TICKS} packets, {rm.BYTES} bytes, {rm.ACTIVE} active)")
    else:
        print(f"weft replay trace: PASS ({rm.TICKS} records match the model)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
