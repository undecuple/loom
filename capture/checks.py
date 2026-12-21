#!/usr/bin/env python3
"""Image sanity checks for captured frames: not blank, content spread out, known regions where expected.

    python3 capture/checks.py FRAME.png [FRAME.png ...] [--min-colors 8] [--min-stddev 2.0]
        [--grid 4x4 --min-busy 4] [--expect NAME:X,Y,W,H=#RRGGBB[~TOL] ...] [--json report.json]

nonblank:  the frame has at least --min-colors distinct RGB colours and a luminance standard deviation of at least
           --min-stddev (0-255 scale). A black, cleared or single-colour frame fails.
spatial:   with --grid CxR, the frame is cut into C x R cells and a cell is "busy" when it holds more than one colour.
           At least --min-busy cells must be busy, so content drawn into one corner only, or a collapsed viewport,
           fails.
expect:    each --expect names a rectangle whose mean colour must be within TOL (default 8) of #RRGGBB in every
           channel. Use it for things the test scene puts at known places: a clear colour, a marker, a HUD box.

Exit 0 when every frame passes, 1 when any check fails, 2 on bad arguments or an unreadable image.
"""
import argparse
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fidelity"))
import png  # noqa: E402  (fidelity/png.py, standard library only)

EXPECT = re.compile(r"(?P<name>[\w.-]+):(?P<x>\d+),(?P<y>\d+),(?P<w>\d+),(?P<h>\d+)=#(?P<hex>[0-9a-fA-F]{6})(?:~(?P<tol>\d+))?$")


class UsageError(ValueError):
    pass


def parse_expect(text):
    match = EXPECT.match(text)
    if not match:
        raise UsageError(f"--expect {text!r}: use NAME:X,Y,W,H=#RRGGBB[~TOL]")
    g = match.groupdict()
    rect = [int(g[k]) for k in "xywh"]
    if rect[2] < 1 or rect[3] < 1:
        raise UsageError(f"--expect {text!r}: width and height must be at least 1")
    colour = [int(g["hex"][i:i + 2], 16) for i in (0, 2, 4)]
    return {"name": g["name"], "rect": rect, "colour": colour, "tolerance": int(g["tol"] or 8)}


def parse_grid(text):
    match = re.fullmatch(r"(\d+)x(\d+)", text or "")
    if not match or int(match[1]) < 1 or int(match[2]) < 1:
        raise UsageError("--grid must look like 4x4")
    return int(match[1]), int(match[2])


def pixels(image, x0, y0, w, h):
    rgb, stride = image.rgb, image.width * 3
    for y in range(y0, y0 + h):
        row = y * stride
        for x in range(x0, x0 + w):
            i = row + 3 * x
            yield rgb[i], rgb[i + 1], rgb[i + 2]


def nonblank(image, min_colors, min_stddev):
    colours, count, total, square = set(), 0, 0.0, 0.0
    for r, g, b in pixels(image, 0, 0, image.width, image.height):
        if len(colours) <= min_colors:
            colours.add((r, g, b))
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        count += 1
        total += luma
        square += luma * luma
    mean = total / count
    stddev = math.sqrt(max(square / count - mean * mean, 0.0))
    ok = len(colours) >= min_colors and stddev >= min_stddev
    return {"colours": len(colours) if len(colours) <= min_colors else f">{min_colors}",
            "luma_stddev": round(stddev, 3), "pass": ok}


def spatial(image, grid, min_busy):
    cols, rows = grid
    busy = []
    for r in range(rows):
        for c in range(cols):
            x0, x1 = c * image.width // cols, (c + 1) * image.width // cols
            y0, y1 = r * image.height // rows, (r + 1) * image.height // rows
            seen = None
            for p in pixels(image, x0, y0, x1 - x0, y1 - y0):
                if seen is None:
                    seen = p
                elif p != seen:
                    busy.append(f"{c},{r}")
                    break
    return {"grid": f"{cols}x{rows}", "busy_cells": len(busy), "min_busy": min_busy, "busy": busy,
            "pass": len(busy) >= min_busy}


def expect(image, spec):
    x, y, w, h = spec["rect"]
    if x + w > image.width or y + h > image.height:
        return {"name": spec["name"], "rect": spec["rect"], "error": "rectangle outside the frame", "pass": False}
    sums, n = [0, 0, 0], w * h
    for p in pixels(image, x, y, w, h):
        for i in range(3):
            sums[i] += p[i]
    mean = [round(s / n, 2) for s in sums]
    worst = max(abs(m - c) for m, c in zip(mean, spec["colour"]))
    return {"name": spec["name"], "rect": spec["rect"], "expected": "#%02x%02x%02x" % tuple(spec["colour"]),
            "mean": mean, "worst_channel_delta": round(worst, 2), "tolerance": spec["tolerance"],
            "pass": worst <= spec["tolerance"]}


def check(path, args, expects, grid):
    image = png.read(path)
    result = {"frame": path, "size": [image.width, image.height],
              "nonblank": nonblank(image, args.min_colors, args.min_stddev)}
    if grid:
        result["spatial"] = spatial(image, grid, args.min_busy)
    result["expect"] = [expect(image, spec) for spec in expects]
    result["pass"] = (result["nonblank"]["pass"] and result.get("spatial", {"pass": True})["pass"]
                      and all(e["pass"] for e in result["expect"]))
    return result


def text(results):
    lines = []
    for r in results:
        nb = r["nonblank"]
        lines.append(f"{'PASS' if r['pass'] else 'FAIL'} {r['frame']} {r['size'][0]}x{r['size'][1]}")
        lines.append(f"  {'ok  ' if nb['pass'] else 'FAIL'} nonblank: colours {nb['colours']}, luma stddev {nb['luma_stddev']}")
        if "spatial" in r:
            s = r["spatial"]
            lines.append(f"  {'ok  ' if s['pass'] else 'FAIL'} spatial: {s['busy_cells']} busy cells of grid {s['grid']}"
                         f" (need {s['min_busy']})")
        for e in r["expect"]:
            if "error" in e:
                lines.append(f"  FAIL expect {e['name']}: {e['error']}")
            else:
                lines.append(f"  {'ok  ' if e['pass'] else 'FAIL'} expect {e['name']}: mean {e['mean']} vs {e['expected']}"
                             f" (worst channel {e['worst_channel_delta']}, tolerance {e['tolerance']})")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("frames", nargs="+")
    parser.add_argument("--min-colors", type=int, default=8)
    parser.add_argument("--min-stddev", type=float, default=2.0)
    parser.add_argument("--grid")
    parser.add_argument("--min-busy", type=int, default=1)
    parser.add_argument("--expect", action="append", default=[])
    parser.add_argument("--json")
    args = parser.parse_args(argv)
    try:
        grid = parse_grid(args.grid) if args.grid else None
        expects = [parse_expect(e) for e in args.expect]
        if args.min_colors < 1 or args.min_busy < 0 or args.min_stddev < 0:
            raise UsageError("--min-colors must be at least 1, --min-busy and --min-stddev not negative")
        results = [check(path, args, expects, grid) for path in args.frames]
    except (UsageError, png.PngError, OSError) as error:
        print(f"checks: {error}", file=sys.stderr)
        return 2
    print(text(results))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as stream:
            json.dump(results, stream, indent=1)
            stream.write("\n")
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
