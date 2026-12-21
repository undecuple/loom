#!/usr/bin/env python3
"""Find carved SPU job images that do the same work: one native body may then serve the whole family.

    python3 lift/spu/job_families.py CARVE_DIR [--threshold 0.8] [--shingle 4] [--min-words 16] [--json FILE] [--quiet]

CARVE_DIR is spu_carve.py's output (index.json and images/). Every job image is matched: flat and wrapped job modules,
and plain SPU ELFs (SPURS tasks). Policy modules aren't jobs, and an SPU ELF that only wraps a job is matched through
its payload.

What is compared is each image's code words, as 32-bit big-endian SPU instructions:
  - a job module: its bytes after the 0x30-byte header, up to `code_end` when the layout gives one;
  - an SPU ELF: the bytes of its executable PT_LOAD segments, in order.
Each word is classified by the SPU instruction formats (RRR, RI18, RI16, RI10, else RR/RI7) and read three ways:
  identical   the code bytes are the same;
  same code   the same instructions and registers, with only immediates differing (RI10, RI16 and RI18 immediate
              fields zeroed): the same code relocated, or built with other constants;
  similar     the opcode sequences, cut into overlapping runs of --shingle opcodes, share at least --threshold of their
              runs (Jaccard). Registers and immediates are ignored: a recompiled or slightly changed body.
Two images closer than the threshold, or the same code, are linked; a family is a connected group of links. Each
member is shown against the family's reference (its lowest key) with the closest of the three relations. Images with
fewer than --min-words words take part only in the first two tiers, since a few words match by chance.

Prints each family, then "FAMILIES <title> images=N families=F grouped=G alone=A". --json writes
"loom.job-families/1". Exit 0 for a report, 2 for bad input: a missing or wrong index, an image file missing or not
matching the index's size and sha256, or bad options. The report holds keys, names and counts only, but like the
carve output it stays in the port's ignored local/ folder.
"""
import argparse
import hashlib
import json
import os
import struct
import sys

SCHEMA = "loom.job-families/1"
HEADER = 0x30
JOB_KINDS = ("job", "job_wrapped")

# SPU instruction formats by opcode prefix (the SPU ISA's RRR, RI18, RI16 and RI10 forms); anything else is RR or RI7,
# whose 11-bit opcode is kept with every field.
RRR = {0x8: "selb", 0xB: "shufb", 0xC: "mpya", 0xD: "fnms", 0xE: "fma", 0xF: "fms"}
RI18 = {0x21: "ila", 0x08: "hbra", 0x09: "hbrr"}
RI16 = {0x060: "bra", 0x062: "brasl", 0x064: "br", 0x066: "brsl", 0x040: "brz", 0x042: "brnz", 0x044: "brhz",
        0x046: "brhnz", 0x061: "lqa", 0x067: "lqr", 0x041: "stqa", 0x047: "stqr", 0x083: "ilh", 0x082: "ilhu",
        0x081: "il", 0x0C1: "iohl", 0x065: "fsmbi"}
RI10 = {0x34: "lqd", 0x24: "stqd", 0x1C: "ai", 0x1D: "ahi", 0x0C: "sfi", 0x0D: "sfhi", 0x14: "andi", 0x15: "andhi",
        0x16: "andbi", 0x04: "ori", 0x05: "orhi", 0x06: "orbi", 0x44: "xori", 0x45: "xorhi", 0x46: "xorbi",
        0x74: "mpyi", 0x75: "mpyui", 0x7C: "ceqi", 0x7D: "ceqhi", 0x7E: "ceqbi", 0x4C: "cgti", 0x4D: "cgthi",
        0x4E: "cgtbi", 0x5C: "clgti", 0x5D: "clgthi", 0x5E: "clgtbi", 0x7F: "heqi", 0x4F: "hgti", 0x5F: "hlgti"}


class BadInput(Exception):
    pass


def classify(word):
    """(format, opcode, word with its immediate field zeroed)."""
    if word >> 28 in RRR:
        return "rrr", word >> 28, word
    if word >> 25 in RI18:
        return "ri18", word >> 25, word & ~(0x3FFFF << 7) & 0xFFFFFFFF
    if word >> 23 in RI16:
        return "ri16", word >> 23, word & ~(0xFFFF << 7) & 0xFFFFFFFF
    if word >> 24 in RI10:
        return "ri10", word >> 24, word & ~(0x3FF << 14) & 0xFFFFFFFF
    return "rr", word >> 21, word


def code_words(entry, blob):
    """The code bytes of one index entry's image."""
    if entry["kind"] in JOB_KINDS:
        end = len(blob)
        if entry.get("code_end"):
            end = min(end, int(entry["code_end"], 16) - int(entry.get("ls_base", "0x0"), 16))
        code = blob[HEADER:max(HEADER, end)]
    else:
        code = b"".join(blob[s["file_off"]:s["file_off"] + s["filesz"]] for s in entry.get("segments", []) if s["exec"])
    return code[:len(code) & ~3]


class Image:
    def __init__(self, entry, code, shingle):
        self.key = entry["key"]
        self.key_hex = entry["key_hex"]
        self.name = entry.get("name", "")
        self.kind = entry["kind"]
        self.code = code
        words = struct.unpack(f">{len(code) // 4}I", code)
        self.words = len(words)
        decoded = [classify(w) for w in words]
        self.masked = hashlib.sha256(struct.pack(f">{len(words)}I", *(d[2] for d in decoded))).digest()
        self.bytes = hashlib.sha256(code).digest()
        ops = [(d[0], d[1]) for d in decoded]
        self.runs = {tuple(ops[i:i + shingle]) for i in range(len(ops) - shingle + 1)} if len(ops) >= shingle else set()


def load(carve_dir, shingle):
    path = os.path.join(carve_dir, "index.json")
    try:
        with open(path, encoding="utf-8") as f:
            index = json.load(f)
    except (OSError, ValueError) as error:
        raise BadInput(f"{path}: {error}") from None
    if index.get("schema") != "loom.spu-carve.index/1":
        raise BadInput(f"{path}: schema must be 'loom.spu-carve.index/1'")
    images = []
    for entry in index.get("images", []):
        if entry.get("kind") not in JOB_KINDS + ("spu_elf",) or "payload" in entry:
            continue
        file = os.path.join(carve_dir, entry.get("file", ""))
        try:
            with open(file, "rb") as f:
                blob = f.read()
        except OSError as error:
            raise BadInput(f"{entry.get('key_hex')}: {error}") from None
        if len(blob) != entry.get("size") or hashlib.sha256(blob).hexdigest() != entry.get("sha256"):
            raise BadInput(f"{entry.get('key_hex')}: {entry.get('file')} doesn't match the index (size or sha256)")
        images.append(Image(entry, code_words(entry, blob), shingle))
    return index.get("title", ""), images


def jaccard(a, b):
    if not a or not b:
        return 0.0
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    inter = sum(1 for r in small if r in large)
    return inter / (len(a) + len(b) - inter)


def relation(a, b, min_words):
    """('identical' | 'same_code' | 'similar', similarity) between two images, or None when unrelated."""
    if a.words and a.bytes == b.bytes:
        return "identical", 1.0
    if a.words and a.masked == b.masked:
        return "same_code", 1.0
    if a.words < min_words or b.words < min_words:
        return None
    return "similar", jaccard(a.runs, b.runs)


def families(images, threshold=0.8, min_words=16):
    """[[(image, relation to the reference, similarity), ...], ...] for every group of two or more, largest first."""
    parent = list(range(len(images)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(images):
        for j in range(i + 1, len(images)):
            b = images[j]
            if root(i) == root(j):
                continue
            # the Jaccard index can't pass the threshold when one run set is much smaller
            if a.bytes != b.bytes and a.masked != b.masked:
                small, large = sorted((len(a.runs), len(b.runs)))
                if not large or small / large < threshold:
                    continue
            rel = relation(a, b, min_words)
            if rel and (rel[0] != "similar" or rel[1] >= threshold):
                parent[root(j)] = root(i)
    groups = {}
    for i, img in enumerate(images):
        groups.setdefault(root(i), []).append(img)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: m.key)
        ref = members[0]
        rows = [(ref, "reference", 1.0)]
        for m in members[1:]:
            rel = relation(ref, m, min_words) or ("similar", jaccard(ref.runs, m.runs))
            rows.append((m, rel[0], rel[1]))
        out.append(rows)
    out.sort(key=lambda rows: (-len(rows), rows[0][0].key))
    return out


def describe(rel, sim):
    return {"reference": "reference", "identical": "identical bytes",
            "same_code": "same code, other immediates"}.get(rel, f"similar {sim:.2f}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("carve_dir")
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--shingle", type=int, default=4)
    parser.add_argument("--min-words", type=int, default=16)
    parser.add_argument("--json")
    parser.add_argument("--quiet", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 2 if stop.code else 0
    try:
        if not 0 < args.threshold <= 1 or args.shingle < 1 or args.min_words < 1:
            raise BadInput("--threshold must be in (0, 1], --shingle and --min-words 1 or more")
        title, images = load(args.carve_dir, args.shingle)
    except BadInput as error:
        print(f"job_families: {error}", file=sys.stderr)
        return 2
    found = families(images, args.threshold, args.min_words)
    grouped = sum(len(rows) for rows in found)
    if not args.quiet:
        for n, rows in enumerate(found, 1):
            print(f"FAMILY {n}: {len(rows)} images, reference {rows[0][0].key_hex} {rows[0][0].name}")
            for img, rel, sim in rows:
                print(f"  {img.key_hex} {img.kind:<11} {img.words:>6} words  {describe(rel, sim)}  {img.name}")
    if args.json:
        report = {"schema": SCHEMA, "title": title, "threshold": args.threshold, "shingle": args.shingle,
                  "min_words": args.min_words, "images": len(images),
                  "families": [[{"key": img.key_hex, "name": img.name, "kind": img.kind, "words": img.words,
                                 "relation": rel, "similarity": round(sim, 4)} for img, rel, sim in rows]
                               for rows in found]}
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1)
            f.write("\n")
    print(f"FAMILIES {title} images={len(images)} families={len(found)} grouped={grouped} alone={len(images) - grouped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
