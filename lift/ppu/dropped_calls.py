#!/usr/bin/env python3
"""The calls a lift dropped: every branch the PPU lifter left out, and every import it gave no dispatch.

    dropped_calls.py --elf EBOOT.elf --recomp-dir DIR [--allow FILE]

The lifter turns an import stub into a dispatch only when its --hle-stubs list names the stub. When the list lacks one,
it says nothing and does one of two things:
  - outside the code window (--code-end, or the end of the function list) it drops the branch and leaves a comment:
    "/* bl -> non-code 0x... */" for a call, "b ->" for a tail call, "bc ->" for a conditional branch. The game goes on
    as if the call had returned, with r3 as it was;
  - inside the window it lifts the stub's own code, an indirect call through a table that nobody fills.

This check reads the lifted C, which records exactly what was dropped, so it repeats none of the lifter's rules for its
code window. The executable's import table, read by the carried ppu_loader.py, says which targets are imports and which
imports have no dispatch (or one for another NID). ppu_loader.py also writes the full stub list, NAME.imports.json.

A GAP is an import without its dispatch, or any other dropped target without a row in --allow. That file has one row
per target address, with a reason; "#" starts a comment line:
    0x00030000 a data word read as a branch
A row can't allow an import: adding the stub to --hle-stubs is the fix. A row that nothing drops any more fails, so the
list never covers a later gap.

The last line is the verdict, with the counts; "dropped" counts branches in the lifted C, where a block that the lifter
wrote twice counts twice:
    DROPPED-CALLS OK imports=4 dispatched=4 dropped=1 bl=1 b=0 bc=0 allowed=1 gaps=0
Exit 0, 1 on a gap or a bad row, 2 when an input proves nothing (it can't be read, no import table, no lifted
function, a marker this check doesn't know or outside every function). The output holds addresses and NIDs from the
player's executable: keep it in an ignored local folder. Standard library only; every input is only read.
"""
import argparse
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
KINDS = ("bl", "b", "bc")
# Every header the lifter writes: --weak, --symbol-prefix, an overridden function (__lifted), a --longjmp body
# (static, __ljbody) and the restrict qualifier on ctx.
FUNC_HEAD = re.compile(r"^(?:static )?void (?:__attribute__\(\(weak\)\) )?(\w*func_([0-9A-F]{8})(?:__lifted|__ljbody)?)"
                       r"\(ppu_context\* (?:PPU_CTX_RESTRICT )?ctx\) \{")
DROPPED = re.compile(r"/\* (bl|b|bc) -> non-code 0x([0-9A-F]{8}) \*/")
DISPATCH = re.compile(r"^\s*ps3_hle_call\(0x([0-9A-F]{8})u, ctx\); return;")
ROW = re.compile(r"0x([0-9A-Fa-f]{8})(?:\s+(.*))?")


class InputError(Exception):
    pass


def read_imports(path):
    """{stub address: (library, NID)} from the executable, by the reader that writes the lifter's stub list."""
    sys.path.insert(0, os.path.join(HERE, "ps3recomp", "tools"))
    try:
        import elf_parser
        import ppu_loader
        elf = elf_parser.ELFFile(path)
        elf.load()
        rows = ppu_loader.parse_imports(elf)
        declared = sum(library.num_funcs for library in elf.imports)     # the parser's own walk of the same table
        imports = {int(r["stub"], 16): (r["library"], int(r["nid"], 16)) for r in rows}
    except Exception as e:      # whatever breaks the reader, it proved nothing: exit 2, never a traceback's 1
        raise InputError(f"{path}: {type(e).__name__}: {e}") from None
    finally:
        sys.path.pop(0)
    if len(rows) < declared:
        raise InputError(f"{path}: the import table declares {declared} function(s), {len(rows)} could be read")
    if not rows:
        raise InputError(f"{path}: no import table, so nothing here can say which calls are imports")
    return imports


def read_lift(folder):
    """The lift as written: {target: {kind: {function: sites}}}, {function address: NID it dispatches or None}."""
    chunks = sorted(glob.glob(os.path.join(folder, "ppu_recomp_[0-9]*.cpp")))
    if not chunks:
        raise InputError(f"{folder}: no ppu_recomp_NNN.cpp")
    dropped, functions = {}, {}
    for path in chunks:
        name = None
        with open(path, encoding="utf-8", errors="replace") as f:
            for number, line in enumerate(f, 1):
                if line.startswith("}"):
                    name = None
                    continue
                if (not line.startswith(("void ", "static void ")) and "-> non-code" not in line
                        and "ps3_hle_call(" not in line):
                    continue                  # a lift has tens of millions of lines; few of them matter
                head = FUNC_HEAD.match(line)
                if head:
                    name, address = head.group(1), int(head.group(2), 16)
                    functions.setdefault(address, None)
                    continue
                found = DROPPED.findall(line)
                if line.count("-> non-code") != len(found) or (found and name is None):
                    raise InputError(f"{path}:{number}: a dropped-branch marker this check doesn't know")
                for kind, target in found:
                    sites = dropped.setdefault(int(target, 16), {}).setdefault(kind, {})
                    sites[name] = sites.get(name, 0) + 1
                call = DISPATCH.match(line)
                if call and name is not None:
                    functions[address] = int(call.group(1), 16)
    if not functions:
        raise InputError(f"{folder}: no lifted function in {len(chunks)} file(s)")
    return dropped, functions


def read_allow(path):
    """{address: reason}, one row per dropped target that someone looked at."""
    rows = {}
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, ValueError) as e:
        raise InputError(f"{path}: {e}") from None
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = ROW.fullmatch(line)
        if not m:
            raise InputError(f"{path}:{number}: the address is not 0x and 8 hex digits, then a reason")
        address = int(m.group(1), 16)
        if not m.group(2):
            raise InputError(f"{path}:{number}: no reason for 0x{address:08X}")
        if address in rows:
            raise InputError(f"{path}:{number}: 0x{address:08X} given twice")
        rows[address] = m.group(2)
    return rows


def sites_text(kinds):
    """"dropped bl 2 in func_A, func_B; b 1 in func_C"."""
    return "dropped " + "; ".join(f"{k} {sum(kinds[k].values())} in {', '.join(sorted(kinds[k]))}"
                                  for k in KINDS if k in kinds)


def import_fault(address, nid, functions):
    """Why the import at this stub address has no dispatch of its own, or None when it has."""
    if address not in functions:
        return "no dispatch"
    if functions[address] is None:
        return "its own code was lifted, not a dispatch"
    if functions[address] != nid:
        return f"dispatches NID 0x{functions[address]:08X}"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--elf", required=True, help="the decrypted executable that was lifted")
    ap.add_argument("--recomp-dir", required=True, help="the lifter's output folder")
    ap.add_argument("--allow", help="reviewed dropped targets that are not imports: 0xADDRESS reason, one per line")
    args = ap.parse_args(argv)
    try:
        imports = read_imports(args.elf)
        dropped, functions = read_lift(args.recomp_dir)
        allow = read_allow(args.allow) if args.allow else {}
    except Exception as e:      # exit 1 means a gap, so no failure to read may end in a traceback
        print(f"dropped_calls: {'' if isinstance(e, InputError) else type(e).__name__ + ': '}{e}", file=sys.stderr)
        return 2

    gaps = bad = allowed = dispatched = 0
    for address in sorted(set(imports) | set(dropped)):
        why = []
        if address in imports:
            library, nid = imports[address]
            fault = import_fault(address, nid, functions)
            dispatched += fault is None
            why = [fault] if fault else []
        if address in dropped:
            why.append(sites_text(dropped[address]))
        if not why:
            continue
        if address in imports:
            print(f"GAP 0x{address:08X} import {library} NID 0x{nid:08X}: {'; '.join(why)}")
            gaps += 1
        elif address in allow:
            print(f"allowed 0x{address:08X}: {why[0]}: {allow[address]}")
            allowed += 1
        else:
            print(f"GAP 0x{address:08X} not an import: {why[0]}")
            gaps += 1
    for address in sorted(allow):
        if address in imports:
            print(f"BAD ROW 0x{address:08X}: an import can't be allowed; add it to --hle-stubs")
        elif address not in dropped:
            print(f"BAD ROW 0x{address:08X}: nothing drops this address any more; remove the row")
        else:
            continue
        bad += 1
    count = {k: sum(sum(d.get(k, {}).values()) for d in dropped.values()) for k in KINDS}
    print(f"DROPPED-CALLS {'FAIL' if gaps or bad else 'OK'} imports={len(imports)} dispatched={dispatched} "
          f"dropped={sum(count.values())} " + " ".join(f"{k}={count[k]}" for k in KINDS) +
          f" allowed={allowed} gaps={gaps}" + (f" bad-rows={bad}" if bad else ""))
    return 1 if gaps or bad else 0


if __name__ == "__main__":
    sys.exit(main())
