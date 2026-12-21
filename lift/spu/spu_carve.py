#!/usr/bin/env python3
"""spu-carve: carve a title's SPU images out of the player's own decrypted PPU executable (standard library only).

    spu_carve.py carve   --layout LAYOUT.json --elf EXECUTABLE --out DIR [--titles titles.json]
    spu_carve.py propose --layout LAYOUT.json --elf EXECUTABLE           (the "images" list with ids, to stdout)

Keys: each image has a local id (up to 24 bits), pinned in the layout with `frozen_id` and never renumbered. The
title's tag comes from the one shared table, lift/spu/titles.json (never from the layout); the 32-bit key is
tag << 24 | local id, printed as tt:llllll.

The tool is game-agnostic; the title's layout file (tracked in the title's repository) says what to expect. It finds:

- SPU ELF images: the 32-bit big-endian ELF header with e_machine 23 (SPU). Size = the furthest of the program
  header table, the section header table and every segment's file bytes. Each executable PT_LOAD is listed.
- ELF-wrapped job modules: an SPU ELF with one executable PT_LOAD at file offset `wrapper.payload_off` and LS address
  `wrapper.ls_base`, whose bytes hold a job module header. The payload (PT_LOAD file size) is a job image of its own,
  linked to its wrapper both ways.
- Flat job modules: the 0xC0DEC0DE marker at header + `job_marker.marker_off`, outside any SPU ELF, with the header's
  load base (+0x28) in `job_marker.accept_bases`. Size = min(footprint at +0x14, the distance to the next header, the
  end of the containing PT_LOAD).
- Policy modules, located as the layout says: `fixed` (va and size) or `ea_size_pair` (a big-endian (EA, size) word
  pair at `pair_va`).

It fails closed (exit 1, every problem listed): a scan hit no layout row names, a row the scan did not find, a count
that differs from `expect`, a declared PPU link that does not hold, an entry point outside its image, or bytes past
the end of a segment. It never derives PPU-side links itself; the layout declares them and the tool checks them.

Outputs, all derived from the player's game and never committed, shipped or uploaded:
    DIR/images/<title>-<key>.bin   raw image: the LS image of a job or policy module, the whole SPU ELF
    DIR/consts/<name>.bin          constant blobs cut from images by LS address (pk_job consts)
    DIR/index.json                 one entry per image: key, local id, 32-bit key, kind, offsets, sizes and rules,
                                   LS base and entry, segments, links, sha256

Exit 0 done, 1 refused, 2 bad usage or unreadable input.
"""
import argparse
import hashlib
import json
import os
import struct
import sys
import tempfile

TITLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "titles.json")

SPU_MACHINE = 23
PPC64_MACHINE = 21
MARKER = 0xC0DEC0DE
PT_LOAD = 1
PF_X = 1


class Usage(Exception):
    pass


class Refused(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def num(v, what):
    """An int from an int or a "0x..." / decimal string."""
    if isinstance(v, bool) or v is None:
        raise Usage(f"{what}: expected a number, got {v!r}")
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v, 0)
        except ValueError:
            pass
    raise Usage(f"{what}: expected a number, got {v!r}")


def u32(data, off):
    return struct.unpack_from(">I", data, off)[0]


# ---------------------------------------------------------------------------------------------------- PPU executable
class PpuElf:
    """A big-endian 64-bit PowerPC ELF: its PT_LOAD segments map virtual addresses to file offsets."""

    def __init__(self, data):
        if len(data) < 64 or data[:4] != b"\x7fELF":
            raise Usage("not an ELF file")
        if data[4] != 2 or data[5] != 2:
            raise Usage("not a 64-bit big-endian ELF (a decrypted PPU executable is expected)")
        machine = struct.unpack_from(">H", data, 18)[0]
        if machine != PPC64_MACHINE:
            raise Usage(f"e_machine {machine} is not PowerPC 64 (21)")
        phoff, = struct.unpack_from(">Q", data, 32)
        phentsize, phnum = struct.unpack_from(">HH", data, 54)
        if phentsize < 56 or phoff + phentsize * phnum > len(data):
            raise Usage("the program header table runs past the file")
        self.data = data
        self.loads = []
        for i in range(phnum):
            p = phoff + i * phentsize
            ptype, flags, offset, vaddr, _paddr, filesz, _memsz, _align = struct.unpack_from(">IIQQQQQQ", data, p)
            if ptype == PT_LOAD and filesz:
                if offset + filesz > len(data):
                    raise Usage(f"PT_LOAD {i} runs past the file")
                self.loads.append((offset, vaddr, filesz, flags))

    def segment_of(self, off):
        """(index, start offset, end offset) of the PT_LOAD holding file offset `off`, or None."""
        for i, (o, _v, n, _f) in enumerate(self.loads):
            if o <= off < o + n:
                return i, o, o + n
        return None

    def va_of(self, off):
        for o, v, n, _f in self.loads:
            if o <= off < o + n:
                return v + (off - o)
        return None

    def off_of(self, va, size=1):
        for o, v, n, _f in self.loads:
            if v <= va and va + size <= v + n:
                return o + (va - v)
        return None


# ---------------------------------------------------------------------------------------------------- SPU ELF images
def spu_elf_at(data, off):
    """The SPU ELF starting at `off` as a dict, or None when the bytes there are not one."""
    if data[off:off + 4] != b"\x7fELF" or off + 52 > len(data):
        return None
    if data[off + 4] != 1 or data[off + 5] != 2:
        return None
    machine = struct.unpack_from(">H", data, off + 18)[0]
    if machine != SPU_MACHINE:
        return None
    entry, phoff, shoff = struct.unpack_from(">III", data, off + 24)
    phentsize, phnum, shentsize, shnum = struct.unpack_from(">HHHH", data, off + 42)
    if phnum == 0 or phentsize < 32:
        return None
    end = max(52, phoff + phentsize * phnum, shoff + shentsize * shnum if shnum else 0)
    segments = []
    for i in range(phnum):
        p = off + phoff + i * phentsize
        if p + 32 > len(data):
            return None
        ptype, poff, vaddr, _paddr, filesz, memsz, flags, _align = struct.unpack_from(">IIIIIIII", data, p)
        if filesz:
            end = max(end, poff + filesz)   # every segment's bytes: PT_NOTE and others too, not only PT_LOAD
        if ptype == PT_LOAD:
            segments.append({"file_off": poff, "ls": vaddr, "filesz": filesz, "memsz": memsz,
                             "exec": bool(flags & PF_X)})
    return {"off": off, "size": end, "entry": entry, "sections": shnum, "segments": segments}


def job_header(data, off, marker_off):
    """Header fields of a job module at `off` (its marker is at off + marker_off), or None."""
    if off < 0 or off + max(0x30, marker_off + 4) > len(data) or u32(data, off + marker_off) != MARKER:
        return None
    return {"entry_off": u32(data, off + 0x10), "footprint": u32(data, off + 0x14), "base": u32(data, off + 0x28),
            "words": [f"0x{u32(data, off + k):08x}" for k in range(0x10, 0x30, 4)]}


# ---------------------------------------------------------------------------------------------------- the scan
def scan(ppu, layout):
    """Every image the generic rules find: a list of hits (dicts) in file order."""
    data = ppu.data
    rules = layout.get("scan", {})
    marker_off = num(rules.get("job_marker", {}).get("marker_off", 0x20), "scan.job_marker.marker_off")
    bases = [num(b, "scan.job_marker.accept_bases") for b in rules.get("job_marker", {}).get("accept_bases", [0x4000])]
    wrap = rules.get("wrapper", {})
    payload_off = num(wrap.get("payload_off", 0x80), "scan.wrapper.payload_off")
    wrap_base = num(wrap.get("ls_base", 0x4000), "scan.wrapper.ls_base")
    hits, elf_spans = [], []

    if rules.get("spu_elf", True):
        pos = data.find(b"\x7fELF", 1)
        while pos != -1:
            elf = spu_elf_at(data, pos)
            if elf and pos + elf["size"] <= len(data):
                hit = {"kind": "spu_elf", "off": pos, "size": elf["size"], "size_rule": "elf_extent",
                       "entry_ls": elf["entry"], "sections": elf["sections"], "segments": elf["segments"]}
                hits.append(hit)
                elf_spans.append((pos, pos + elf["size"]))
                execs = [s for s in elf["segments"] if s["exec"]]
                if len(execs) == 1 and execs[0]["file_off"] == payload_off and execs[0]["ls"] == wrap_base:
                    head = job_header(data, pos + payload_off, marker_off)
                    if head:
                        hits.append({"kind": "job_wrapped", "off": pos + payload_off, "size": execs[0]["filesz"],
                                     "size_rule": "wrapper_load", "ls_base": wrap_base,
                                     "entry_off": head["entry_off"], "entry_ls": wrap_base + head["entry_off"],
                                     "header": head["words"],
                                     "wrapper_off": pos})
                        hit["payload_off"] = pos + payload_off
                pos = data.find(b"\x7fELF", pos + max(elf["size"], 4))
            else:
                pos = data.find(b"\x7fELF", pos + 1)

    if "job_marker" in rules:
        needle = struct.pack(">I", MARKER)
        starts, pos = [], data.find(needle)
        while pos != -1:
            start = pos - marker_off
            if start >= 0 and pos % 4 == 0 and not any(a <= start < b for a, b in elf_spans):
                head = job_header(data, start, marker_off)
                if head and head["base"] in bases:
                    starts.append((start, head))
            pos = data.find(needle, pos + 4)
        for i, (start, head) in enumerate(starts):
            seg = ppu.segment_of(start)
            limit = seg[2] if seg else len(data)
            nxt = starts[i + 1][0] if i + 1 < len(starts) else None
            candidates = [("footprint", head["footprint"]), ("segment_end", limit - start)]
            if nxt is not None:
                candidates.append(("next_header", nxt - start))
            rule, size = min(candidates, key=lambda c: c[1])
            base = head["base"] or 0x4000
            hits.append({"kind": "job", "off": start, "size": size, "size_rule": rule, "ls_base": base,
                         "base_word": f"0x{head['base']:x}", "entry_off": head["entry_off"],
                         "entry_ls": base + head["entry_off"],
                         "header": head["words"]})
    hits.sort(key=lambda h: (h["off"], h["kind"] != "spu_elf"))
    for h in hits:
        h["va"] = ppu.va_of(h["off"])
    return hits


def locate_pms(ppu, layout, problems):
    pms = []
    for i, pm in enumerate(layout.get("pm", [])):
        what = f"pm[{i}]"
        loc = pm.get("locate", {})
        by = loc.get("by")
        if by == "fixed":
            va, size = num(loc.get("va"), what + ".locate.va"), num(loc.get("size"), what + ".locate.size")
        elif by == "ea_size_pair":
            pair_va = num(loc.get("pair_va"), what + ".locate.pair_va")
            pair = ppu.off_of(pair_va, 8)
            if pair is None:
                problems.append(f"{what}: the (EA, size) pair at 0x{pair_va:x} is not in a loaded segment")
                continue
            va, size = u32(ppu.data, pair), u32(ppu.data, pair + 4)
        else:
            raise Usage(f"{what}.locate.by must be 'fixed' or 'ea_size_pair'")
        off = ppu.off_of(va, size) if size else None
        if off is None:
            problems.append(f"{what}: 0x{va:x} size 0x{size:x} is not inside one loaded segment")
            continue
        base = num(pm.get("ls_base", 0xA00), what + ".ls_base")
        entry = num(pm.get("entry", base), what + ".entry")
        hit = {"kind": "pm", "off": off, "va": va, "size": size, "size_rule": by, "ls_base": base, "entry_ls": entry,
               "key": num(pm.get("key"), what + ".key"), "name": pm.get("name", "policy module")}
        if "code_buffer_slot" in pm:
            hit["code_buffer_slot"] = num(pm["code_buffer_slot"], what + ".code_buffer_slot")
        if pm.get("frozen_id") is not None:
            hit["frozen_id"] = num(pm["frozen_id"], what + ".frozen_id")
        if pm.get("xref") is not None:
            hit["xref"] = pm["xref"]
        pms.append(hit)
    return pms


# ---------------------------------------------------------------------------------------------------- layout matching
def key_hex(tag, key):
    return f"{tag:02x}:{key:06x}"


def title_tag(title, titles_path):
    """The title's byte from the shared table; refuses an unknown title, tag 0 or a reserved tag."""
    with open(titles_path) as f:
        table = json.load(f)
    if table.get("schema") != "loom.titles/1":
        raise Usage(f"{titles_path}: schema must be 'loom.titles/1'")
    tags = table.get("titles", {})
    if title not in tags:
        raise Usage(f"title {title!r} has no tag in {titles_path}; add one there")
    tag = num(tags[title], f"titles.{title}")
    if not 1 <= tag <= 0xFF:
        raise Usage(f"title {title!r}: tag {tag} must be 1-255 (0 is invalid)")
    if sorted(tags.values()).count(tag) > 1:
        raise Usage(f"tag {tag} is given to two titles in {titles_path}")
    for r in table.get("reserved", []):
        if num(r["from"], "reserved.from") <= tag <= num(r["to"], "reserved.to"):
            raise Usage(f"title {title!r}: tag {tag} is reserved ({r.get('for', '')})")
    return tag


def propose(ppu, layout):
    """Every hit with its id. Rows already in the layout keep their frozen id; new hits take the next free id of
    their class (SPU ELFs from elf_base, jobs from job_base), in file order."""
    rule = layout.get("id_rule", {"elf_base": 30, "job_base": 200})
    known = {num(r.get("va"), "images.va"): r for r in layout.get("images", [])}
    used = {num(r.get("frozen_id", r.get("key")), "images.frozen_id") for r in layout.get("images", [])}
    used |= {num(p.get("key"), "pm.key") for p in layout.get("pm", [])}
    nxt = {"elf": num(rule.get("elf_base", 30), "id_rule.elf_base"), "job": num(rule.get("job_base", 200), "id_rule.job_base")}
    rows = []
    for h in scan(ppu, layout):
        old = known.get(h["va"])
        if old is not None:
            key = num(old.get("frozen_id", old.get("key")), "images.frozen_id")
            rows.append({"key": key, "frozen_id": key, "kind": h["kind"], "va": f"0x{h['va']:x}",
                         "name": old.get("name", "")})
            continue
        cls = "elf" if h["kind"] == "spu_elf" else "job"
        while nxt[cls] in used:
            nxt[cls] += 1
        key = nxt[cls]
        used.add(key)
        rows.append({"key": key, "frozen_id": key, "kind": h["kind"], "va": f"0x{h['va']:x}", "name": "", "new": True})
    return {"images": rows}


def overlaps(images, tag):
    """Two carved images may share bytes only when one is a wrapped job inside its own wrapper ELF. A layout `size`
    that runs over a neighbour (or a payload past its wrapper's end) is refused here, not left to a title's checks."""
    def inside(payload, wrapper):
        return (payload["kind"] == "job_wrapped" and payload.get("wrapper") == wrapper["key"]
                and wrapper["off"] <= payload["off"] and payload["off"] + payload["size"] <= wrapper["off"] + wrapper["size"])
    found = []
    spans = sorted(images, key=lambda i: (i["off"], -i["size"]))
    for n, a in enumerate(spans):
        for b in spans[n + 1:]:
            if b["off"] >= a["off"] + a["size"]:
                break
            if inside(a, b) or inside(b, a):
                continue
            shared = min(a["off"] + a["size"], b["off"] + b["size"]) - b["off"]
            found.append(f"keys {key_hex(tag, a['key'])} ({a.get('name') or a['kind']}) and {key_hex(tag, b['key'])} "
                         f"({b.get('name') or b['kind']}) overlap by 0x{shared:x} bytes; only a wrapped job may sit "
                         "inside its own wrapper")
    return found


def carve(ppu, layout, out, titles=TITLES):
    problems = []
    title = layout.get("title")
    if not isinstance(title, str) or not title.isidentifier():
        raise Usage("layout: 'title' must be a short identifier")
    if "title_tag" in layout:
        raise Usage("layout: 'title_tag' is not a layout field; tags come from the shared titles table")
    tag = title_tag(title, titles)
    hits = scan(ppu, layout)
    pms = locate_pms(ppu, layout, problems)
    for i, pm in enumerate(layout.get("pm", [])):
        key = num(pm.get("key"), f"pm[{i}].key")
        if not 1 <= key <= 0xFFFFFF:
            raise Usage(f"pm[{i}]: local id {key} must be 1-0xFFFFFF")
        if pm.get("frozen_id") is None or num(pm["frozen_id"], f"pm[{i}].frozen_id") != key:
            problems.append(f"key {key_hex(tag, key)}: the policy module's frozen_id must equal its key")
    rows, by_va = {}, {}
    for i, row in enumerate(layout.get("images", [])):
        key, va = num(row.get("key"), f"images[{i}].key"), num(row.get("va"), f"images[{i}].va")
        if not 1 <= key <= 0xFFFFFF:
            raise Usage(f"images[{i}]: local id {key} must be 1-0xFFFFFF")
        if row.get("frozen_id") is None:
            problems.append(f"key {key_hex(tag, key)}: no frozen_id; ids are assigned once (propose) and then pinned")
        elif num(row["frozen_id"], f"images[{i}].frozen_id") != key:
            problems.append(f"key {key_hex(tag, key)}: frozen_id {row['frozen_id']} differs; a frozen id never moves")
        if key in rows or any(p["key"] == key for p in pms):
            problems.append(f"key {key_hex(tag, key)} is given to two images")
            continue
        rows[key] = row
        by_va.setdefault(va, []).append((key, row))
    ignore = {num(g.get("va"), "ignore.va") for g in layout.get("ignore", [])}

    images, seen = [], set()
    for h in hits:
        if h["va"] in ignore:
            continue
        match = [(k, r) for k, r in by_va.get(h["va"], []) if r.get("kind", h["kind"]) == h["kind"]]
        if not match:
            problems.append(f"{h['kind']} at 0x{h['va']:x} is not in the layout")
            continue
        key, row = match[0]
        seen.add(key)
        img = dict(h, key=key, name=row.get("name", ""))
        if row.get("size") is not None:
            size = num(row["size"], f"key {key}.size")
            seg = ppu.segment_of(h["off"])
            if seg and h["off"] + size > seg[2]:
                problems.append(f"key {key_hex(tag, key)}: the layout's size 0x{size:x} runs past its segment")
                continue
            img["size"], img["size_rule"] = size, "layout"
        for field in ("ls_base", "code_end", "frozen_id"):
            if row.get(field) is not None:
                img[field] = num(row[field], f"key {key}.{field}")
        if "entry_off" in img:
            img["entry_ls"] = img["ls_base"] + img.pop("entry_off")
        if row.get("xref") is not None:
            img["xref"] = row["xref"]
        if row.get("extra_bases"):
            img["extra_bases"] = [num(b, f"key {key}.extra_bases") for b in row["extra_bases"]]
        images.append(img)
    for key, row in rows.items():
        if key not in seen:
            problems.append(f"key {key_hex(tag, key)} ({row.get('name') or row.get('kind', '?')}) at {row.get('va')} was not found")
    images.extend(pms)

    for img in images:
        if img["kind"] in ("job", "job_wrapped", "pm"):
            if not img["ls_base"] <= img["entry_ls"] < img["ls_base"] + img["size"]:
                problems.append(f"key {key_hex(tag, img['key'])}: entry 0x{img['entry_ls']:x} is outside its image "
                                f"(LS 0x{img['ls_base']:x} + 0x{img['size']:x})")
    by_off = {(i["kind"], i["off"]): i for i in images}
    for img in images:
        if img["kind"] == "job_wrapped":
            outer = by_off.get(("spu_elf", img.pop("wrapper_off")))
            if outer is None:
                problems.append(f"key {key_hex(tag, img['key'])}: its wrapper ELF is not a carved image")
            else:
                img["wrapper"], outer["payload"] = outer["key"], img["key"]
        if img["kind"] == "spu_elf":
            img.pop("payload_off", None)
    problems.extend(overlaps(images, tag))

    counts = {}
    for img in images:
        counts[img["kind"]] = counts.get(img["kind"], 0) + 1
    for kind, want in layout.get("expect", {}).items():
        if counts.get(kind, 0) != num(want, f"expect.{kind}"):
            problems.append(f"expected {want} {kind} images, found {counts.get(kind, 0)}")

    keyed = {i["key"]: i for i in images}
    for i, link in enumerate(layout.get("links", [])):
        key = num(link.get("key"), f"links[{i}].key")
        img = keyed.get(key)
        if img is None:
            problems.append(f"links[{i}]: key {key_hex(tag, key)} is not a carved image")
            continue
        ptr_va = num(link.get("ptr_va"), f"links[{i}].ptr_va")
        at = ppu.off_of(ptr_va, 4)
        if at is None or u32(ppu.data, at) != img["va"]:
            seen_word = "outside the executable" if at is None else f"0x{u32(ppu.data, at):x}"
            problems.append(f"links[{i}]: the word at 0x{ptr_va:x} is {seen_word}, not key {key_hex(tag, key)}'s 0x{img['va']:x}")
            continue
        rec = {"ptr_va": f"0x{ptr_va:x}"}
        if link.get("size_va") is not None:
            size_va = num(link["size_va"], f"links[{i}].size_va")
            sat = ppu.off_of(size_va, 4)
            want = num(link.get("size", img["size"]), f"links[{i}].size")
            if sat is None or u32(ppu.data, sat) != want:
                problems.append(f"links[{i}]: the size word at 0x{size_va:x} is not 0x{want:x}")
                continue
            rec["size_va"] = f"0x{size_va:x}"
        if link.get("what"):
            rec["what"] = str(link["what"])
        img.setdefault("links", []).append(rec)

    consts = []
    for i, c in enumerate(layout.get("consts", [])):
        name = c.get("name", "")
        if not name or not all(ch.isalnum() or ch in "._-" for ch in name):
            raise Usage(f"consts[{i}]: a name of letters, digits, '.', '_' and '-' is needed")
        img = keyed.get(num(c.get("key"), f"consts[{i}].key"))
        if img is None:
            problems.append(f"consts {name}: key {c.get('key')} is not a carved image")
            continue
        base = img.get("ls_base", 0)
        blob = bytearray()
        for j, piece in enumerate(c.get("pieces", [])):
            ls, size = num(piece.get("ls"), f"consts {name}[{j}].ls"), num(piece.get("size"), f"consts {name}[{j}].size")
            rel = ls - base
            if size <= 0 or rel < 0 or rel + size > img["size"]:
                problems.append(f"consts {name}: LS 0x{ls:x} size 0x{size:x} is outside key {key_hex(tag, img['key'])}'s image")
                break
            blob += ppu.data[img["off"] + rel:img["off"] + rel + size]
        else:
            if not blob:
                problems.append(f"consts {name}: no pieces")
                continue
            consts.append((name, img["key"], bytes(blob)))

    if problems:
        raise Refused(problems)
    write_outputs(ppu, layout, title, tag, images, consts, out)
    return images, consts


def write_outputs(ppu, layout, title, tag, images, consts, out):
    if os.path.exists(out) and os.listdir(out):
        raise Usage(f"{out} must be new or empty")
    os.makedirs(os.path.join(out, "images"), exist_ok=True)
    os.makedirs(os.path.join(out, "consts"), exist_ok=True)
    entries = []
    for img in sorted(images, key=lambda i: i["key"]):
        blob = ppu.data[img["off"]:img["off"] + img["size"]]
        path = f"images/{title}-{img['key']}.bin"
        write_file(os.path.join(out, path), blob)
        e = {"key": img["key"], "local_id": img["key"], "key32": (tag << 24) | img["key"],
             "key_hex": key_hex(tag, img["key"]), "kind": img["kind"],
             "name": img.get("name", ""), "file": path, "file_offset": f"0x{img['off']:x}", "va": f"0x{img['va']:x}",
             "size": img["size"], "size_rule": img["size_rule"], "sha256": hashlib.sha256(blob).hexdigest(),
             "head16_sha256": hashlib.sha256(blob[:16]).hexdigest()}
        for field in ("ls_base", "entry_ls", "code_buffer_slot", "code_end"):
            if field in img:
                e[field] = f"0x{img[field]:x}"
        for field in ("base_word", "header", "sections", "segments", "wrapper", "payload", "links", "frozen_id", "xref"):
            if field in img:
                e[field] = img[field]
        if "extra_bases" in img:
            e["extra_bases"] = [f"0x{b:x}" for b in img["extra_bases"]]
        entries.append(e)
    cindex = []
    for name, key, blob in consts:
        write_file(os.path.join(out, "consts", name + ".bin"), blob)
        cindex.append({"name": name, "key": key, "file": f"consts/{name}.bin", "size": len(blob),
                       "sha256": hashlib.sha256(blob).hexdigest()})
    index = {"schema": "loom.spu-carve.index/1", "title": title, "title_tag": tag,
             "executable": layout.get("executable", ""), "executable_sha256": hashlib.sha256(ppu.data).hexdigest(),
             "images": entries, "consts": cindex}
    write_file(os.path.join(out, "index.json"), (json.dumps(index, indent=1) + "\n").encode())


def write_file(path, blob):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="action", required=True)
    for action in ("carve", "propose"):
        p = sub.add_parser(action)
        p.add_argument("--layout", required=True)
        p.add_argument("--elf", required=True)
        if action == "carve":
            p.add_argument("--out", required=True)
            p.add_argument("--titles", default=TITLES, help="the shared title tag table (default: lift/spu/titles.json)")
    args = ap.parse_args(argv)
    try:
        with open(args.layout) as f:
            layout = json.load(f)
        if layout.get("schema") != "loom.spu-carve/1":
            raise Usage("layout: schema must be 'loom.spu-carve/1'")
        with open(args.elf, "rb") as f:
            ppu = PpuElf(f.read())
        if args.action == "propose":
            print(json.dumps(propose(ppu, layout), indent=1))
            return 0
        images, consts = carve(ppu, layout, args.out, args.titles)
        kinds = {}
        for i in images:
            kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
        print(f"spu-carve: {len(images)} images ({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}), "
              f"{len(consts)} const blobs -> {args.out}")
        return 0
    except Refused as exc:
        for p in exc.problems:
            print(f"spu-carve: refused: {p}", file=sys.stderr)
        return 1
    except (Usage, OSError, ValueError, struct.error) as exc:
        print(f"spu-carve: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
