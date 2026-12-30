#!/usr/bin/env python3
"""The behaviour check's table: validate a loom.behaviour-checks/1 JSON file and compile it to the loom.bcheck-rows/1
line form the gate reads (standard library only). Developer only.

    bcheck_table.py check TABLE.json
    bcheck_table.py compile TABLE.json -o ROWS [--native HEX]
    bcheck_table.py harness FUNCTIONS.json TABLE.json --out-dir DIR

`compile` writes one line per row, tolerance and signature (README, "The behaviour check (gate)"). `--native HEX`
stands in for every row whose native_sha256 is "auto" (a test that hashes its own native object); `check` accepts
"auto" rows as they are. `harness` writes
the gate harness's generated sources: bc_table.cpp (the function table: every function of FUNCTIONS.json with its
class, the binding of every override, the twin of every row) and bc_names.h (BC_A_<name> address, BC_F_<name> the
function symbol, BC_L_<name> the lifted body of an override).

Refused, as a usage error naming bcheck.table (exit 2): an unknown key, class, policy, write set or signature form,
a duplicate row or JSON key, a tolerance on a row that is not `presentation`, a `presentation` row without a
non-empty `presentation_reason` (why no gameplay code reads its result), and the parts later steps add (`live`,
walkers, memory and vector tolerances, and the row keys `capture`, `quality`, `opaque` and `may_write`). Prints "TABLE PASS rows=N signatures=M" or "TABLE FAIL bcheck.table <what>".
"""
import argparse
import json
import os
import re
import sys

SCHEMA, ROWS_SCHEMA, LAYOUT = "loom.behaviour-checks/1", "loom.bcheck-rows/1", "loom.ppu-ctx/1"
CLASSES = ("gameplay", "presentation", "render")
EXITS = ("abi", "strict", "custom")
RESULTS = ("r3", "r4", "f1", "f2", "f3", "f4", "v2")
GPR = re.compile(r"^r([0-9]|[12][0-9]|3[01])$")
FIELD = re.compile(r"^(r|f|v)([0-9]|[12][0-9]|3[01])$|^cr[0-7]$|^(lr|ctr|xer|fpscr|vscr|vrsave|thread_id)$")
FPR = re.compile(r"^f([0-9]|[12][0-9]|3[01])$")
KEY = re.compile(r"^(sys:(0|[1-9][0-9]*)|nid:0x[0-9A-F]{8}|fn:0x[0-9A-F]{8})$")
ADDR = re.compile(r"^0x[0-9A-Fa-f]{1,8}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ROW_KEYS = {"addr", "name", "class", "exit", "custom", "returns", "stack_slack", "write_set", "tolerance",
            "native_sha256", "fpscr_status_observable", "vscr_sat_observable", "presentation_reason"}
LATER_ROW_KEYS = ("capture", "quality", "opaque", "may_write")   # design keys of later steps: refused until built
SIG_KEYS = {"args", "results", "in", "out", "exhaustive", "opaque", "walker"}
TOL_KEYS = {"where", "as", "ulps", "why"}


class TableError(Exception):
    pass


def _pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise TableError(f"duplicate key {k}")
        out[k] = v
    return out


def loads(text):
    try:
        return json.loads(text, object_pairs_hook=_pairs)
    except ValueError as e:
        raise TableError(f"not JSON: {e}") from None


def _bool(where, v):
    if not isinstance(v, bool):
        raise TableError(f"{where} must be true or false")
    return v


def _ranges(where, v):
    if not isinstance(v, list):
        raise TableError(f"{where} must be a list")
    out = []
    for r in v:
        if not isinstance(r, dict) or set(r) != {"ptr", "len"}:
            raise TableError(f"{where}: each range is {{ptr, len}}")
        if not isinstance(r["ptr"], str) or not GPR.match(r["ptr"]):
            raise TableError(f"{where}: ptr {r['ptr']!r} is not a GPR")
        ln = r["len"]
        if isinstance(ln, bool) or not (isinstance(ln, int) and 0 < ln <= 0x100000 or isinstance(ln, str) and GPR.match(ln)):
            raise TableError(f"{where}: len {ln!r} is neither a GPR nor a positive constant")
        out.append((r["ptr"], str(ln)))
    return out


def _signature(key, s):
    if not KEY.match(key):
        raise TableError(f"signature key {key!r} is not sys:<n>, nid:0x%08X or fn:0x%08X")
    if not isinstance(s, dict):
        raise TableError(f"signature {key} must be an object")
    for k in s:
        if k not in SIG_KEYS:
            raise TableError(f"signature {key}: unknown key {k}")
    if "walker" in s:
        raise TableError(f"signature {key}: walkers are not built yet (a later step)")
    regs = {}
    for k in ("args", "results"):
        v = s.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and (GPR.match(x) if k == "args" else FIELD.match(x))
                                              for x in v):
            raise TableError(f"signature {key}: {k} must be a list of registers")
        regs[k] = v
    sig = {"args": regs["args"], "results": regs["results"], "in": _ranges(f"signature {key}: in", s.get("in", [])),
           "out": _ranges(f"signature {key}: out", s.get("out", [])),
           "exhaustive": _bool(f"signature {key}: exhaustive", s.get("exhaustive", False)), "kind": "-"}
    if "opaque" in s:
        if not key.startswith("fn:"):
            raise TableError(f"signature {key}: only a fn: callee can be opaque")
        _bool(f"signature {key}: opaque", s["opaque"])
    if key.startswith("fn:"):
        sig["kind"] = "opaque" if s.get("opaque") else "host"
    return sig


def _row(r, native):
    if not isinstance(r, dict):
        raise TableError("each row must be an object")
    for k in r:
        if k in LATER_ROW_KEYS:
            raise TableError(f"row {r.get('addr')}: {k} is a key of a later step (not built yet)")
        if k not in ROW_KEYS:
            raise TableError(f"row {r.get('addr')}: unknown key {k}")
    a = r.get("addr")
    if not isinstance(a, str) or not ADDR.match(a):
        raise TableError(f"row addr {a!r} is not a hex address")
    addr = int(a, 16)
    where = f"row 0x{addr:08X}"
    if not isinstance(r.get("name", ""), str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", r.get("name", "")):
        raise TableError(f"{where}: name must be an identifier")
    cls = r.get("class")
    if cls not in CLASSES:
        raise TableError(f"{where}: class {cls!r} is not one of {', '.join(CLASSES)}")
    ex = r.get("exit")
    if ex == "live":
        raise TableError(f"{where}: exit live is not available yet (a later step); use abi, strict or custom")
    if ex not in EXITS:
        raise TableError(f"{where}: exit {ex!r} is not one of {', '.join(EXITS)}")
    custom = r.get("custom", [])
    if not isinstance(custom, list) or not all(isinstance(x, str) and FIELD.match(x) for x in custom):
        raise TableError(f"{where}: custom must be a list of context field names")
    if ex == "custom" and not custom:
        raise TableError(f"{where}: exit custom needs the custom field list")
    if ex != "custom" and custom:
        raise TableError(f"{where}: a custom field list needs exit custom")
    returns = r.get("returns", list(RESULTS))
    if not isinstance(returns, list) or not returns or not all(x in RESULTS for x in returns):
        raise TableError(f"{where}: returns must be a non-empty list from {', '.join(RESULTS)}")
    slack = r.get("stack_slack", 4096)
    if isinstance(slack, bool) or not isinstance(slack, int) or not 0 <= slack <= 1 << 20:
        raise TableError(f"{where}: stack_slack must be an integer from 0 to 1 MiB")
    ws = r.get("write_set", "final")
    if ws not in ("final", "strict"):
        raise TableError(f"{where}: write_set {ws!r} is not final or strict")
    tols = r.get("tolerance", [])
    if not isinstance(tols, list):
        raise TableError(f"{where}: tolerance must be a list")
    if tols and cls != "presentation":
        raise TableError(f"{where}: a tolerance on a {cls} row (tolerances belong on presentation rows only)")
    tol = []
    for t in tols:
        if not isinstance(t, dict):
            raise TableError(f"{where}: each tolerance is an object")
        for k in t:
            if k not in TOL_KEYS:
                raise TableError(f"{where}: tolerance: unknown key {k} (only ulps is built yet)")
        if not isinstance(t.get("where"), str) or not FPR.match(t["where"]):
            raise TableError(f"{where}: tolerance where {t.get('where')!r} is not an FPR (vector and memory "
                             "tolerances are a later step)")
        if t.get("as") not in ("f64", "f32"):
            raise TableError(f"{where}: tolerance as {t.get('as')!r} is not f64 or f32")
        u = t.get("ulps")
        if isinstance(u, bool) or not isinstance(u, int) or not 0 <= u <= 1 << 20:
            raise TableError(f"{where}: tolerance needs ulps, an integer")
        tol.append((t["where"], t["as"], u))
    reason = r.get("presentation_reason")
    if cls == "presentation":
        if not isinstance(reason, str) or not reason.strip():
            raise TableError(f"{where}: a presentation row needs a non-empty presentation_reason (why no gameplay "
                             "code reads its result)")
    elif reason is not None:
        raise TableError(f"{where}: presentation_reason only belongs on a presentation row")
    nat = r.get("native_sha256")
    if nat == "auto" and native is not None:
        nat = native
    if not isinstance(nat, str) or not HEX64.match(nat):
        raise TableError(f"{where}: native_sha256 must be 64 lowercase hex digits")
    return {"addr": addr, "name": r.get("name", ""), "class": cls, "exit": ex, "custom": custom, "returns": returns,
            "slack": slack, "writeset": ws, "tol": tol, "native": nat,
            "fpscr_status": int(_bool(f"{where}: fpscr_status_observable", r.get("fpscr_status_observable", False))),
            "vscr_sat": int(_bool(f"{where}: vscr_sat_observable", r.get("vscr_sat_observable", False)))}


def validate(t, native=None):
    """(rows, signatures) of a loaded table, or TableError naming the first defect."""
    if not isinstance(t, dict):
        raise TableError("the table must be an object")
    for k in t:
        if k not in ("schema", "ctx_layout", "rows", "signatures"):
            raise TableError(f"unknown key {k}")
    if t.get("schema") != SCHEMA:
        raise TableError(f"schema must be {SCHEMA}")
    if t.get("ctx_layout") != LAYOUT:
        raise TableError(f"ctx_layout must be {LAYOUT}")
    if native is not None and not HEX64.match(native):
        raise TableError("--native must be 64 lowercase hex digits")
    rows, seen = [], set()
    if not isinstance(t.get("rows"), list):
        raise TableError("rows must be a list")
    for r in t["rows"]:
        row = _row(r, native)
        if row["addr"] in seen:
            raise TableError(f"duplicate row 0x{row['addr']:08X}")
        seen.add(row["addr"])
        rows.append(row)
    sigs = t.get("signatures", {})
    if not isinstance(sigs, dict):
        raise TableError("signatures must be an object")
    return rows, {k: _signature(k, v) for k, v in sigs.items()}


def compile_rows(rows, sigs):
    lines = [ROWS_SCHEMA]
    for r in rows:
        lines.append(f"row addr=0x{r['addr']:08X} class={r['class']} exit={r['exit']} slack={r['slack']} "
                     f"writeset={r['writeset']} fpscr_status={r['fpscr_status']} vscr_sat={r['vscr_sat']} "
                     f"native={r['native']} returns={','.join(r['returns'])} custom={','.join(r['custom']) or '-'}")
        for where, kind, ulps in r["tol"]:
            lines.append(f"tol addr=0x{r['addr']:08X} where={where} as={kind} ulps={ulps}")
    for key in sorted(sigs):
        s = sigs[key]
        rng = lambda v: ",".join(f"{p}:{n}" for p, n in v) or "-"  # noqa: E731
        lines.append(f"sig key={key} args={','.join(s['args']) or '-'} results={','.join(s['results']) or '-'} "
                     f"in={rng(s['in'])} out={rng(s['out'])} exhaustive={int(s['exhaustive'])} kind={s['kind']}")
    return lines


def harness_sources(funcs, rows, sigs):
    """(bc_table.cpp, bc_names.h) for a gate harness over the lift of FUNCTIONS."""
    by_addr = {}
    for f in funcs:
        by_addr[int(f["start"], 16)] = f["name"]
    twins = {r["addr"]: r["name"] or by_addr.get(r["addr"]) for r in rows}
    callees = {int(k[3:], 16): s["kind"] for k, s in sigs.items() if k.startswith("fn:")}
    for a in list(twins) + list(callees):
        if a not in by_addr:
            raise TableError(f"0x{a:08X} is a row or fn: callee but not a function of the program")
    overrides = set(twins) | set(callees)
    cpp = ["/* Generated by bcheck_table.py harness: the gate's function table. Do not edit. */",
           '#include "ppu_recomp.h"', '#include "ppu_overrides.h"', '#include "pk_bc.h"', ""]
    cpp += [f'extern "C" void twin_{twins[a]}(ppu_context* ctx);' for a in sorted(twins)]
    cpp += ['extern "C" void twin_noop(ppu_context* ctx);', ""]
    cpp += [f"void func_{a:08X}(ppu_context* ctx) {{ pkbc::bound_call(0x{a:08X}u, ctx); }}" for a in sorted(overrides)]
    cpp += ["", "const pkbc::FnEntry pkbc_fn_table[] = {"]
    for a in sorted(by_addr):
        sym = f"func_{a:08X}"
        if a in callees:
            cls = "pkbc::FN_OPAQUE" if callees[a] == "opaque" else "pkbc::FN_HOST"
            cpp.append(f"    {{0x{a:08X}u, (void*){sym}, {cls}, nullptr, nullptr}},")
        elif a in twins:
            cpp.append(f"    {{0x{a:08X}u, (void*){sym}, pkbc::FN_LIFTED, (pkbc::Body){sym}__lifted, "
                       f"(pkbc::Body)twin_{twins[a]}}},")
        else:
            cpp.append(f"    {{0x{a:08X}u, (void*){sym}, pkbc::FN_LIFTED, (pkbc::Body){sym}, nullptr}},")
    cpp += ["};", "const size_t pkbc_fn_count = sizeof pkbc_fn_table / sizeof pkbc_fn_table[0];",
            "const pkbc::Body pkbc_noop_body = (pkbc::Body)twin_noop;", "",
            "/* The lift's switch set, named in each result: -DPKBC_SWITCHES='\"production\"' for the production build. */",
            "#ifndef PKBC_SWITCHES", '#define PKBC_SWITCHES "check"', "#endif",
            'extern "C" const char* const pkbc_lift_switches = PKBC_SWITCHES;', "",
            "int main(int argc, char** argv) { return pkbc::gate_main(argc, argv); }", ""]
    names = ["/* Generated by bcheck_table.py harness: function names for the native bodies. Do not edit. */",
             "#pragma once"]
    for a in sorted(by_addr):
        n = by_addr[a]
        names += [f"#define BC_A_{n} 0x{a:08X}u", f"#define BC_F_{n} func_{a:08X}"]
        if a in overrides:
            names.append(f"#define BC_L_{n} func_{a:08X}__lifted")
    return "\n".join(cpp) + "\n", "\n".join(names) + "\n"


def _load(path):
    with open(path, encoding="utf-8") as f:
        return loads(f.read())


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bcheck_table.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("check")
    c.add_argument("table")
    c = sub.add_parser("compile")
    c.add_argument("table")
    c.add_argument("-o", dest="out", required=True)
    c.add_argument("--native")
    c = sub.add_parser("harness")
    c.add_argument("functions")
    c.add_argument("table")
    c.add_argument("--out-dir", required=True)
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    if not args.cmd:
        ap.print_usage(sys.stderr)
        return 2
    try:
        if args.cmd == "harness":
            with open(args.functions, encoding="utf-8") as f:
                funcs = json.load(f)
            rows, sigs = validate(_load(args.table), native="0" * 64)
            cpp, names = harness_sources(funcs, rows, sigs)
            os.makedirs(args.out_dir, exist_ok=True)
            for name, text in (("bc_table.cpp", cpp), ("bc_names.h", names)):
                with open(os.path.join(args.out_dir, name), "w", encoding="utf-8") as f:
                    f.write(text)
            print(f"HARNESS PASS functions={len(funcs)} rows={len(rows)} {args.out_dir}")
            return 0
        # `check` takes "auto" rows as they stand (the hash comes at compile time); `compile` needs --native for them
        native = "0" * 64 if args.cmd == "check" else args.native
        rows, sigs = validate(_load(args.table), native=native)
        if args.cmd == "compile":
            tmp = args.out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(compile_rows(rows, sigs)) + "\n")
            os.replace(tmp, args.out)
    except (TableError, OSError) as e:
        print(f"TABLE FAIL bcheck.table {e}")
        return 2
    print(f"TABLE PASS rows={len(rows)} signatures={len(sigs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
