# fidelity

Compares two sets of matched images region by region and reports pass or fail against per-region limits. The tool
knows nothing about any game or capture source: it reads PNG files and a JSON spec. Python standard library only.

## Use

```sh
python3 fidelity/compare.py path/to/spec.json [--out report-folder]
```

The spec names a `reference` and a `candidate` folder (relative to the spec), optional explicit `pairs`, a
`channel_threshold` (a pixel counts as changed when any RGB channel differs by more than it, default 3) and a list
of `regions`. Each region has a unique `name`, an optional `rect` `[x, y, w, h]`, an optional `mask` PNG (non-black
pixels count) and optional limits `max_changed_fraction` and `max_mean_luma`. The full format is in the docstring of
`compare.py`.

```json
{
  "reference": "reference",
  "candidate": "candidate",
  "channel_threshold": 3,
  "regions": [
    {"name": "target", "rect": [100, 80, 64, 48], "max_mean_luma": 0.02},
    {"name": "control", "rect": [300, 80, 120, 48], "max_changed_fraction": 0}
  ]
}
```

It writes `report.json` and `report.md`. For each pair and region they give the pixel count, the changed pixels,
and the mean and maximum luminance difference, with the failures named. The limits are checked against the exact
fraction and mean, and `report.json` keeps them unrounded, so a zero limit refuses a single changed pixel at any
size (one pixel of a 1920x1080 frame is about 0.00000048; only `report.md` rounds for display). A limit is
inclusive: a fraction equal to `max_changed_fraction` passes. Exit status: 0 when every pair passes,
1 when a region fails a limit, 2 on bad input (unreadable spec or image, size mismatch, region outside the image,
duplicate region names, no pairs).

## Limits

- **PNG input:** 8-bit and non-interlaced only. It accepts greyscale, greyscale with alpha, RGB, RGBA and palette images. Alpha is ignored.
- **Luminance:** Rec. 709 weights on the stored 0-255 values, without linearising. This is a screening measure, not a perceptual metric.
- **Sizes:** both images of a pair must have the same size. The tool doesn't resample, align or crop, so captures must be made at matching resolutions and poses.
- **Speed:** pure Python. On a desktop development machine a whole-frame region of a synthetic 1920x1080 pair took 1.9 s, and three 640x360 regions 0.7 s, decoding included. Rows that are byte-identical in both images are counted without a per-pixel pass, so nearly identical frames
are much quicker. Fine for check lists, not for video.

## Tests

```sh
python3 -m unittest discover -s fidelity
```

The tests build every image they need at run time: flat colours, painted patches, gradients and masks. They
include identical and one-changed-pixel pairs at 1280x720, 1920x1080 and 3840x2160 under zero limits, and a
masked 1080p region with the changed pixel inside and outside the mask. No game
data, captures or extracted assets belong in this folder.
