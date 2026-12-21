#!/usr/bin/env python3
"""Generate Loom's banner and social-preview art as SVG, then render the PNGs (deterministic).

    nix develop ./nix -c python3 docs/assets/make_art.py docs/assets

The SVGs are written with the standard library only. The PNGs are rendered from them with ImageMagick's librsvg
reader (`magick`, from the nix shell) with dates and other metadata stripped, so a rerun gives identical bytes.
`--svg-only` skips the PNGs.

The motif is original and abstract: a frame loom whose warp threads take a striped weft in plain weave, with the
newest pick trailing out to a shuttle. It is the sibling of Spindle's art: same layout, type and finish, its own
palette and motif.
"""
import os
import shutil
import subprocess
import sys

BG_TOP, BG_BOTTOM = "#0d0b18", "#1a1530"
IRIS, CORAL, SAFFRON, PEARL = "#9a8af8", "#ff7b5c", "#f6c35a", "#ece6ff"
INK, MUTED = "#f3f0fb", "#a69cc2"
FONT = "Inter, 'Helvetica Neue', 'DejaVu Sans', Arial, sans-serif"

WARP = (IRIS, "#b3a6ff")
# Weft colours from the bottom row up: coral ground with saffron and pearl stripes.
STRIPES = (CORAL, CORAL, SAFFRON, CORAL, PEARL, CORAL, SAFFRON, CORAL, CORAL)


def f(v):
    """A coordinate with one decimal, never '-0.0'."""
    text = f"{v:.1f}"
    return "0.0" if text == "-0.0" else text


def rect(x, y, w, h, fill, rx=0.0, extra=""):
    return (f'<rect x="{f(x)}" y="{f(y)}" width="{f(w)}" height="{f(h)}"'
            + (f' rx="{f(rx)}"' if rx else "") + f' fill="{fill}"{extra}/>')


def loom(cx, cy, k):
    """The frame loom centred on (cx, cy) at scale k (1.0 is the social preview's size)."""
    half_w, half_h = 158 * k, 186 * k
    left, right, top, bottom = cx - half_w, cx + half_w, cy - half_h, cy + half_h
    beam_h = 14 * k
    out = ["<g>",
           f'<ellipse cx="{f(cx)}" cy="{f(cy)}" rx="{f(half_w * 1.75)}" ry="{f(half_h * 1.45)}" fill="url(#glow)"/>',
           rect(left, top, 2 * half_w, 2 * half_h, "url(#panel)", 14 * k,
                f' stroke="url(#rim)" stroke-width="{f(3 * k)}"')]

    # Warp: vertical threads between the beams, two alternating tones, faint above the heddle and solid in the cloth.
    cols = 12
    inset = 24 * k
    pitch = (2 * half_w - 2 * inset) / (cols - 1)
    warp_w = pitch * 0.6
    xs = [left + inset + i * pitch for i in range(cols)]
    warp_top, warp_bottom = top + beam_h / 2, bottom - beam_h / 2

    def warp(i, y0, y1, solid=False):
        if solid:
            return rect(xs[i] - warp_w / 2, y0, warp_w, y1 - y0, WARP[i % 2])
        return rect(xs[i] - warp_w / 2, y0, warp_w, y1 - y0, f"url(#warp{i % 2})", warp_w / 2)

    # Cloth: rows of weft from the bottom beam up to the fell, in plain weave.
    row_pitch = 19 * k
    weft_h = 15.5 * k
    rows = len(STRIPES)
    cloth_bottom = warp_bottom - 8 * k
    fell = cloth_bottom - rows * row_pitch
    weft_x0, weft_x1 = xs[0] - warp_w / 2 - 6 * k, xs[-1] + warp_w / 2 + 6 * k
    row_ys = [cloth_bottom - (j + 0.5) * row_pitch for j in range(rows)]
    weft_rx = weft_h * 0.4

    # Heddle bar: a thin shaft across the open warp, with an eye on every thread.
    heddle_y = top + (fell - top) * 0.36
    out.append(rect(left + 6 * k, heddle_y - 2 * k, 2 * half_w - 12 * k, 4 * k, IRIS, 2 * k, ' fill-opacity="0.35"'))

    # The weft rows underneath (seen at the selvedges), then the warp with its shadow, then the weft where it passes over the warp.
    for j, y in enumerate(row_ys):
        out.append(rect(weft_x0, y - weft_h / 2, weft_x1 - weft_x0, weft_h, STRIPES[j], weft_rx))
        out.append(rect(weft_x0, y - weft_h / 2, weft_x1 - weft_x0, weft_h, "url(#sheen)", weft_rx))
    for i in range(cols):
        out.append(rect(xs[i] - warp_w / 2 + 1.5 * k, fell, warp_w, warp_bottom - fell, "#000", warp_w / 2,
                        ' fill-opacity="0.3"'))
        out.append(warp(i, warp_top, warp_bottom))
    for i in range(cols):
        out.append(f'<ellipse cx="{f(xs[i])}" cy="{f(heddle_y)}" rx="{f(warp_w * 0.26)}" ry="{f(4.6 * k)}" '
                   f'fill="{BG_TOP}" stroke="{PEARL}" stroke-opacity="0.8" stroke-width="{f(1.4 * k)}"/>')
    for j, y in enumerate(row_ys):
        for i in range(cols):
            if (i + j) % 2:
                continue
            x0 = xs[i - 1] + warp_w / 2 - 2 * k if i > 0 else weft_x0
            x1 = xs[i + 1] - warp_w / 2 + 2 * k if i < cols - 1 else weft_x1
            out.append(rect(x0, y - weft_h / 2 + 1.6 * k, x1 - x0, weft_h, "#000", weft_rx, ' fill-opacity="0.35"'))
            out.append(rect(x0, y - weft_h / 2, x1 - x0, weft_h, STRIPES[j], weft_rx))
            out.append(rect(x0, y - weft_h / 2, x1 - x0, weft_h, "url(#sheen)", weft_rx))
    # Where the warp passes over the weft: the warp on top, rounded by a sideways sheen.
    for j, y in enumerate(row_ys):
        for i in range(cols):
            if (i + j) % 2 == 0:
                continue
            y0, y1 = y - row_pitch / 2, y + row_pitch / 2
            out.append(rect(xs[i] - warp_w / 2 + 1.5 * k, y0, warp_w, y1 - y0, "#000", 0, ' fill-opacity="0.3"'))
            out.append(warp(i, y0, y1, solid=True))
            out.append(rect(xs[i] - warp_w / 2, y0, warp_w, y1 - y0, "url(#sheenH)"))

    # The newest pick, just above the fell, in plain weave, then out through the shed to the shuttle.
    pick_y = fell - row_pitch * 0.8
    pick_w = 3.4 * k
    out.append(rect(weft_x0, pick_y - pick_w / 2, xs[-1] + warp_w / 2 - weft_x0, pick_w, SAFFRON, pick_w / 2))
    for i in range(1, cols, 2):
        out.append(warp(i, pick_y - 4 * k, pick_y + 4 * k, solid=True))
    sx, sy = right + 112 * k, pick_y + 16 * k
    length, height = 96 * k, 20 * k
    a, b = sx - length / 2, sx + length / 2
    thread_start = xs[-1] + warp_w / 2
    out.append(f'<path d="M{f(thread_start)},{f(pick_y)} C{f(right + 22 * k)},{f(pick_y)} '
               f'{f(a - 34 * k)},{f(sy)} {f(a + 6 * k)},{f(sy)}" fill="none" stroke="{SAFFRON}" '
               f'stroke-width="{f(pick_w)}" stroke-linecap="round"/>')

    # Beams across the top and bottom, with round end caps, over the frame.
    for y in (top, bottom):
        out.append(rect(left - 18 * k, y - beam_h / 2, 2 * half_w + 36 * k, beam_h, "url(#beam)", beam_h / 2))
        for x in (left - 18 * k + beam_h / 2, right + 18 * k - beam_h / 2):
            out.append(f'<circle cx="{f(x)}" cy="{f(y)}" r="{f(beam_h * 0.72)}" fill="{SAFFRON}"/>')
            out.append(f'<circle cx="{f(x)}" cy="{f(y)}" r="{f(beam_h * 0.26)}" fill="{BG_TOP}"/>')

    # The shuttle: a pointed boat with a slot and a bobbin of the saffron weft.
    lift = height * 0.78
    out.append(f'<path d="M{f(a)},{f(sy)} C{f(a + length * 0.22)},{f(sy - lift)} {f(b - length * 0.22)},{f(sy - lift)} '
               f'{f(b)},{f(sy)} C{f(b - length * 0.22)},{f(sy + lift)} {f(a + length * 0.22)},{f(sy + lift)} '
               f'{f(a)},{f(sy)} Z" fill="url(#shuttle)" stroke="{INK}" stroke-opacity="0.35" '
               f'stroke-width="{f(1 * k)}"/>')
    slot_w, slot_h = length * 0.44, height * 0.36
    out.append(rect(sx - slot_w / 2, sy - slot_h / 2, slot_w, slot_h, BG_TOP, slot_h / 2))
    out.append(rect(sx - slot_w * 0.36, sy - slot_h * 0.28, slot_w * 0.72, slot_h * 0.56, SAFFRON, slot_h * 0.28))
    out.append("</g>")
    return "\n".join(out)


def defs():
    return f"""<defs>
<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{BG_TOP}"/><stop offset="1" stop-color="{BG_BOTTOM}"/></linearGradient>
<radialGradient id="glow"><stop offset="0.45" stop-color="{IRIS}" stop-opacity="0.16"/><stop offset="1" stop-color="{IRIS}" stop-opacity="0"/></radialGradient>
<linearGradient id="panel" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#151127"/><stop offset="1" stop-color="#1e1836"/></linearGradient>
<linearGradient id="rim" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{IRIS}"/><stop offset="1" stop-color="{CORAL}"/></linearGradient>
<linearGradient id="beam" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#d9d0ff"/><stop offset="0.5" stop-color="{IRIS}"/><stop offset="1" stop-color="#5a4bb3"/></linearGradient>
<linearGradient id="warp0" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{WARP[0]}" stop-opacity="0.35"/><stop offset="0.5" stop-color="{WARP[0]}"/></linearGradient>
<linearGradient id="warp1" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{WARP[1]}" stop-opacity="0.35"/><stop offset="0.5" stop-color="{WARP[1]}"/></linearGradient>
<linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity="0.38"/><stop offset="0.45" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity="0.22"/></linearGradient>
<linearGradient id="sheenH" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#000" stop-opacity="0.18"/><stop offset="0.35" stop-color="#fff" stop-opacity="0.3"/><stop offset="0.6" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity="0.25"/></linearGradient>
<linearGradient id="shuttle" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{SAFFRON}"/><stop offset="1" stop-color="{CORAL}"/></linearGradient>
<linearGradient id="word" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="{INK}"/><stop offset="1" stop-color="#ffdcd0"/></linearGradient>
</defs>"""


def svg(width, height, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">\n'
            f'{defs()}\n<rect width="{width}" height="{height}" fill="url(#bg)"/>\n{body}\n</svg>\n')


def banner():
    w, h = 1280, 320
    text = (f'<text x="480" y="158" font-family="{FONT}" font-size="100" font-weight="700" fill="url(#word)" '
            f'letter-spacing="-2">Loom</text>'
            f'<text x="484" y="208" font-family="{FONT}" font-size="22" fill="{MUTED}">'
            f'Your own disc. Native code. Godot. No emulation.</text>'
            f'<rect x="484" y="232" width="72" height="4" rx="2" fill="{CORAL}"/>')
    return svg(w, h, loom(168, 160, 0.66) + text)


def social():
    w, h = 1280, 640
    text = (f'<text x="660" y="300" font-family="{FONT}" font-size="128" font-weight="700" fill="url(#word)" '
            f'letter-spacing="-3">Loom</text>'
            f'<text x="666" y="362" font-family="{FONT}" font-size="30" fill="{MUTED}">Your own disc. Native code. Godot.</text>'
            f'<text x="666" y="404" font-family="{FONT}" font-size="30" fill="{MUTED}">Built on your machine, no emulation.</text>'
            f'<rect x="666" y="440" width="96" height="5" rx="2.5" fill="{CORAL}"/>')
    return svg(w, h, loom(250, 320, 1.0) + text)


def render(svg_path, png_path):
    """SVG to PNG through ImageMagick's librsvg reader, with no dates or other metadata (identical on rerun)."""
    subprocess.run(["magick", "-density", "96", f"RSVG:{svg_path}", "-strip",
                    "-define", "png:exclude-chunks=date,time", png_path], check=True)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--svg-only"]
    svg_only = "--svg-only" in sys.argv[1:]
    out = args[0] if args else "."
    os.makedirs(out, exist_ok=True)
    if not svg_only and shutil.which("magick") is None:
        sys.exit("make_art.py: magick not found; run it in the nix shell (nix develop ./nix -c ...) or pass --svg-only")
    for name, make in (("banner", banner), ("social-preview", social)):
        svg_path = os.path.join(out, name + ".svg")
        with open(svg_path, "w", encoding="utf-8") as stream:
            stream.write(make())
        print(svg_path)
        if not svg_only:
            png_path = os.path.join(out, name + ".png")
            render(svg_path, png_path)
            print(png_path)
