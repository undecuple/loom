#!/usr/bin/env python3
"""Map a crash's native frames in the port library back to the guest code they were lifted from.

    crash_map.py --lib LIBRARY [--lift DIR] [--json FILE] (--log CRASH.txt | FRAME ...)

A frame is LIBRARY+0xOFFSET, LIBRARY(+0xOFFSET) (the glibc backtrace form) or a bare 0xOFFSET, the offset in the
library's own address space; --log reads every such frame from a crash log, in order. Frames of other modules are
listed as they are.

For each frame in the library:
- the symbol that holds it (llvm-nm; no debug information needed). A lifted function, func_XXXXXXXX, gives the guest
  function's address;
- when the library has line tables (built with PORT_LINE_TABLES=ON) and --lift names the lift output folder: the
  lifted line (llvm-symbolizer), and from the lift output the guest block it is in, the loc_XXXXXXXX label (or the
  function's start) above it. The block's address is exact. The instruction inside the block is approximate ("about"):
  it counts the lifted lines from the label, and a guest instruction can take more than one line, or none.

Prints one line per frame and, with --json, writes them as loom.crash-map/1. Prints only the library's file name,
never a path. Exit 0 when every frame was read, 2 on bad usage or a missing tool.
"""
import argparse
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from native_map import Symbols, ToolError, guest, tool  # noqa: E402

FRAME_FORMS = [re.compile(r"(?P<mod>[^\s()\[\]]+)\(\+(?P<off>0x[0-9a-fA-F]+)\)"),
               re.compile(r"(?P<mod>[^\s()\[\]+]+)\+(?P<off>0x[0-9a-fA-F]+)\b")]
BARE = re.compile(r"^0x[0-9a-fA-F]+$")
LABEL = re.compile(r"^\s*loc_([0-9A-Fa-f]{8}):")
FUNC_START = re.compile(r"^\S.*\bfunc_([0-9A-Fa-f]{8})\s*\(")
SCHEMA = "loom.crash-map/1"


def parse_frames(texts, lib):
    """[(module, offset or None, text)] for every frame found, in order."""
    base = os.path.basename(lib)
    frames = []
    for text in texts:
        text = text.strip()
        if BARE.match(text):
            frames.append((base, int(text, 16), text))
            continue
        for form in FRAME_FORMS:
            m = form.search(text)
            if m:
                frames.append((os.path.basename(m.group("mod")), int(m.group("off"), 16), text))
                break
    return frames


def symbolize(lib, offsets, symbolizer=None):
    """offset -> (file, line) from the library's line tables, for the offsets that have them."""
    if not offsets:
        return {}
    p = subprocess.run([tool("llvm-symbolizer", symbolizer), f"--obj={lib}", "--output-style=JSON", "--no-inlines",
                        *[hex(o) for o in offsets]], capture_output=True, text=True)
    if p.returncode != 0:
        raise ToolError(f"llvm-symbolizer failed: {p.stderr.strip()[:200]}")
    found = {}
    for line in p.stdout.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        for d in doc if isinstance(doc, list) else [doc]:
            sym = (d.get("Symbol") or [{}])[0]
            if sym.get("FileName") not in (None, "", "??") and sym.get("Line"):
                found[int(d["Address"], 16)] = (sym["FileName"], sym["Line"])
    return found


def lift_file(lift, name):
    """The lift output file a line-table file name points at (lift/<file> after the build's path map)."""
    rel = name[len("lift/"):] if name.startswith("lift/") else os.path.basename(name)
    path = os.path.join(lift, rel)
    return path if os.path.isfile(path) else None


def block_of(path, line):
    """(block address, instructions after it) for a lifted line, from the label or function start above it."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    count = 0
    for text in reversed(lines[:line - 1]):
        m = LABEL.match(text) or FUNC_START.match(text)
        if m:
            return int(m.group(1), 16), count
        if text.startswith("    ") and text.strip() and not text.strip().startswith(("//", "#")):
            count += 1
    return None, None


def map_frames(frames, lib, lift=None, nm=None, symbolizer=None):
    base = os.path.basename(lib)
    syms = Symbols(lib, nm)
    mine = [off for mod, off, _ in frames if mod == base]
    lines = symbolize(lib, mine, symbolizer) if lift and mine else {}
    rows = []
    for i, (mod, off, text) in enumerate(frames):
        row = {"frame": i, "module": mod, "offset": off}
        if mod != base:
            row["kind"] = "other module"
        else:
            name, start = syms.find(off)
            row.update({"symbol": name, "symbol_offset": None if start is None else off - start})
            g = guest(name)
            row["kind"] = "lifted" if g is not None else "native" if name else "unknown"
            if g is not None:
                row["guest_function"] = g
                where = lines.get(off)
                path = lift_file(lift, where[0]) if where else None
                if path:
                    blk, n = block_of(path, where[1])
                    if blk is not None:
                        row.update({"lifted_line": f"{os.path.basename(path)}:{where[1]}", "guest_block": blk,
                                    "block_instructions": n, "guest_about": blk + 4 * n})
        rows.append(row)
    return rows


def render(row):
    head = f"#{row['frame']} "
    if row["kind"] == "other module":
        return head + f"{row['module']}+0x{row['offset']:x} (other module)"
    if row["kind"] == "unknown":
        return head + f"{row['module']}+0x{row['offset']:x} (no symbol)"
    sym = f"{row['symbol']}+0x{row['symbol_offset']:x}"
    if row["kind"] == "native":
        return head + f"{sym} (native)"
    text = head + f"{sym} -> guest function 0x{row['guest_function']:08X}"
    if "guest_block" in row:
        text += (f", block 0x{row['guest_block']:08X} (+{row['block_instructions']} instructions, about "
                 f"0x{row['guest_about']:08X}; {row['lifted_line']})")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lib", required=True, help="the port library (.so, .dll, .dylib) that crashed")
    ap.add_argument("--lift", help="the lift output folder the library was built from (for guest blocks)")
    ap.add_argument("--log", help="a crash log to read the frames from")
    ap.add_argument("--json")
    ap.add_argument("--nm", help="llvm-nm (default: from PATH)")
    ap.add_argument("--symbolizer", help="llvm-symbolizer (default: from PATH)")
    ap.add_argument("frames", nargs="*")
    a = ap.parse_args(argv)
    if bool(a.log) == bool(a.frames):
        print("crash_map: give --log or frames, not both", file=sys.stderr)
        return 2
    try:
        if a.log:
            with open(a.log, encoding="utf-8", errors="replace") as f:
                texts = f.read().splitlines()
        else:
            texts = a.frames
        frames = parse_frames(texts, a.lib)
        if not frames:
            print("crash_map: no frames found", file=sys.stderr)
            return 2
        rows = map_frames(frames, a.lib, a.lift, a.nm, a.symbolizer)
    except (OSError, ToolError) as e:
        print(f"crash_map: {e}", file=sys.stderr)
        return 2
    for row in rows:
        print(render(row))
    lifted = sum(r["kind"] == "lifted" for r in rows)
    print(f"CRASH MAP {len(rows)} frames, {lifted} in lifted code, "
          f"{sum('guest_block' in r for r in rows)} with a guest block")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"schema": SCHEMA, "library": os.path.basename(a.lib), "frames": rows}, f, indent=1)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
