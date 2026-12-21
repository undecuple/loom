#!/usr/bin/env python3
"""Write Weft's synthetic "disc dump": the stand-in for a player's own copy of a game, made from a fixed seed.

    python3 samples/weft/make_disc.py OUT

OUT/PS3_GAME/PARAM.SFO           identity: TITLE_ID LOOM00001, APP_VER 01.00
OUT/PS3_GAME/USRDIR/EBOOT.ELF    a big-endian PPC64 executable: real PowerPC instructions in a text segment and a
                                 function table at the start of a data segment (u32 count, then u32 entry addresses)
OUT/PS3_GAME/USRDIR/data.psarc   the level: level/pillars.json

Nothing in it comes from any game. The same bytes come out every time, so samples/weft/manifest.json can pin them.
`model()` is the reference for what each function computes, written from the PowerPC semantics independently of the
sample's lifter (tools/lift_ppc.py), so a test can check the lifted, compiled code against it.
"""
import json
import math
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "pack", "inputs"))
sys.path.insert(0, os.path.join(ROOT, "pack", "psarc"))
import psarc  # noqa: E402
import sfo  # noqa: E402

SEED = 1220
FUNCTIONS = 8
TEXT_VA, DATA_VA = 0x10000, 0x40000
TEXT_OFF, DATA_OFF = 0x1000, 0x3000
M64 = (1 << 64) - 1
BLR = 0x4E800020


def d_form(op, d, a, imm):
    return (op << 26) | (d << 21) | (a << 16) | (imm & 0xFFFF)


def program(seed=SEED):
    """FUNCTIONS functions as lists of (mnemonic, operands); each uses r3 (argument and result), r4 and r5."""
    rng = random.Random(seed)
    funcs = []
    for _ in range(FUNCTIONS):
        body = [("li", 4, rng.randrange(-200, 200)), ("li", 5, rng.randrange(1, 4000))]
        for _ in range(rng.randrange(5, 11)):
            kind = rng.choice(["addi", "addis", "mulli", "ori", "xori", "andi.", "add", "rlwinm"])
            d, a = rng.choice([3, 4, 5]), rng.choice([3, 4, 5])
            if kind == "add":
                body.append((kind, d, a, rng.choice([3, 4, 5])))
            elif kind == "rlwinm":
                mb = rng.randrange(0, 16)
                body.append((kind, d, a, rng.randrange(0, 32), mb, rng.randrange(mb, 32)))
            elif kind in ("ori", "xori", "andi."):
                body.append((kind, d, a, rng.randrange(0, 0x10000)))
            else:
                body.append((kind, d, a, rng.randrange(-0x8000, 0x8000)))
        body.append(("add", 3, 3, rng.choice([4, 5])))
        funcs.append(body)
    return funcs


def encode(ins):
    m = ins[0]
    if m == "li":
        return d_form(14, ins[1], 0, ins[2])
    if m in ("addi", "addis", "mulli"):
        return d_form({"addi": 14, "addis": 15, "mulli": 7}[m], ins[1], ins[2], ins[3])
    if m in ("ori", "xori", "andi."):           # rA = rS op UIMM: the first operand is the destination rA
        op = {"ori": 24, "xori": 26, "andi.": 28}[m]
        return (op << 26) | (ins[2] << 21) | (ins[1] << 16) | ins[3]
    if m == "add":
        return (31 << 26) | (ins[1] << 21) | (ins[2] << 16) | (ins[3] << 11) | (266 << 1)
    if m == "rlwinm":
        _, a, s, sh, mb, me = ins
        return (21 << 26) | (s << 21) | (a << 16) | (sh << 11) | (mb << 6) | (me << 1)
    raise ValueError(m)


def sext16(v):
    return v - 0x10000 if v & 0x8000 else v


def model(func, x):
    """What `func` leaves in r3 when called with r3 = x (64-bit registers, PowerPC semantics)."""
    r = [0] * 32
    r[3] = x & M64
    for ins in func:
        m = ins[0]
        if m == "li":
            r[ins[1]] = ins[2] & M64
        elif m == "addi":
            r[ins[1]] = (r[ins[2]] + ins[3]) & M64
        elif m == "addis":
            r[ins[1]] = (r[ins[2]] + (ins[3] << 16)) & M64
        elif m == "mulli":
            r[ins[1]] = (r[ins[2]] * ins[3]) & M64
        elif m == "ori":
            r[ins[1]] = r[ins[2]] | ins[3]
        elif m == "xori":
            r[ins[1]] = r[ins[2]] ^ ins[3]
        elif m == "andi.":
            r[ins[1]] = r[ins[2]] & ins[3]
        elif m == "add":
            r[ins[1]] = (r[ins[2]] + r[ins[3]]) & M64
        elif m == "rlwinm":
            _, a, s, sh, mb, me = ins
            w = r[s] & 0xFFFFFFFF
            rot = ((w << sh) | (w >> (32 - sh))) & 0xFFFFFFFF if sh else w
            mask = 0
            for bit in range(mb, me + 1):
                mask |= 1 << (31 - bit)
            r[a] = rot & mask
    return r[3]


PROBE_INPUTS = [0, 1, 7, 255, 123456789, 0xFFFFFFFF, 0x8000000000000000]


def eboot():
    funcs = program()
    text, entries = bytearray(), []
    for f in funcs:
        entries.append(TEXT_VA + len(text))
        for ins in f:
            text += struct.pack(">I", encode(ins))
        text += struct.pack(">I", BLR)
    data = struct.pack(">I", len(entries)) + b"".join(struct.pack(">I", e) for e in entries)
    size = DATA_OFF + len(data)
    out = bytearray(size)
    out[0:64] = struct.pack(">4sBBBBB7sHHIQQQIHHHHHH", b"\x7fELF", 2, 2, 1, 0, 0, bytes(7), 2, 21, 1, TEXT_VA, 64, 0,
                            0, 64, 56, 2, 0, 0, 0)
    struct.pack_into(">IIQQQQQQ", out, 64, 1, 5, TEXT_OFF, TEXT_VA, TEXT_VA, len(text), len(text), 0x10000)
    struct.pack_into(">IIQQQQQQ", out, 120, 1, 6, DATA_OFF, DATA_VA, DATA_VA, len(data), len(data), 0x10000)
    out[TEXT_OFF:TEXT_OFF + len(text)] = text
    out[DATA_OFF:DATA_OFF + len(data)] = data
    return bytes(out)


def pillars(seed=SEED):
    rng = random.Random(seed + 1)
    palette = [[0.42, 0.36, 0.95], [1.0, 0.48, 0.36], [0.96, 0.76, 0.35], [0.92, 0.9, 1.0]]
    rows = []
    for i in range(24):
        ring, k = divmod(i, 8)
        angle = k / 8 * 6.283185307179586 + ring * 0.39
        radius = 3.0 + ring * 2.2
        rows.append({"name": f"pillar_{i:02d}", "position": [round(radius * math.cos(angle), 4), 0.0,
                                                              round(radius * math.sin(angle), 4)],
                     "size": [0.6, round(rng.uniform(0.8, 3.2), 3), 0.6], "color": palette[i % 4],
                     "function": i % FUNCTIONS})
    return {"schema": "weft/level/1", "pillars": rows, "floor": {"size": [16.0, 0.2, 16.0], "color": [0.1, 0.09, 0.16]}}


def write(path, blob):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(blob)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    out = argv[0]
    write(os.path.join(out, "PS3_GAME", "PARAM.SFO"), sfo.build({"CATEGORY": "DG", "TITLE": "Weft (Loom sample)",
                                                                  "TITLE_ID": "LOOM00001", "APP_VER": "01.00"}))
    write(os.path.join(out, "PS3_GAME", "USRDIR", "EBOOT.ELF"), eboot())
    level = (json.dumps(pillars(), indent=1, sort_keys=True) + "\n").encode()
    os.makedirs(os.path.join(out, "PS3_GAME", "USRDIR"), exist_ok=True)
    # Stored uncompressed, so the bytes (and the manifest's hash) don't depend on which zlib build runs this.
    psarc.build(os.path.join(out, "PS3_GAME", "USRDIR", "data.psarc"), [("level/pillars.json", level)],
                raw_names=("", "level/pillars.json"))
    print(f"weft: synthetic disc in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
