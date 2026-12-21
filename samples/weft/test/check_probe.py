#!/usr/bin/env python3
"""Compare Weft's probe report (main.gd --probe) with make_disc.py's reference model.

    python3 samples/weft/test/check_probe.py REPORT

Every lifted function, run inside Godot through the extension, must give what the PowerPC semantics give for every
probe input; the addresses, the function count and the level's pillar count must match too. Exit 0 or 1.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import make_disc  # noqa: E402


def expected():
    funcs = make_disc.program()
    lines = [f"functions={len(funcs)}"]
    addr = make_disc.TEXT_VA
    for i, f in enumerate(funcs):
        lines.append(f"addr {i} {addr:x}")
        addr += 4 * (len(f) + 1)
        for x in make_disc.PROBE_INPUTS:
            lines.append(f"f{i} {x:x} {make_disc.model(f, x):x}")
    n = len(make_disc.pillars()["pillars"])
    lines.append(f"pillars={n} nodes={n}")
    return lines


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    with open(argv[0]) as f:
        got = f.read().splitlines()
    want = expected()
    bad = [(w, g) for w, g in zip(want, got) if w != g]
    if len(got) != len(want) or bad:
        for w, g in bad[:10]:
            print(f"  expected {w!r}, got {g!r}")
        print(f"weft probe: FAIL ({len(bad)} lines differ; {len(got)} lines, expected {len(want)})")
        return 1
    calls = sum(1 for line in want if line[:1] == "f" and line[1:2].isdigit())
    print(f"weft probe: PASS ({calls} lifted calls match the reference model)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
