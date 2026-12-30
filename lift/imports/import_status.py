#!/usr/bin/env python3
"""The system-call list: every library function the executable imports, and every syscall the lifted code makes,
against the port's handler rows: native, reviewed-stub or missing, plus the first fatal report of the latest boot.

    import_status.py --registry local/imports/registry.json (--imports local/imports/elf.json | --elf EBOOT.ELF)
                     [--syscalls local/imports/syscalls.json] [--fatal RUN/fatal.txt] [--json OUT] [--quiet]
                     [--promises lift/imports/promises.json [--promises MINE.json] [--reviewed reviewed.txt]]

Inputs:
  --imports   "loom.elf-imports/1" from elf_imports.py (or --elf to read the executable directly);
  --registry  "loom.import-registry/1", written by the port from its handler tables: one row per import
              {nid, module, name, status} and per syscall {number, name, status}, status native or reviewed-stub
              (a fixed answer that was reviewed, with a note saying why it is right);
  --syscalls  optional "loom.syscalls-used/1", {"syscalls": [numbers]}: the syscall numbers the lifted code makes;
  --fatal     optional: a boot run's fatal report file. Its first line naming import-unresolved or
              syscall-unimplemented is shown, and the import or syscall it names is marked in the table;
  --promises  optional, repeatable: "loom.import-promises/1", functions that promise a callback, an event queue message
              or a later result; for one NID the later file's row counts. A fixed answer for one can leave the game
              waiting for good, so an imported function on the list whose row is a reviewed stub fails, unless
              --reviewed explains it. A native row on the list is printed as LOOK AT and counted: no table can tell
              whether the handler keeps the promise;
  --reviewed  one row per such stub, "#" for comments: 0x22222222 answers 0x80410703: the caller gives up on any error
              VALUE is a number, 0x or decimal. A row that no stub needs any more fails.

The fatal line is read by its typed fields only, because the same line also carries addresses (registers, return
addresses) that look like NIDs:
  import-unresolved      "NID 0x12345678" anywhere after the kind (the port runtime's own wording), or else the
                         field right after the kind: "import-unresolved: cellFs 0x12345678" (an optional module name,
                         then 0x and eight hex digits);
  syscall-unimplemented  "syscall 988" anywhere after the kind, or else "syscall-unimplemented: 988".
A line with more than one different value in its typed field (a load-time report listing every missing NID, say), or
with none, is shown as "fatal unparsed" with the reason, and nothing is marked: the table never guesses.

A missing import or syscall stays fatal in the game: the port refuses to start, or stops with a report the first time
the guest calls it. There is no log-and-continue mode, here or in the game. This table shows the same gaps before
any run.

Fails (exit 1, "IMPORTS FAIL") when an imported function or a used syscall has no row, when the executable has
variable imports (the port cannot bind them), or when the registry gives an NID or syscall twice or a status other
than native and reviewed-stub; with --promises, on a stub without its --reviewed row, or a row nothing needs. Bad
input files exit 2.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import elf_imports  # noqa: E402

STATUSES = ("native", "reviewed-stub")
PROMISES = os.path.join(HERE, "promises.json")     # Loom's own list; a port may add another
ARTICLE = {"callback": "a callback", "event queue": "an event queue message", "later result": "a later result"}
REVIEWED_ROW = re.compile(r"0x([0-9A-Fa-f]{1,8})\s+(answers\s+(?:0x[0-9A-Fa-f]{1,8}|-?[0-9]+):\s+(?=.*\w)\S.*)")
FATAL_KINDS = ("import-unresolved", "syscall-unimplemented")


class InputError(Exception):
    pass


def load_json(path, schema):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise InputError(f"{path}: {e}") from None
    if not isinstance(data, dict) or data.get("schema") != schema:
        raise InputError(f"{path}: not a {schema} file")
    return data


def nid_of(value, where):
    text = str(value)
    if not re.fullmatch(r"0x[0-9A-Fa-f]{1,8}", text):
        raise InputError(f"{where}: NID {value!r} is not 0x followed by up to 8 hex digits")
    return int(text, 16)


def load_registry(path, problems):
    data = load_json(path, "loom.import-registry/1")
    imports, syscalls = {}, {}
    for i, row in enumerate(data.get("imports", [])):
        where = f"{path} import {i}"
        nid = nid_of(row.get("nid"), where)
        if row.get("status") not in STATUSES:
            problems.append(f"registry: 0x{nid:08X} {row.get('name')}: status {row.get('status')!r} is not "
                            f"{' or '.join(STATUSES)}")
        if nid in imports:
            problems.append(f"registry: NID 0x{nid:08X} given twice ({imports[nid].get('name')}, {row.get('name')})")
            continue
        imports[nid] = row
    for i, row in enumerate(data.get("syscalls", [])):
        number = row.get("number")
        if not isinstance(number, int) or not 0 <= number < 1024:
            raise InputError(f"{path} syscall {i}: number {number!r} is not 0..1023")
        if row.get("status") not in STATUSES:
            problems.append(f"registry: syscall {number} {row.get('name')}: status {row.get('status')!r} is not "
                            f"{' or '.join(STATUSES)}")
        if number in syscalls:
            problems.append(f"registry: syscall {number} given twice")
            continue
        syscalls[number] = row
    return data.get("title"), imports, syscalls


def load_promises(paths):
    """{NID: row} from every list: the functions whose callers may wait for more than the return value. A later list's
    row replaces an earlier one's, with a note, so a function Loom adds never breaks a port that already lists it."""
    rows, came_from = {}, {}
    for path in paths:
        listed = load_json(path, "loom.import-promises/1").get("promises")
        if not isinstance(listed, list) or not listed:
            raise InputError(f"{path}: no rows under \"promises\"")
        here = set()
        for i, row in enumerate(listed):
            where = f"{path} promise {i}"
            if not isinstance(row, dict):
                raise InputError(f"{where}: not an object")
            nid = nid_of(row.get("nid"), where)
            for field in ("name", "source"):
                if not isinstance(row.get(field), str) or not row[field].strip():
                    raise InputError(f"{where}: no {field}")
            if row.get("promises") not in tuple(ARTICLE):     # a tuple: a list here is no crash
                raise InputError(f"{where}: {row.get('promises')!r} is not {', '.join(ARTICLE)}")
            if nid in here:
                raise InputError(f"{where}: NID 0x{nid:08X} given twice")
            if nid in rows and rows[nid] != row:
                print(f"NOTE 0x{nid:08X}: {path} ({row['promises']}) replaces {came_from[nid]} "
                      f"({rows[nid]['promises']})")
            here.add(nid)
            rows[nid], came_from[nid] = row, path
    return rows


def load_reviewed(path):
    """{NID: "answers VALUE: reason"}: the stubs of promising functions that someone looked at."""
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
        m = REVIEWED_ROW.fullmatch(line)
        if not m:
            raise InputError(f"{path}:{number}: a row is an NID (0x and up to 8 hex digits), then \"answers VALUE: "
                             "reason\", VALUE a number")
        nid = int(m.group(1), 16)
        if nid in rows:
            raise InputError(f"{path}:{number}: NID 0x{nid:08X} given twice")
        rows[nid] = m.group(2)
    return rows


def check_promises(rows, promises, reviewed, problems):
    """Mark each imported row that promises more than its return value, and report the stubs nobody explained."""
    counts = {"promises_native": 0, "promises_reviewed": 0, "promises_unreviewed": 0}
    status = {}
    for r in rows:
        nid = int(r["id"], 16)
        status[nid] = r["status"]
        promise = promises.get(nid)
        if not promise:
            continue
        r["promises"], r["promise_source"] = promise["promises"], f"{promise['name']}, {promise['source']}"
        if r["status"] == "native":
            counts["promises_native"] += 1
        elif r["status"] == "reviewed-stub" and nid in reviewed:
            r["reviewed"] = reviewed[nid]
            counts["promises_reviewed"] += 1
        elif r["status"] == "reviewed-stub":
            counts["promises_unreviewed"] += 1
            problems.append(f"{r['module']} {r['id']} {r['name']}: a fixed answer, but it promises "
                            f"{ARTICLE[promise['promises']]} ({r['promise_source']}); --reviewed needs a row that "
                            "says why nothing waits for it")
    for nid in sorted(reviewed):
        if nid not in promises:
            why = "no list says it promises anything"
        elif nid not in status:
            why = "the executable doesn't import it"
        elif status[nid] != "reviewed-stub":
            why = f"its row is {status[nid]} now"
        else:
            continue
        problems.append(f"--reviewed 0x{nid:08X}: {why}; remove the row")
    return counts


# Typed fields of a fatal line, after its kind: the runtime's labelled field first, then the field right after the kind.
FATAL_FIELDS = {
    "import-unresolved": (re.compile(r"\bNID\s+0x([0-9A-Fa-f]{1,8})\b"),
                          re.compile(r"^:?\s+(?:[A-Za-z_][\w.]*\s+)?0x([0-9A-Fa-f]{8})\b"), 16),
    "syscall-unimplemented": (re.compile(r"\bsyscall\s+([0-9]+)\b"), re.compile(r"^:?\s+([0-9]+)\b"), 10),
}


def parse_fatal(line):
    """{"kind", "line", "nids", "syscalls", "unparsed"} of one fatal line; unparsed is None or why nothing is marked."""
    kind = next(k for k in FATAL_KINDS if k in line)
    labelled, positional, base = FATAL_FIELDS[kind]
    rest = line[line.index(kind) + len(kind):]
    values = {int(m, base) for m in labelled.findall(rest)}
    if not values:
        m = positional.match(rest)
        values = {int(m.group(1), base)} if m else set()
    out = {"kind": kind, "line": line[:400], "nids": [], "syscalls": [], "unparsed": None}
    what = "an NID" if kind == "import-unresolved" else "a syscall number"
    if len(values) > 1:
        out["unparsed"] = f"{len(values)} different values where the line names {what}: ambiguous, nothing marked"
    elif not values:
        out["unparsed"] = f"no typed field with {what} after {kind}"
    elif kind == "import-unresolved":
        out["nids"] = sorted(values)
    elif max(values) < 1024:
        out["syscalls"] = sorted(values)
    else:
        out["unparsed"] = f"syscall number {max(values)} is not 0..1023"
    return out


def first_fatal(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if any(k in line for k in FATAL_KINDS):
                    return parse_fatal(line.strip())
    except OSError as e:
        raise InputError(f"{path}: {e}") from None
    return None


def build(args):
    problems = []
    title, registry, sys_rows = load_registry(args.registry, problems)
    if args.elf:
        try:
            with open(args.elf, "rb") as f:
                table = elf_imports.read_imports(f.read())
        except (OSError, elf_imports.ElfError) as e:
            raise InputError(f"{args.elf}: {e}") from None
    else:
        table = load_json(args.imports, "loom.elf-imports/1")
    used = None
    if args.syscalls:
        used = load_json(args.syscalls, "loom.syscalls-used/1").get("syscalls", [])
        if not all(isinstance(n, int) and 0 <= n < 1024 for n in used):
            raise InputError(f"{args.syscalls}: syscall numbers must be 0..1023")
    promises = load_promises(args.promises)
    if args.reviewed is not None and not promises:
        raise InputError("--reviewed needs --promises")
    reviewed = load_reviewed(args.reviewed) if args.reviewed is not None else {}
    fatal = first_fatal(args.fatal) if args.fatal else None
    fatal_nids = set(fatal["nids"]) if fatal else set()
    fatal_syscalls = set(fatal["syscalls"]) if fatal else set()

    rows = []
    for imp in table.get("imports", []):
        nid = nid_of(imp.get("nid"), "imports")
        reg = registry.get(nid)
        status = reg["status"] if reg and reg.get("status") in STATUSES else ("missing" if not reg else "bad")
        rows.append({"what": "import", "module": imp.get("module"), "id": f"0x{nid:08X}",
                     "name": reg.get("name") if reg else None, "status": status, "in_fatal": nid in fatal_nids,
                     "promises": None, "promise_source": None, "reviewed": None})
        if status == "missing":
            problems.append(f"{imp.get('module')} 0x{nid:08X}: missing (no handler row)")
    promised = check_promises(rows, promises, reviewed, problems) if promises else {}
    for mod in table.get("modules", []):
        if mod.get("num_var") or mod.get("num_tlsvar"):
            problems.append(f"{mod.get('name')}: {mod.get('num_var', 0)} variable and {mod.get('num_tlsvar', 0)} TLS "
                            "variable imports, which the port cannot bind")
    for number in sorted(set(used or [])):
        reg = sys_rows.get(number)
        status = reg["status"] if reg and reg.get("status") in STATUSES else ("missing" if not reg else "bad")
        rows.append({"what": "syscall", "module": "lv2", "id": str(number), "name": reg.get("name") if reg else None,
                     "status": status, "in_fatal": number in fatal_syscalls})
        if status == "missing":
            problems.append(f"syscall {number}: missing (no handler row)")

    counts = {"modules": len(table.get("modules", [])), "imports": 0, "native": 0, "reviewed_stub": 0,
              "missing": 0}
    for r in rows:
        if r["what"] == "import":
            counts["imports"] += 1
            key = r["status"].replace("-", "_")
            if key in counts:
                counts[key] += 1
    if used is not None:
        sc = [r for r in rows if r["what"] == "syscall"]
        counts["syscalls"] = len(sc)
        for s in ("native", "reviewed-stub", "missing"):
            counts["syscall_" + s.replace("-", "_")] = sum(1 for r in sc if r["status"] == s)
    counts.update(promised)
    counts["unused_rows"] = len(set(registry) - {int(r["id"], 16) for r in rows if r["what"] == "import"})
    counts["problems"] = len(problems)
    return {"schema": "loom.import-status/1", "title": title, "counts": counts, "rows": rows, "fatal": fatal,
            "problems": problems}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--registry", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--imports")
    src.add_argument("--elf")
    ap.add_argument("--syscalls")
    ap.add_argument("--fatal")
    ap.add_argument("--promises", action="append", default=[], metavar="FILE")
    ap.add_argument("--reviewed", metavar="FILE")
    ap.add_argument("--json")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    try:
        status = build(args)
    except InputError as e:
        print(f"import_status: {e}", file=sys.stderr)
        return 2
    if not args.quiet:
        for r in status["rows"]:
            mark = "  <- in the first fatal" if r["in_fatal"] else ""
            print(f"{r['what']:<7} {r['module'] or '':<16} {r['id']:<10} {r['status']:<13} {r['name'] or ''}{mark}")
        for r in status["rows"]:
            if r.get("promises") and r["status"] == "native":
                print(f"LOOK AT {r['id']} {r['name']}: native, and it promises {ARTICLE[r['promises']]} "
                      f"({r['promise_source']})")
            elif r.get("reviewed"):
                print(f"REVIEWED {r['id']} {r['name']} promises {ARTICLE[r['promises']]}, {r['reviewed']}")
    for p in status["problems"]:
        print(f"PROBLEM {p}")
    if status["fatal"]:
        print(f"FIRST FATAL {status['fatal']['kind']}: {status['fatal']['line']}")
        if status["fatal"]["unparsed"]:
            print(f"FIRST FATAL unparsed: {status['fatal']['unparsed']}")
    elif args.fatal:
        print("FIRST FATAL none (no import or syscall report in the file)")
    print("IMPORTS " + str(status["title"]) + " " + " ".join(f"{k}={v}" for k, v in status["counts"].items()))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(status, f, indent=1)
            f.write("\n")
    ok = not status["problems"]
    print("IMPORTS PASS" if ok else "IMPORTS FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
