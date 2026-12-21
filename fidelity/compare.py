#!/usr/bin/env python3
"""Compare two sets of matched images region by region and write a pass/fail report.

    python3 fidelity/compare.py SPEC.json [--out DIR]

The spec is JSON:

    {
      "reference": "path/to/reference/images",   relative to the spec file
      "candidate": "path/to/candidate/images",
      "pairs": [["ref-name.png", "cand-name.png"], ...],   optional; default: every PNG present in both folders
      "channel_threshold": 3,      a pixel counts as changed when any RGB channel differs by more than this
      "regions": [
        {"name": "whole", "rect": [x, y, w, h],          optional, default the whole image
         "mask": "mask.png",                            optional, relative to the spec; non-black pixels count
         "max_changed_fraction": 0.01,                  optional pass limits
         "max_mean_luma": 0.02}
      ]
    }

A region fails when its changed fraction or mean luminance difference is above a limit; the exact values are
compared (one changed pixel fails a zero limit at any size) and report.json keeps them unrounded.
Luminance uses Rec. 709 weights on the stored 0-255 values scaled to 0-1, without linearising. Alpha is ignored.
Output: report.json and report.md in --out (default: next to the spec). Exit status 0 when every pair passes,
1 when any region fails its limits, 2 on bad input (missing images, size mismatch, invalid spec).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import png  # noqa: E402

WEIGHTS = (0.2126, 0.7152, 0.0722)


class SpecError(ValueError):
    pass


def load_spec(path):
    try:
        with open(path) as stream:
            spec = json.load(stream)
    except (OSError, json.JSONDecodeError) as error:
        raise SpecError(f"cannot read spec: {error}") from None
    if not isinstance(spec, dict) or not all(isinstance(spec.get(k), str) for k in ("reference", "candidate")):
        raise SpecError("spec needs reference and candidate folders")
    base = os.path.dirname(os.path.abspath(path))
    spec["reference"] = os.path.join(base, spec["reference"])
    spec["candidate"] = os.path.join(base, spec["candidate"])
    threshold = spec.setdefault("channel_threshold", 3)
    if not isinstance(threshold, int) or not 0 <= threshold <= 255:
        raise SpecError("channel_threshold must be an integer from 0 to 255")
    regions = spec.setdefault("regions", [{"name": "whole"}])
    if not isinstance(regions, list) or not regions:
        raise SpecError("regions must be a non-empty list")
    names = set()
    for region in regions:
        if not isinstance(region, dict) or not isinstance(region.get("name"), str) or region["name"] in names:
            raise SpecError("every region needs a unique name")
        names.add(region["name"])
        rect = region.get("rect")
        if rect is not None and (not isinstance(rect, list) or len(rect) != 4
                                 or not all(isinstance(v, int) for v in rect) or rect[2] <= 0 or rect[3] <= 0
                                 or rect[0] < 0 or rect[1] < 0):
            raise SpecError(f"region {region['name']}: rect must be [x, y, w, h] with w, h > 0")
        if "mask" in region:
            region["mask"] = os.path.join(base, region["mask"])
    pairs = spec.get("pairs")
    if pairs is None:
        listing = lambda folder: {n for n in os.listdir(folder) if n.lower().endswith(".png")}  # noqa: E731
        try:
            common = listing(spec["reference"]) & listing(spec["candidate"])
        except OSError as error:
            raise SpecError(f"cannot list images: {error}") from None
        if not common:
            raise SpecError("no image names are present in both folders")
        spec["pairs"] = [[n, n] for n in sorted(common)]
    elif (not isinstance(pairs, list) or not pairs
          or not all(isinstance(p, list) and len(p) == 2 and all(isinstance(n, str) for n in p) for p in pairs)):
        raise SpecError("pairs must be a non-empty list of [reference, candidate] names")
    return spec


def region_rows(region, width, height):
    """Yield (y, columns) for each row of the region's rectangle, columns being those its mask selects."""
    x0, y0, w, h = region.get("rect") or [0, 0, width, height]
    if x0 + w > width or y0 + h > height:
        raise SpecError(f"region {region['name']} lies outside the {width}x{height} image")
    mask = None
    if "mask" in region:
        try:
            mask = png.read(region["mask"])
        except (OSError, png.PngError) as error:
            raise SpecError(f"region {region['name']}: mask: {error}") from None
        if (mask.width, mask.height) != (width, height):
            raise SpecError(f"region {region['name']}: mask size differs from the images")
    for y in range(y0, y0 + h):
        if mask is None:
            yield y, range(x0, x0 + w)
        else:
            m, base = mask.rgb, 3 * y * width
            yield y, [x for x in range(x0, x0 + w) if any(m[base + 3 * x:base + 3 * x + 3])]


def measure(ref, cand, region, threshold):
    count = changed = 0
    luma_sum = luma_max = 0.0
    a, b, width = ref.rgb, cand.rgb, ref.width
    for y, columns in region_rows(region, width, ref.height):
        if not columns:
            continue
        count += len(columns)
        lo, hi = 3 * (y * width + columns[0]), 3 * (y * width + columns[-1] + 1)
        if a[lo:hi] == b[lo:hi]:
            continue  # identical pixels add nothing to the changed count or the luminance sums
        for x in columns:
            j = 3 * (y * width + x)
            d = (abs(a[j] - b[j]), abs(a[j + 1] - b[j + 1]), abs(a[j + 2] - b[j + 2]))
            if max(d) > threshold:
                changed += 1
            luma = abs(sum(w * (a[j + k] - b[j + k]) for k, w in enumerate(WEIGHTS))) / 255
            luma_sum += luma
            luma_max = max(luma_max, luma)
    if not count:
        raise SpecError(f"region {region['name']} selects no pixels")
    # The limits are checked against the exact values; rounding would turn one pixel in a 1080p frame into zero.
    fraction, mean = changed / count, luma_sum / count
    result = {"pixels": count, "changed": changed, "changed_fraction": fraction, "mean_luma": mean,
              "max_luma": luma_max}
    failures = []
    if "max_changed_fraction" in region and fraction > region["max_changed_fraction"]:
        failures.append(f"changed fraction {fraction:.6g} ({changed} of {count}) > {region['max_changed_fraction']}")
    if "max_mean_luma" in region and mean > region["max_mean_luma"]:
        failures.append(f"mean luminance difference {mean:.6g} > {region['max_mean_luma']}")
    result["pass"] = not failures
    result["failures"] = failures
    return result


def compare(spec):
    report = {"channel_threshold": spec["channel_threshold"], "pairs": []}
    for ref_name, cand_name in spec["pairs"]:
        try:
            ref = png.read(os.path.join(spec["reference"], ref_name))
            cand = png.read(os.path.join(spec["candidate"], cand_name))
        except (OSError, png.PngError) as error:
            raise SpecError(f"pair {ref_name} / {cand_name}: {error}") from None
        if (ref.width, ref.height) != (cand.width, cand.height):
            raise SpecError(f"pair {ref_name} / {cand_name}: sizes differ "
                            f"({ref.width}x{ref.height} vs {cand.width}x{cand.height})")
        regions = {r["name"]: measure(ref, cand, r, spec["channel_threshold"]) for r in spec["regions"]}
        report["pairs"].append({"reference": ref_name, "candidate": cand_name, "size": [ref.width, ref.height],
                                "regions": regions, "pass": all(r["pass"] for r in regions.values())})
    report["pass"] = all(p["pass"] for p in report["pairs"])
    return report


def markdown(report):
    lines = ["# Fidelity comparison", "",
             f"Result: **{'pass' if report['pass'] else 'FAIL'}** "
             f"({sum(p['pass'] for p in report['pairs'])} of {len(report['pairs'])} pairs pass, "
             f"channel threshold {report['channel_threshold']})", "",
             "| Reference | Candidate | Region | Changed | Mean luma | Max luma | Result |",
             "|---|---|---|---:|---:|---:|---|"]
    for pair in report["pairs"]:
        for name, r in pair["regions"].items():
            verdict = "pass" if r["pass"] else "FAIL: " + "; ".join(r["failures"])
            lines.append(f"| {pair['reference']} | {pair['candidate']} | {name} | {r['changed']} / {r['pixels']} "
                         f"| {r['mean_luma']:.4g} | {r['max_luma']:.4g} | {verdict} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("spec")
    parser.add_argument("--out", help="folder for report.json and report.md (default: the spec's folder)")
    args = parser.parse_args(argv)
    try:
        report = compare(load_spec(args.spec))
    except SpecError as error:
        print(f"compare: {error}", file=sys.stderr)
        return 2
    out = args.out or os.path.dirname(os.path.abspath(args.spec))
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "report.json"), "w") as stream:
        json.dump(report, stream, indent=1)
        stream.write("\n")
    with open(os.path.join(out, "report.md"), "w") as stream:
        stream.write(markdown(report))
    print(f"{'pass' if report['pass'] else 'FAIL'}: {sum(p['pass'] for p in report['pairs'])} of "
          f"{len(report['pairs'])} pairs, report in {out}")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
