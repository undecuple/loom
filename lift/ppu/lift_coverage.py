#!/usr/bin/env python3
"""Classify the lift audit's coverage gaps: which gap targets are data, which need a lift fixup, which are unreachable.

    lift_coverage.py --elf EBOOT.elf --functions functions.json --recomp-dir DIR --code-end 0x... --toc 0x...
                     [--lifter-tools DIR] [--audit-log lift_audit.log] [--lists DIR] [--json FILE] [--baseline FILE]

ps3recomp's lift_audit.py (pass 3) decodes every word of the ELF's executable segments, takes every unconditional
direct branch (b, bl, ba, bla) and reports the targets that start no functions.json entry: GAP targets (outside every
entry) and MID-FUNC targets (inside one but not at its start). It does not say which of them matter. This tool repeats
that census and sorts every target into one class, using what the lift itself produced (--recomp-dir: the function
table, from ppu_recomp_table.cpp with --chunks or from the chunk that holds it otherwise, and per lifted function its
labels and call return addresses, which give the extent the lifter really lifted; the lifter extends a function past
its functions.json end when a jump table or branch leads there). --lifter-tools defaults to the carried lifter
(lift/ppu/ps3recomp/tools).

A source word is "data" when it lies past the code end (read-only data in the executable segment) or next to a word
the decoder (ppu_disasm.py from --lifter-tools, the pinned lifter) cannot decode (data in text: tables, constants).

GAP targets, first matching class wins:
  data:out-of-text     outside the lifted text [text start, code end): a data word that decodes as a branch
  data:source-is-data  every source is data
  lifted:entry         an entry of the lift's table (jump-table case functions, tail-entry wrappers, import stubs)
  lifted:label         a label inside a lifted function the lifter extended past its functions.json end
  fixup:direct         a source inside a lifted function's extent branches there and the lift has no entry or label
                       for it (the lifter's unresolved-target stub would run; under route B a miss is fatal)
  fixup:pointer        no lifted code branches there, but a function descriptor (a data word pair {address, TOC})
                       points at the target or at the start of its gap: an indirect call can reach it
  unreachable:b-self   no lifted code branches there and no descriptor points at it, and the word is `b .` (the
                       compiler's padding after a function, or a hang on purpose)
  unreachable:dead-block  the same without the `b .`: dead code as far as the lift can tell (a run-time call there
                       would be a fatal dispatch miss that names the address)

MID-FUNC targets:
  data                 every source is data
  intra                every code source is in the same lifted function: an in-function branch, lifted as a label
  cross:lifted         a code source in another lifted function, and the lift's table has an entry there
  cross:missing        a code source in another lifted function and no table entry: needs a fixup
  gap-source           code sources only outside every lifted extent

It also sorts the lift's own unhandled-instruction markers (the audit's "other unhandled-instruction TODOs") into
data-in-text (a .word marker next to it) or code, counts how many unreachable and fixup gaps start like a function
(mflr r0, or stdu r1,-N(r1)), and counts string load/store words (lswi, stswi, lswx, stswx) inside lifted extents.

--audit-log: cross-check the decoded-word, GAP and MID-FUNC totals against an existing lift_audit.log (exit 1 when
they differ). --lists DIR: write one address list per class (derived from game code: DIR must be an ignored local
folder, never committed).

--json FILE: write the counts (schema loom.lift-coverage/1): "executable words", "functions.json entries", "table
entries", "lifted functions", "labels", "descriptors", "branch targets", "gap", "mid", every class as "gap <class>" and
"mid <class>" (0 when empty), "markers", "markers code", "markers data-in-text" and "string ops". With --baseline it
also writes "gate": {"failures": [...]}, empty when the gate passes; port_kit's status dock shows it.

--baseline FILE: the count gate. A port keeps one per title (schema loom.lift-baseline/1, counts only):
    {"schema": "loom.lift-baseline/1", "max": {"gap fixup:direct": 0, "mid cross:missing": 0, "markers code": 3},
     "min": {"lifted functions": 60000}}
A count above its max or below its min fails (a lifter change that leaves more targets without code, or lifts fewer
functions); a count better than its bound is reported so the bound can be tightened. Unknown names are an error.
Prints one verdict line: LIFT-COVERAGE OK or LIFT-COVERAGE FAIL <name>: <count> <relation>.

Prints counts only. Exit 0, 1 on an audit mismatch or a failed gate, 2 on usage errors. Standard library only;
every input is only read.
"""
import argparse
import bisect
import glob
import json
import os
import re
import struct
import sys

PT_LOAD = 1
PF_X = 1
FUNC_HEAD = re.compile(r"^void func_([0-9A-F]{8})(?:__lifted)?\(ppu_context\* ctx\) \{")
LABEL = re.compile(r"^loc_([0-9A-F]{8}):")
LR_SET = re.compile(r"ctx->lr = 0x([0-9A-F]{8});")
TODO = re.compile(r"/\* TODO: (\S+)")
WORD_TODO = re.compile(r"/\* TODO: \.word ")
TABLE_START = re.compile(r"const func_entry \w*function_table\[\] = \{")
TABLE_ROW = re.compile(r"\{\s*0x([0-9A-Fa-f]+)ULL\s*,\s*([A-Za-z_][A-Za-z0-9_]*)\s*,")
STRING_OPS = {"lswi", "stswi", "lswx", "stswx"}
GAP_CLASSES = ("data:out-of-text", "data:source-is-data", "lifted:entry", "lifted:label", "fixup:direct",
               "fixup:pointer", "unreachable:b-self", "unreachable:dead-block")
MID_CLASSES = ("data", "intra", "cross:lifted", "cross:missing", "gap-source")
CARRIED_TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ps3recomp", "tools")
MFLR_R0 = 0x7C0802A6
B_SELF = 0x48000000         # b . (a branch to itself: the compiler's padding or a hang-on-purpose)


def load_segments(path):
    """(vaddr, data, flags) for every PT_LOAD segment of a big-endian ELF64 (file bytes only, no BSS)."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:4] != b"\x7fELF" or raw[4] != 2 or raw[5] != 2:
        raise ValueError(f"{path}: not a big-endian ELF64")
    phoff, = struct.unpack_from(">Q", raw, 0x20)
    phentsize, phnum = struct.unpack_from(">HH", raw, 0x36)
    segs = []
    for i in range(phnum):
        p_type, p_flags, p_offset, p_vaddr, _pa, p_filesz = struct.unpack_from(">IIQQQQ", raw, phoff + i * phentsize)
        if p_type == PT_LOAD and p_filesz:
            segs.append((p_vaddr, raw[p_offset:p_offset + p_filesz], p_flags))
    return segs


def load_functions(path):
    with open(path) as f:
        funcs = json.load(f)
    by_start = {}
    for e in funcs:
        s, n = int(str(e["start"]), 0), int(str(e["end"]), 0)
        if s not in by_start or n > by_start[s]:
            by_start[s] = n
    return by_start


def load_lift(recomp_dir):
    """The lift as produced: table entries, and per lifted function its labels, last call return and markers."""
    tables = glob.glob(os.path.join(recomp_dir, "ppu_recomp_table.cpp"))
    chunks = sorted(glob.glob(os.path.join(recomp_dir, "ppu_recomp_[0-9]*.cpp")))
    if not chunks:
        raise ValueError(f"{recomp_dir}: no ppu_recomp_NNN.cpp")
    entries, found = set(), False
    for path in tables or chunks:     # without --chunks the table is in the last chunk
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        m = TABLE_START.search(text)
        if not m:
            continue
        found = True
        body = text[m.end():text.find("\n};", m.end())]
        entries |= {int(r.group(1), 16) & 0xFFFFFFFF for r in TABLE_ROW.finditer(body)}
    if not found:
        raise ValueError(f"{recomp_dir}: no function_table[] in ppu_recomp_table.cpp or the chunks")
    labels, reach, markers = set(), {}, []
    for path in chunks:
        cur, prev_lines = None, []
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        for i, line in enumerate(lines):
            m = FUNC_HEAD.match(line)
            if m:
                cur = int(m.group(1), 16)
                reach[cur] = max(reach.get(cur, cur + 4), cur + 4)
                continue
            if cur is None:
                continue
            if line.startswith("}"):
                cur = None
                continue
            m = LABEL.match(line)
            if m:
                a = int(m.group(1), 16)
                labels.add(a)
                reach[cur] = max(reach[cur], a + 4)
                continue
            for m in LR_SET.finditer(line):
                reach[cur] = max(reach[cur], int(m.group(1), 16))
            m = TODO.search(line)
            if m and m.group(1) != ".word":
                near = any(0 <= j < len(lines) and WORD_TODO.search(lines[j]) for j in (i - 1, i + 1))
                markers.append((m.group(1), near))
    return entries, labels, reach, markers


def read_audit(path):
    want = {}
    pats = {"words": r"executable words decoded: (\d+)",
            "gap": r"GAP targets \(outside any functions.json entry\): (\d+)",
            "mid": r"MID-FUNC targets \(split candidates, inside an entry but != start\): (\d+)"}
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    for k, p in pats.items():
        m = re.search(p, text)
        if m:
            want[k] = int(m.group(1))
    return want


def read_baseline(path):
    with open(path, encoding="utf-8") as f:
        b = json.load(f)
    if not isinstance(b, dict) or b.get("schema") != "loom.lift-baseline/1":
        raise ValueError(f"{path}: not a loom.lift-baseline/1 file")
    known = {"executable words", "functions.json entries", "table entries", "lifted functions", "labels",
             "descriptors", "branch targets", "gap", "mid", "markers", "markers code", "markers data-in-text",
             "string ops"} | {"gap " + k for k in GAP_CLASSES} | {"mid " + k for k in MID_CLASSES}
    for side in ("max", "min"):
        for k, v in b.get(side, {}).items():
            if k not in known:
                raise ValueError(f"{path}: unknown count {k!r}")
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise ValueError(f"{path}: {side} {k!r} is not a count")
    return b


def gate(report, baseline):
    """Print one line per bound; return the failed ones."""
    fails = []
    for k, v in sorted(baseline.get("max", {}).items()):
        n = report[k]
        if n > v:
            fails.append(f"{k}: {n} > max {v}")
            print(f"GATE FAIL {k}: {n} > max {v}")
        else:
            print(f"gate ok   {k}: {n} <= max {v}" + ("  (better than the baseline: lower it)" if n < v else ""))
    for k, v in sorted(baseline.get("min", {}).items()):
        n = report[k]
        if n < v:
            fails.append(f"{k}: {n} < min {v}")
            print(f"GATE FAIL {k}: {n} < min {v}")
        else:
            print(f"gate ok   {k}: {n} >= min {v}" + ("  (better than the baseline: raise it)" if n > v else ""))
    return fails


class Image:
    def __init__(self, segs, code_end):
        self.segs = segs
        self.code_end = code_end
        self.exec = [(v, d) for v, d, fl in segs if fl & PF_X]
        if not self.exec:
            raise ValueError("no executable segment")
        self.text_lo = min(v for v, _ in self.exec)

    def word(self, addr):
        for v, d in self.exec:
            if v <= addr and addr + 4 <= v + len(d):
                return struct.unpack_from(">I", d, addr - v)[0]
        return None


class Extents:
    """Lifted extents [start, end): end = the larger of the functions.json end and the lift's own reach."""

    def __init__(self, listed, reach):
        ext = {}
        for s, r in reach.items():
            ext[s] = max(r, listed.get(s, s + 4))
        self.starts = sorted(ext)
        self.ends = [ext[s] for s in self.starts]
        self.reach = []         # running maximum of the ends: no extent before i reaches past reach[i]
        m = 0
        for e in self.ends:
            m = max(m, e)
            self.reach.append(m)
        self.end_of = ext

    def owner(self, addr):
        """The nearest lifted function start whose extent covers addr, or None."""
        i = bisect.bisect_right(self.starts, addr) - 1
        while i >= 0 and self.reach[i] > addr:
            if addr < self.ends[i]:
                return self.starts[i]
            i -= 1
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--elf", required=True)
    ap.add_argument("--functions", required=True, help="the function list the lift used (functions.fixed.json)")
    ap.add_argument("--recomp-dir", required=True, help="the lift output (table and chunks; only read)")
    ap.add_argument("--code-end", required=True, type=lambda s: int(s, 0))
    ap.add_argument("--toc", required=True, type=lambda s: int(s, 0), help="the module TOC the lift used")
    ap.add_argument("--lifter-tools", default=CARRIED_TOOLS,
                    help="tools/ folder of the lifter that made the lift (ppu_disasm.py); default: the carried one")
    ap.add_argument("--audit-log")
    ap.add_argument("--lists")
    ap.add_argument("--json", help="write the counts here")
    ap.add_argument("--baseline", help="the title's count gate (max and min per count)")
    a = ap.parse_args(argv)
    sys.path.insert(0, os.path.abspath(a.lifter_tools))
    try:
        baseline = read_baseline(a.baseline) if a.baseline else None
        from ppu_disasm import decode  # noqa: E402  (the pinned lifter's decoder)
        img = Image(load_segments(a.elf), a.code_end)
        listed = load_functions(a.functions)
        entries, labels, reach, markers = load_lift(a.recomp_dir)
    except (OSError, ValueError, ImportError) as e:
        print(f"lift_coverage: {e}", file=sys.stderr)
        return 2
    fstarts = sorted(listed)
    fends = [listed[s] for s in fstarts]
    ext = Extents(listed, reach)

    def listed_home(addr):
        i = bisect.bisect_right(fstarts, addr) - 1
        return fstarts[i] if i >= 0 and addr < fends[i] else None

    mn_cache = {}

    def mnemonic(addr):
        if addr not in mn_cache:
            w = img.word(addr)
            mn_cache[addr] = None if w is None else decode(w, addr).mnemonic
        return mn_cache[addr]

    def is_data(src):
        return src >= img.code_end or mnemonic(src - 4) == ".word" or mnemonic(src + 4) == ".word"

    # The audit's pass 3: every executable word, opcode 18 (b, bl, ba, bla), targets bucketed against functions.json.
    words = 0
    sources = {}
    for v, d in img.exec:
        n = len(d) // 4
        words += n
        for i, w in enumerate(struct.unpack_from(f">{n}I", d)):
            if w >> 26 != 18:
                continue
            addr = v + 4 * i
            li = w & 0x03FFFFFC
            if li & 0x02000000:
                li -= 0x04000000
            t = (li if (w & 2) else addr + li) & 0xFFFFFFFF
            sources.setdefault(t, []).append(addr)
    gap, mid = [], []
    for t in sorted(sources):
        h = listed_home(t)
        if h is None:
            gap.append(t)
        elif h != t:
            mid.append(t)

    # Function descriptors: aligned word pairs {code address, TOC} anywhere outside the lifted text.
    opd, raw = set(), set()
    for v, d, fl in img.segs:
        n = len(d) // 4
        vals = struct.unpack_from(f">{n}I", d)
        first = max(0, (img.code_end - v + 3) // 4) if fl & PF_X else 0
        raw.update(vals[first:])
        for k in range(first, n - 1):
            if vals[k + 1] == a.toc and img.text_lo <= vals[k] < img.code_end:
                opd.add(vals[k])

    def gap_start(t):
        i = bisect.bisect_right(fstarts, t) - 1
        lo = fends[i] if i >= 0 else img.text_lo
        o = ext.owner(lo) if lo < t else None
        if o is not None:
            lo = max(lo, ext.end_of[o])
        while lo < t and img.word(lo) in (0, None):
            lo += 4
        return lo

    classes = {}

    def put(kind, t):
        classes.setdefault(kind, []).append(t)

    for t in gap:
        code = [s for s in sources[t] if not is_data(s)]
        if not (img.text_lo <= t < img.code_end):
            put("gap data:out-of-text", t)
        elif not code:
            put("gap data:source-is-data", t)
        elif t in entries:
            put("gap lifted:entry", t)
        elif t in labels:
            put("gap lifted:label", t)
        elif any(ext.owner(s) is not None for s in code):
            put("gap fixup:direct", t)
        elif t in opd or gap_start(t) in opd:
            put("gap fixup:pointer", t)
        elif img.word(t) == B_SELF:
            put("gap unreachable:b-self", t)
        else:
            put("gap unreachable:dead-block", t)
    for t in mid:
        code = [s for s in sources[t] if not is_data(s)]
        home = ext.owner(t)
        owners = {ext.owner(s) for s in code}
        if not code:
            put("mid data", t)
        elif owners == {home} and home is not None:
            put("mid intra", t)
        elif t in entries:
            put("mid cross:lifted", t)
        elif owners - {None, home}:
            put("mid cross:missing", t)
        else:
            put("mid gap-source", t)

    string_ops = 0
    for s, e in zip(ext.starts, ext.ends):
        for addr in range(s, min(e, img.code_end), 4):
            w = img.word(addr)
            if w is not None and w >> 26 == 31 and mnemonic(addr) in STRING_OPS:
                string_ops += 1

    def prologue_starts(kind):
        n = 0
        for t in classes.get(kind, []):
            w = img.word(gap_start(t))
            if w is not None and (w == MFLR_R0 or (w & 0xFFFF0003) == 0xF8210001):
                n += 1
        return n

    print("=== lift_coverage ===")
    print(f"executable words decoded: {words}; lifted text 0x{img.text_lo:08X}..0x{img.code_end:08X}")
    print(f"functions.json entries: {len(listed)}; lift table entries: {len(entries)}; lifted functions in the "
          f"chunks: {len(reach)}; labels: {len(labels)}; descriptors with the TOC: {len(opd)}")
    print(f"unique direct-branch targets: {len(sources)}")
    print(f"GAP targets: {len(gap)}")
    for k in sorted(k for k in classes if k.startswith("gap ")):
        extra = ""
        if k in ("gap fixup:direct", "gap fixup:pointer", "gap unreachable:dead-block"):
            extra = f"   (gap starts like a function: {prologue_starts(k)}"
            if k.startswith("gap unreachable"):
                extra += f"; a raw data word equals the target or gap start: " \
                         f"{sum(1 for t in classes[k] if t in raw or gap_start(t) in raw)}"
            extra += ")"
        print(f"  {k[4:]:<22} {len(classes[k])}{extra}")
    print(f"MID-FUNC targets: {len(mid)}")
    for k in sorted(k for k in classes if k.startswith("mid ")):
        print(f"  {k[4:]:<22} {len(classes[k])}")
    print(f"unhandled-instruction markers in the lift (not .word): {len(markers)}")
    counts = {}
    for mn, near in markers:
        key = ("data-in-text " if near else "code ") + mn
        counts[key] = counts.get(key, 0) + 1
    for k in sorted(counts):
        print(f"  {k:<34} {counts[k]}")
    print(f"string load/store words in lifted extents (lswi, stswi, lswx, stswx): {string_ops}")
    if a.lists:
        os.makedirs(a.lists, exist_ok=True)
        for k, v in classes.items():
            with open(os.path.join(a.lists, re.sub(r"[^A-Za-z0-9_.-]+", "_", k) + ".txt"), "w") as f:
                f.write("".join(f"0x{x:08X}\n" for x in v))
    report = {"executable words": words, "functions.json entries": len(listed), "table entries": len(entries),
              "lifted functions": len(reach), "labels": len(labels), "descriptors": len(opd),
              "branch targets": len(sources), "gap": len(gap), "mid": len(mid), "markers": len(markers),
              "markers code": sum(1 for _, near in markers if not near),
              "markers data-in-text": sum(1 for _, near in markers if near), "string ops": string_ops}
    for k in GAP_CLASSES:
        report["gap " + k] = len(classes.get("gap " + k, []))
    for k in MID_CLASSES:
        report["mid " + k] = len(classes.get("mid " + k, []))
    rc, fails = 0, None
    if baseline is not None:
        fails = gate(report, baseline)
        rc = 1 if fails else 0
    if a.json:
        doc = {"schema": "loom.lift-coverage/1", "counts": report}
        if fails is not None:
            doc["gate"] = {"failures": fails}
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
            f.write("\n")
    if a.audit_log:
        want = read_audit(a.audit_log)
        got = {"words": words, "gap": len(gap), "mid": len(mid)}
        for k, v in want.items():
            if got[k] != v:
                print(f"AUDIT MISMATCH {k}: audit {v}, here {got[k]}")
                rc = 1
        if rc == 0 and want:
            print(f"audit cross-check: the {', '.join(sorted(want))} totals equal the audit log's")
    if baseline is not None:
        print("LIFT-COVERAGE " + (f"FAIL {fails[0]}" if fails else "OK"))
    return rc


if __name__ == "__main__":
    sys.exit(main())
