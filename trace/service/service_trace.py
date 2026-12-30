#!/usr/bin/env python3
"""Service traces: a port's native service calls against a reference recording of the same synthetic contract, and
the first boot blocker. Standard library only; it reads two trace files and runs nothing.

    service_trace.py check TRACE
    service_trace.py compare --native TRACE --reference TRACE
                     [--static STATUS.json --static-build BUILD [--static-run RUN]] [--json OUT] [--quiet]

A trace ("loom.service/1", JSON lines) is a header, per-thread events and a manifest. Each service call is an enter
event before dispatch, then one completion on the same thread: return, fault, missing_service or unsupported. Raw
pointers and handles are bound to logical identities per run (the event that created them and their kind), so two
runs with different addresses compare equal when they do the same thing. The reader refuses anything malformed or
unknown (exit 2). The README holds the full schema.

compare walks each thread's stream position by position, with no resynchronisation, and reports the first divergence
(the operation, its sequence number, the call before it that matched, and the typed argument or byte delta) before it
counts later ones. The result is one of:
  pass                 the streams match, both runs end as the header expects, no static gap;
  static_gap           the streams match, but the import status (--static) lists a missing import or syscall;
  observed_blocker     the first divergence is the native run reaching a missing_service or unsupported event;
  contract_divergence  a handler gave another status, result, output byte, argument or event;
  stall                the native run ended on its progress budget with every recorded event matching;
  inconclusive         the observation can't be trusted: a dropped or duplicated event, a missing manifest, an
                       unknown size, a sampled prefix, an unmapped pointer, or a report from another build or run.
Exit 0 for pass, 1 for anything else, 2 for invalid input. The last line is SERVICE PASS or SERVICE FAIL <result>.
"""
import argparse
import hashlib
import heapq
import json
import re
import sys

SCHEMA = "loom.service/1"
REPORT = "loom.service-report/1"
STATUS = "loom.import-status/1"
TERMINALS = ("exit", "fault", "missing_service", "unsupported", "stall")
COMPLETIONS = ("return", "fault", "missing_service", "unsupported")
INTS = {"u8": (8, False), "u16": (16, False), "u32": (32, False), "u64": (64, False),
        "i8": (8, True), "i16": (16, True), "i32": (32, True), "i64": (64, True)}
FLOATS = {"f32": 32, "f64": 64}
HANDLE_BITS = 32
THREAD = re.compile(r"main(?:/[1-9][0-9]*)*")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:+-]{0,127}")
TEXT = re.compile(r"[A-Za-z0-9_ .,:;()/+-]{1,200}")
SERVICE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\.[A-Za-z_][A-Za-z0-9_]{0,63}")

EVENTS = {
    "milestone": ({"name"}, set()),
    "enter": ({"call", "module", "operation", "args"}, {"nid", "syscall"}),
    "return": ({"call", "result"}, {"outputs", "creates", "retires"}),
    "fault": ({"call", "reason"}, set()),
    "missing_service": ({"call"}, {"nid", "syscall"}),
    "unsupported": ({"call", "reason"}, set()),
    "spawn": ({"child"}, set()),
    "exit": (set(), set()),
    "join": ({"child"}, set()),
    "lock": ({"object", "order"}, set()),
    "unlock": ({"object", "order"}, set()),
    "signal": ({"object", "edge"}, set()),
    "wait": ({"object", "edge"}, set()),
}


class Invalid(Exception):
    """Malformed or unknown input: exit 2."""


# ---------------------------------------------------------------------------------------------------- strict reading

def _obj(v, required, optional, where):
    if not isinstance(v, dict):
        raise Invalid(f"{where}: not an object")
    missing = sorted(set(required) - set(v))
    extra = sorted(set(v) - set(required) - set(optional))
    if missing:
        raise Invalid(f"{where}: missing {', '.join(missing)}")
    if extra:
        raise Invalid(f"{where}: unknown field {', '.join(extra)}")
    return v


def _str(v, where, pattern=WORD):
    if not isinstance(v, str) or not pattern.fullmatch(v):
        raise Invalid(f"{where}: {v!r} is not a valid name")
    return v


def _int(v, where, lo=0, hi=None):
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or (hi is not None and v > hi):
        raise Invalid(f"{where}: {v!r} is not an integer in {lo}..{'' if hi is None else hi}")
    return v


def _hex(v, bits, where):
    """A fixed-width hex value: 0x and exactly bits/4 digits."""
    if not isinstance(v, str) or not re.fullmatch(r"0x[0-9a-fA-F]{%d}" % (bits // 4), v):
        raise Invalid(f"{where}: {v!r} is not 0x followed by {bits // 4} hex digits")
    return int(v, 16)


def _bytes(v, where):
    if not isinstance(v, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", v):
        raise Invalid(f"{where}: {v!r} is not hex bytes")
    return bytes.fromhex(v)


def _no_dupes(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise Invalid(f"field {k!r} given twice")
        out[k] = v
    return out


def _no_const(name):
    raise Invalid(f"{name} is not JSON")


def _loads(text, where):
    try:
        return json.loads(text, object_pairs_hook=_no_dupes, parse_constant=_no_const)
    except Invalid as e:
        raise Invalid(f"{where}: {e}") from None
    except ValueError as e:
        raise Invalid(f"{where}: not JSON ({e.msg})") from None


def parse_value(v, pw, where, result=False):
    """A typed argument or result. Integers up to 32 bits are JSON numbers, 64-bit ones fixed-width hex (two's
    complement when signed); floats are their bits in hex; pointers and handles are raw values in hex."""
    t = v.get("type") if isinstance(v, dict) else None
    if t in INTS:
        _obj(v, {"type", "value"}, set(), where)
        bits, signed = INTS[t]
        if bits == 64:
            _hex(v["value"], 64, f"{where} value")
            return {"type": t, "value": v["value"].lower()}
        lo, hi = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, (1 << bits) - 1)
        return {"type": t, "value": _int(v["value"], f"{where} value", lo, hi)}
    if t in FLOATS:
        _obj(v, {"type", "bits"}, set(), where)
        _hex(v["bits"], FLOATS[t], f"{where} bits")
        return {"type": t, "bits": v["bits"].lower()}
    if t == "ptr":
        _obj(v, {"type", "raw"}, set(), where)
        return {"type": "ptr", "raw": _hex(v["raw"], pw, f"{where} raw")}
    if t == "handle":
        _obj(v, {"type", "kind", "raw"}, set(), where)
        return {"type": "handle", "kind": _str(v["kind"], f"{where} kind", NAME),
                "raw": _hex(v["raw"], HANDLE_BITS, f"{where} raw")}
    if t == "void" and result:
        _obj(v, {"type"}, set(), where)
        return {"type": "void"}
    raise Invalid(f"{where}: unknown value type {t!r}")


def parse_header(rec):
    where = "header"
    _obj(rec, {"type", "schema", "byte_order", "pointer_width", "fixture", "build", "run", "scenario", "seed",
               "bounds", "expect", "capture"}, {"provenance", "invalid", "regions", "handles"}, where)
    if rec["schema"] != SCHEMA:
        raise Invalid(f"header: schema {rec['schema']!r} is not {SCHEMA}")
    if rec["byte_order"] not in ("big", "little"):
        raise Invalid(f"header: byte_order {rec['byte_order']!r} is not big or little")
    if rec["pointer_width"] not in (32, 64) or isinstance(rec["pointer_width"], bool):
        raise Invalid(f"header: pointer_width {rec['pointer_width']!r} is not 32 or 64")
    pw = rec["pointer_width"]
    h = {"byte_order": rec["byte_order"], "pointer_width": pw}
    for k in ("fixture", "build", "run", "scenario"):
        h[k] = _str(rec[k], f"header {k}")
    if not isinstance(rec["seed"], str) or not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", rec["seed"]):
        raise Invalid(f"header: seed {rec['seed']!r} is not 0x and 1 to 16 hex digits")
    h["seed"] = int(rec["seed"], 16)
    b = _obj(rec["bounds"], {"max_output_bytes"}, {"services"}, "header bounds")
    services = b.get("services", {})
    if not isinstance(services, dict):
        raise Invalid("header bounds services: not an object")
    h["bounds"] = {"max_output_bytes": _int(b["max_output_bytes"], "header bounds max_output_bytes", 1),
                   "services": {_str(k, "header bounds service", SERVICE): _int(n, f"header bounds {k}", 1)
                                for k, n in services.items()}}
    e = _obj(rec["expect"], {"terminal", "milestone"}, set(), "header expect")
    if e["terminal"] not in TERMINALS:
        raise Invalid(f"header expect: terminal {e['terminal']!r} is not one of {', '.join(TERMINALS)}")
    h["expect"] = {"terminal": e["terminal"],
                   "milestone": None if e["milestone"] is None else _str(e["milestone"], "header expect milestone",
                                                                         NAME)}
    c = _obj(rec["capture"], {"outputs", "guards"}, set(), "header capture")
    if c["outputs"] not in ("full", "sampled") or not isinstance(c["guards"], bool):
        raise Invalid("header capture: outputs is full or sampled, guards true or false")
    h["capture"] = {"outputs": c["outputs"], "guards": c["guards"]}
    inv = _obj(rec.get("invalid", {}), set(), {"ptr", "handle"}, "header invalid")
    h["invalid_ptr"] = {_hex(x, pw, "header invalid ptr") for x in _list(inv.get("ptr", []), "header invalid ptr")}
    h["invalid_handle"] = {_hex(x, HANDLE_BITS, "header invalid handle")
                           for x in _list(inv.get("handle", []), "header invalid handle")}
    if 0 in h["invalid_ptr"]:
        raise Invalid("header invalid ptr: 0 is the null pointer, not an invalid sentinel")
    h["regions"], h["handles"], ids = [], [], set()
    for i, r in enumerate(_list(rec.get("regions", []), "header regions")):
        _obj(r, {"id", "raw", "size"}, set(), f"header region {i}")
        rid, raw, size = _str(r["id"], f"header region {i} id"), _hex(r["raw"], pw, f"header region {i} raw"), \
            _int(r["size"], f"header region {i} size", 1)
        if raw + size > 1 << pw or rid in ids:
            raise Invalid(f"header region {i}: past the address space or a repeated id")
        ids.add(rid)
        h["regions"].append({"id": rid, "raw": raw, "size": size})
    for i, r in enumerate(_list(rec.get("handles", []), "header handles")):
        _obj(r, {"id", "kind", "raw"}, set(), f"header handle {i}")
        rid = _str(r["id"], f"header handle {i} id")
        if rid in ids:
            raise Invalid(f"header handle {i}: repeated id")
        ids.add(rid)
        h["handles"].append({"id": rid, "kind": _str(r["kind"], f"header handle {i} kind", NAME),
                             "raw": _hex(r["raw"], HANDLE_BITS, f"header handle {i} raw")})
    prov = rec.get("provenance", {})
    if not isinstance(prov, dict):
        raise Invalid("header provenance: not an object")
    h["provenance"] = {_str(k, "header provenance key"): _str(v, f"header provenance {k}", TEXT)
                       for k, v in prov.items()}
    return h


def _list(v, where):
    if not isinstance(v, list):
        raise Invalid(f"{where}: not a list")
    return v


def parse_output(o, pw, guards, where):
    _obj(o, {"arg", "capacity"}, {"defined", "before", "after", "guard", "terminator", "sampled", "pointers",
                                  "size_from", "changes"}, where)
    out = {"arg": _int(o["arg"], f"{where} arg"), "capacity": o["capacity"]}
    if o["capacity"] is None:
        if set(o) - {"arg", "capacity"}:
            raise Invalid(f"{where}: an output of unknown size carries no bytes")
        return out
    cap = _int(o["capacity"], f"{where} capacity")
    for k in ("defined", "before", "after"):
        if k not in o:
            raise Invalid(f"{where}: missing {k}")
    sampled = o.get("sampled")
    if sampled is not None:
        _int(sampled, f"{where} sampled", 0, cap - 1 if cap else 0)
        if sampled >= cap:
            raise Invalid(f"{where}: sampled {sampled} is not less than the capacity {cap}")
    length = cap if sampled is None else sampled
    before, after = _bytes(o["before"], f"{where} before"), _bytes(o["after"], f"{where} after")
    if len(before) != length or len(after) != length:
        raise Invalid(f"{where}: before and after hold {len(before)} and {len(after)} bytes, not {length}")
    defined, end = [], 0
    for r in _list(o["defined"], f"{where} defined"):
        if not isinstance(r, list) or len(r) != 2:
            raise Invalid(f"{where} defined: {r!r} is not [start, end]")
        s, e = _int(r[0], f"{where} defined"), _int(r[1], f"{where} defined")
        if not end <= s < e <= cap:
            raise Invalid(f"{where} defined: [{s}, {e}] is empty, unsorted, overlapping or past the capacity {cap}")
        defined.append((s, e))
        end = e
    out.update(sampled=sampled, before=before, after=after, defined=defined)
    if "guard" in o:
        g = _obj(o["guard"], {"before", "after"}, set(), f"{where} guard")
        gb, ga = _bytes(g["before"], f"{where} guard before"), _bytes(g["after"], f"{where} guard after")
        if not gb or len(gb) != len(ga):
            raise Invalid(f"{where} guard: before and after are empty or of different lengths")
        out["guard"] = (gb, ga)
    elif guards:
        raise Invalid(f"{where}: the header declares guard regions but this output has none")
    if "terminator" in o and o["terminator"] != "nul":
        raise Invalid(f"{where}: terminator {o['terminator']!r} is not nul")
    out["terminator"] = o.get("terminator")
    width, last = pw // 8, 0
    out["pointers"] = []
    for p in _list(o.get("pointers", []), f"{where} pointers"):
        _int(p, f"{where} pointers")
        if p < last or p + width > cap or not any(s <= p and p + width <= e for s, e in defined):
            raise Invalid(f"{where} pointers: offset {p} is unsorted, overlapping or outside the defined bytes")
        out["pointers"].append(p)
        last = p + width
    out["size_from"] = [_int(a, f"{where} size_from") for a in _list(o.get("size_from", []), f"{where} size_from")]
    if "changes" in o:
        given = []
        for c in _list(o["changes"], f"{where} changes"):
            _obj(c, {"offset", "bytes"}, set(), f"{where} change")
            given.append({"offset": _int(c["offset"], f"{where} change offset"),
                          "bytes": _bytes(c["bytes"], f"{where} change bytes").hex()})
        if given != changes(before, after):
            raise Invalid(f"{where}: changes do not match before and after")
    return out


def changes(before, after):
    """The changed spans of after against before: [{offset, bytes}]."""
    out, i = [], 0
    while i < len(after):
        if after[i] != before[i]:
            j = i
            while j < len(after) and after[j] != before[j]:
                j += 1
            out.append({"offset": i, "bytes": after[i:j].hex()})
            i = j
        else:
            i += 1
    return out


def parse_event(rec, h, where):
    kind = rec.get("type")
    if kind not in EVENTS:
        raise Invalid(f"{where}: unknown record type {kind!r}")
    req, opt = EVENTS[kind]
    _obj(rec, req | {"type", "thread", "seq"}, opt, where)
    ev = {"type": kind, "thread": _str(rec["thread"], f"{where} thread", THREAD), "seq": _int(rec["seq"],
                                                                                            f"{where} seq", 1)}
    where = f"{where} ({ev['thread']}:{ev['seq']})"
    pw = h["pointer_width"]
    if "call" in rec:
        ev["call"] = _str(rec["call"], f"{where} call")
    if kind == "milestone":
        ev["name"] = _str(rec["name"], f"{where} name", NAME)
    elif kind == "enter":
        ev["module"] = _str(rec["module"], f"{where} module", NAME)
        ev["operation"] = _str(rec["operation"], f"{where} operation", NAME)
        ev["args"] = [parse_value(a, pw, f"{where} arg {i}") for i, a in enumerate(_list(rec["args"], where))]
    elif kind == "return":
        ev["result"] = parse_value(rec["result"], pw, f"{where} result", result=True)
        ev["outputs"] = [parse_output(o, pw, h["capture"]["guards"], f"{where} output {i}")
                         for i, o in enumerate(_list(rec.get("outputs", []), where))]
        ev["creates"] = []
        for i, c in enumerate(_list(rec.get("creates", []), f"{where} creates")):
            w = f"{where} create {i}"
            if isinstance(c, dict) and c.get("what") == "region":
                _obj(c, {"what", "kind", "raw", "size"}, set(), w)
                raw, size = _hex(c["raw"], pw, f"{w} raw"), _int(c["size"], f"{w} size", 1)
                if raw == 0 or raw + size > 1 << pw:
                    raise Invalid(f"{w}: a region at null or past the address space")
                ev["creates"].append({"what": "region", "kind": _str(c["kind"], f"{w} kind", NAME), "raw": raw,
                                      "size": size})
            elif isinstance(c, dict) and c.get("what") == "handle":
                _obj(c, {"what", "kind", "raw"}, set(), w)
                ev["creates"].append({"what": "handle", "kind": _str(c["kind"], f"{w} kind", NAME),
                                      "raw": _hex(c["raw"], HANDLE_BITS, f"{w} raw")})
            else:
                raise Invalid(f"{w}: what is region or handle")
        ev["retires"] = []
        for i, c in enumerate(_list(rec.get("retires", []), f"{where} retires")):
            w = f"{where} retire {i}"
            if isinstance(c, dict) and c.get("what") == "region":
                _obj(c, {"what", "raw"}, set(), w)
                ev["retires"].append({"what": "region", "raw": _hex(c["raw"], pw, f"{w} raw")})
            elif isinstance(c, dict) and c.get("what") == "handle":
                _obj(c, {"what", "kind", "raw"}, set(), w)
                ev["retires"].append({"what": "handle", "kind": _str(c["kind"], f"{w} kind", NAME),
                                      "raw": _hex(c["raw"], HANDLE_BITS, f"{w} raw")})
            else:
                raise Invalid(f"{w}: what is region or handle")
    elif kind in ("fault", "unsupported"):
        ev["reason"] = _str(rec["reason"], f"{where} reason", TEXT)
    elif kind in ("spawn", "join"):
        ev["child"] = _str(rec["child"], f"{where} child", THREAD)
    elif kind == "exit" and ev["thread"] == "main":
        raise Invalid(f"{where}: main has no exit event; the manifest's terminal ends the run")
    elif kind in ("lock", "unlock", "signal", "wait"):
        obj = parse_value(rec["object"], pw, f"{where} object")
        if obj["type"] != "handle":
            raise Invalid(f"{where}: a synchronisation object is a handle")
        ev["object"] = obj
        key = "order" if kind in ("lock", "unlock") else "edge"
        ev[key] = _int(rec[key], f"{where} {key}", 1)
    if kind in ("enter", "missing_service"):
        if "nid" in rec:
            ev["nid"] = _hex(rec["nid"], 32, f"{where} nid")
        if "syscall" in rec:
            ev["syscall"] = _int(rec["syscall"], f"{where} syscall", 0, 1023)
    return ev


def parse_manifest(rec):
    _obj(rec, {"type", "run", "threads", "terminal"}, set(), "manifest")
    threads = rec["threads"]
    if not isinstance(threads, dict) or not threads:
        raise Invalid("manifest threads: not a non-empty object")
    out = {"run": _str(rec["run"], "manifest run"), "threads": {}}
    for tid, t in threads.items():
        _str(tid, "manifest thread", THREAD)
        _obj(t, {"events", "drops", "digest"}, set(), f"manifest thread {tid}")
        if not isinstance(t["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", t["digest"]):
            raise Invalid(f"manifest thread {tid}: digest is not a lower-case SHA-256")
        out["threads"][tid] = {"events": _int(t["events"], f"manifest thread {tid} events"),
                               "drops": _int(t["drops"], f"manifest thread {tid} drops"), "digest": t["digest"]}
    term = _obj(rec["terminal"], {"reason"}, set(), "manifest terminal")
    if term["reason"] not in TERMINALS:
        raise Invalid(f"manifest terminal: reason {term['reason']!r} is not one of {', '.join(TERMINALS)}")
    out["terminal"] = term["reason"]
    return out


def canonical(rec):
    return json.dumps(rec, sort_keys=True, separators=(",", ":"))


def read_trace(path):
    """{header, events: [event], records: {thread: [(seq, canonical line)]}, manifest or None}."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise Invalid(f"{path}: {e}") from None
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise Invalid(f"{path}: empty")
    recs = []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            raise Invalid(f"line {n}: blank")
        rec = _loads(line, f"line {n}")
        if not isinstance(rec, dict):
            raise Invalid(f"line {n}: not an object")
        recs.append((n, rec))
    if recs[0][1].get("type") != "header":
        raise Invalid("line 1: the first record is not the header")
    header = parse_header(recs[0][1])
    manifest = None
    if recs[-1][1].get("type") == "manifest" and len(recs) > 1:
        manifest = parse_manifest(recs[-1][1])
        recs = recs[:-1]
    events, records = [], {}
    for n, rec in recs[1:]:
        if rec.get("type") in ("header", "manifest"):
            raise Invalid(f"line {n}: a second {rec.get('type')}")
        ev = parse_event(rec, header, f"line {n}")
        events.append(ev)
        records.setdefault(ev["thread"], []).append((ev["seq"], canonical(rec)))
    calls = {e["call"]: e for e in events if e["type"] == "enter"}
    for e in events:
        enter = calls.get(e.get("call")) if e["type"] == "return" else None
        for k, o in enumerate(e["outputs"] if enter else []):
            where = f"{pos(e['thread'], e['seq'])} output {k}"
            if o["arg"] >= len(enter["args"]) or enter["args"][o["arg"]]["type"] != "ptr":
                raise Invalid(f"{where}: arg {o['arg']} is not a pointer argument of its call")
            for a in o.get("size_from", []):
                if a >= len(enter["args"]) or enter["args"][a]["type"] not in INTS:
                    raise Invalid(f"{where}: size_from names arg {a}, which is not an integer argument")
    return {"header": header, "events": events, "records": records, "manifest": manifest}


# ------------------------------------------------------------------------------------------------- one run, analysed

def thread_key(tid):
    return tuple(int(p) for p in tid.split("/")[1:])


def pos(tid, seq):
    return f"{tid}:{seq}"


class Run:
    """One trace, checked as a stream and normalised: raw values bound to logical identities."""

    def __init__(self, trace, name):
        self.name, self.h, self.manifest = name, trace["header"], trace["manifest"]
        self.problems = []      # observation problems: the run can't be compared
        self.issues = {}        # (tid, idx) -> {"violation": [...], "inconclusive": [...]}
        self.threads = {}
        self.norm = {}
        self.outstanding = []
        self.checked = {"calls": 0, "outputs": 0, "defined_bytes": 0, "sentinel_bytes": 0, "guard_bytes": 0}
        for ev in trace["events"]:
            self.threads.setdefault(ev["thread"], []).append(ev)
        for evs in self.threads.values():
            evs.sort(key=lambda e: e["seq"])
        self.order = sorted(self.threads, key=thread_key)
        self.terminal = self.manifest["terminal"] if self.manifest else None
        if self._stream(trace) and self._structure() and self._happens_before():
            self._normalise()
            self._terminal()

    def problem(self, text):
        self.problems.append(text)

    def issue(self, node, kind, text):
        self.issues.setdefault(node, {"violation": [], "inconclusive": []})[kind].append(text)

    # -- the stream: sequences, the manifest's counts, losses and digests
    def _stream(self, trace):
        ok = True
        for tid in self.order:
            seqs = [e["seq"] for e in self.threads[tid]]
            for i, s in enumerate(seqs):
                if i and s == seqs[i - 1]:
                    self.problem(f"thread {tid}: seq {s} appears twice")
                    ok = False
                    break
                if s != i + 1:
                    self.problem(f"thread {tid}: seq {i + 1} is missing (the stream jumps to {s})")
                    ok = False
                    break
        m = self.manifest
        if m is None:
            self.problem("incomplete: no manifest (the recording ended before its footer)")
            return False
        if m["run"] != self.h["run"]:
            self.problem(f"the manifest is from run {m['run']}, the header from run {self.h['run']}")
            ok = False
        for tid in sorted(set(m["threads"]) | set(self.threads), key=thread_key):
            got = len(self.threads.get(tid, []))
            t = m["threads"].get(tid)
            if t is None:
                self.problem(f"thread {tid}: {got} events but the manifest does not list it")
                ok = False
                continue
            if t["drops"]:
                self.problem(f"thread {tid}: the producer dropped {t['drops']} event(s)")
                ok = False
            if t["events"] != got:
                self.problem(f"thread {tid}: {got} events received, the producer counted {t['events']}")
                ok = False
            elif ok:
                lines = [line for _, line in sorted(trace["records"].get(tid, []))]
                if hashlib.sha256("\n".join(lines).encode()).hexdigest() != t["digest"]:
                    self.problem(f"thread {tid}: the events do not match the manifest's digest")
                    ok = False
        return ok

    # -- threads, calls and synchronisation as declared
    def _structure(self):
        ok = True
        if "main" not in self.threads:
            self.problem("no main thread")
            return False
        self.spawned, self.enters, calls = {}, {}, set()
        for tid in self.order:
            n = 0
            for i, e in enumerate(self.threads[tid]):
                if e["type"] == "spawn":
                    n += 1
                    if e["child"] != f"{tid}/{n}" or e["child"] in self.spawned:
                        self.problem(f"{pos(tid, e['seq'])}: spawn names {e['child']}, not {tid}/{n}")
                        ok = False
                    self.spawned[e["child"]] = (tid, i)
                if e["type"] == "exit" and i != len(self.threads[tid]) - 1:
                    self.problem(f"{pos(tid, e['seq'])}: events after the thread's exit")
                    ok = False
        for tid in self.order:
            if tid != "main" and tid not in self.spawned:
                self.problem(f"thread {tid} has a stream but was never spawned")
                ok = False
        for child in sorted(self.spawned, key=thread_key):
            if child not in self.threads:
                self.problem(f"spawned thread {child} has no stream")
                ok = False
        joined = set()
        for tid in self.order:
            open_call = None
            for i, e in enumerate(self.threads[tid]):
                p = pos(tid, e["seq"])
                if e["type"] == "join":
                    c = self.threads.get(e["child"])
                    if self.spawned.get(e["child"], (None,))[0] != tid or e["child"] in joined:
                        self.problem(f"{p}: joins {e['child']}, which is not its own unjoined child")
                        ok = False
                    elif not c or c[-1]["type"] != "exit":
                        self.problem(f"{p}: joins {e['child']}, whose stream has no exit")
                        ok = False
                    joined.add(e["child"])
                if e["type"] == "enter":
                    if open_call is not None:
                        self.problem(f"{p}: enters {e['call']} while {open_call[1]['call']} is open")
                        ok = False
                    if e["call"] in calls:
                        self.problem(f"{p}: call id {e['call']} is used twice")
                        ok = False
                    calls.add(e["call"])
                    open_call = (i, e)
                elif e["type"] in COMPLETIONS:
                    if open_call is None or open_call[1]["call"] != e["call"]:
                        self.problem(f"{p}: {e['type']} of {e['call']}, which is not the open call")
                        ok = False
                        continue
                    self.enters[(tid, i)] = open_call
                    open_call = None
            if open_call is not None:
                if self.terminal == "stall":
                    self.outstanding.append({"thread": tid, "entered_at": open_call[1]["seq"],
                                             "operation": f"{open_call[1]['module']}.{open_call[1]['operation']}"})
                else:
                    self.problem(f"{pos(tid, open_call[1]['seq'])}: call {open_call[1]['call']} never completes")
                    ok = False
            if (self.terminal == "exit" and tid != "main" and self.threads[tid]
                    and self.threads[tid][-1]["type"] != "exit"):
                self.problem(f"thread {tid} does not end with exit")
                ok = False
        return ok

    def _happens_before(self):
        """Program order, spawn, join, signal to wait and unlock to the next lock; a cycle is a problem. Vector
        clocks give happens-before between any two events."""
        preds = {}
        nodes = [(tid, i) for tid in self.order for i in range(len(self.threads[tid]))]
        for tid, i in nodes:
            preds[(tid, i)] = [(tid, i - 1)] if i else []
        for child, (tid, i) in self.spawned.items():
            if self.threads.get(child):
                preds[(child, 0)].append((tid, i))
        signals, locks, unlocks, ok = {}, {}, {}, True
        for tid, i in nodes:
            e = self.threads[tid][i]
            if e["type"] == "join" and self.threads.get(e["child"]):
                preds[(tid, i)].append((e["child"], len(self.threads[e["child"]]) - 1))
            obj = (e["object"]["kind"], e["object"]["raw"]) if "object" in e else None
            if e["type"] == "signal":
                if e["edge"] in signals:
                    self.problem(f"{pos(tid, e['seq'])}: signal edge {e['edge']} is used twice")
                    ok = False
                signals[e["edge"]] = ((tid, i), obj)
            elif e["type"] == "lock":
                if (obj, e["order"]) in locks:
                    self.problem(f"{pos(tid, e['seq'])}: lock order {e['order']} is used twice")
                    ok = False
                locks[(obj, e["order"])] = (tid, i)
            elif e["type"] == "unlock":
                unlocks[(obj, e["order"])] = (tid, i)
        self.signal_of, self.lock_after, self.lock_of = {}, {}, {}
        for tid, i in nodes:
            e = self.threads[tid][i]
            p = pos(tid, e["seq"])
            obj = (e["object"]["kind"], e["object"]["raw"]) if "object" in e else None
            if e["type"] == "wait":
                s = signals.get(e["edge"])
                if s is None or s[1] != obj:
                    self.problem(f"{p}: wait edge {e['edge']} has no signal on the same object")
                    ok = False
                    continue
                preds[(tid, i)].append(s[0])
                self.signal_of[(tid, i)] = s[0]
            elif e["type"] == "lock":
                if e["order"] > 1:
                    prev = unlocks.get((obj, e["order"] - 1))
                    if prev is None:
                        self.problem(f"{p}: lock order {e['order']} has no unlock of order {e['order'] - 1}")
                        ok = False
                        continue
                    preds[(tid, i)].append(prev)
                    self.lock_after[(tid, i)] = prev
            elif e["type"] == "unlock":
                held = locks.get((obj, e["order"]))
                if held is None or held[0] != tid or held[1] > i:
                    self.problem(f"{p}: unlock order {e['order']} without its lock on this thread")
                    ok = False
                    continue
                self.lock_of[(tid, i)] = held
        if not ok:
            return False
        rank = {tid: n for n, tid in enumerate(self.order)}
        succs, indeg = {n: [] for n in nodes}, {n: len(preds[n]) for n in nodes}
        for n in nodes:
            for p in preds[n]:
                succs[p].append(n)
        ready = [(rank[t], i, t) for t, i in nodes if not indeg[(t, i)]]
        heapq.heapify(ready)
        self.topo, self.vc = [], {}
        while ready:
            _, i, t = heapq.heappop(ready)
            node = (t, i)
            clock = {}
            for p in preds[node]:
                for k, v in self.vc[p].items():
                    clock[k] = max(clock.get(k, 0), v)
            clock[t] = i + 1
            self.vc[node] = clock
            self.topo.append(node)
            for s in succs[node]:
                indeg[s] -= 1
                if not indeg[s]:
                    heapq.heappush(ready, (rank[s[0]], s[1], s[0]))
        if len(self.topo) != len(nodes):
            self.problem("the synchronisation edges form a cycle")
            return False
        return True

    def hb(self, a, b):
        """a happens before (or is) b; None (a header declaration) happens before everything."""
        return a is None or self.vc[b].get(a[0], 0) >= a[1] + 1

    # -- identities: regions and handles bound per run
    def _normalise(self):
        h = self.h
        self.regions = [dict(lid=r["id"], base=r["raw"], size=r["size"], gen=1, made=None, gone=None, uses=[])
                        for r in h["regions"]]
        self.handles = [dict(lid=r["id"], kind=r["kind"], raw=r["raw"], gen=1, made=None, gone=None, uses=[])
                        for r in h["handles"]]
        self.gens, self.writes = {}, []
        for node in self.topo:
            tid, i = node
            e = self.threads[tid][i]
            n = {"type": e["type"]}
            if e["type"] == "enter":
                self.checked["calls"] += 1
                n["operation"] = f"{e['module']}.{e['operation']}"
                n["args"] = [self.resolve(a, node, f"arg {k}") for k, a in enumerate(e["args"])]
            elif e["type"] in COMPLETIONS:
                _, enter = self.enters[node]
                n["operation"] = f"{enter['module']}.{enter['operation']}"
                if e["type"] == "return":
                    n["creates"] = [self.create(c, node, k) for k, c in enumerate(e["creates"])]
                    n["result"] = self.resolve(e["result"], node, "result")
                    n["outputs"] = [self.output(o, enter, node, k) for k, o in enumerate(e["outputs"])]
                    n["retires"] = [self.retire(c, node) for c in e["retires"]]
                elif e["type"] in ("fault", "unsupported"):
                    n["reason"] = e["reason"]
            elif e["type"] == "milestone":
                n["name"] = e["name"]
            elif e["type"] in ("spawn", "join"):
                n["child"] = e["child"]
            elif e["type"] in ("lock", "unlock", "signal", "wait"):
                n["object"] = self.resolve(e["object"], node, "object")
                if e["type"] == "wait":
                    s = self.signal_of[node]
                    n["from"] = pos(s[0], self.threads[s[0]][s[1]]["seq"])
                elif e["type"] == "lock":
                    u = self.lock_after.get(node)
                    n["after"] = None if u is None else pos(u[0], self.threads[u[0]][u[1]]["seq"])
                elif e["type"] == "unlock":
                    n["locked_at"] = self.threads[tid][self.lock_of[node][1]]["seq"]
            for k in ("nid", "syscall"):
                if k in e:
                    n[k] = f"0x{e[k]:08x}" if k == "nid" else e[k]
            self.norm[node] = n
        for b in self.regions + self.handles:
            for use in b["uses"]:
                if b["gone"] is not None and not self.hb(use, b["gone"]) and not self.hb(b["gone"], use):
                    self.issue(use, "inconclusive", f"a use of {b['lid']} is unordered with its retirement")
        for k, (lid, s, e, node) in enumerate(self.writes):
            for lid2, s2, e2, node2 in self.writes[k + 1:]:
                if lid == lid2 and s < e2 and s2 < e and not self.hb(node, node2) and not self.hb(node2, node):
                    self.issue(node2, "inconclusive", f"writes to {lid} on two threads are unordered")

    def create(self, c, node, k):
        tid, i = node
        lid = f"{c['kind']}@{pos(tid, self.threads[tid][i]['seq'])}#{k}"
        key = (c["what"], c["raw"])
        self.gens[key] = self.gens.get(key, 0) + 1
        if c["what"] == "region":
            for r in self.regions:
                if r["gone"] is None and r["base"] < c["raw"] + c["size"] and c["raw"] < r["base"] + r["size"]:
                    self.issue(node, "inconclusive", f"region {lid} overlaps the live region {r['lid']}")
            self.regions.append(dict(lid=lid, base=c["raw"], size=c["size"], gen=self.gens[key], made=node,
                                     gone=None, uses=[]))
            return {"what": "region", "kind": c["kind"], "size": c["size"], "id": lid, "generation": self.gens[key]}
        for b in self.handles:
            if b["gone"] is None and b["raw"] == c["raw"]:
                self.issue(node, "inconclusive", f"handle {lid} reuses the raw value of the live {b['lid']}")
        self.handles.append(dict(lid=lid, kind=c["kind"], raw=c["raw"], gen=self.gens[key], made=node, gone=None,
                                 uses=[]))
        return {"what": "handle", "kind": c["kind"], "id": lid, "generation": self.gens[key]}

    def retire(self, c, node):
        pool = self.regions if c["what"] == "region" else self.handles
        live = [b for b in pool if b["gone"] is None and (b["base"] if c["what"] == "region" else b["raw"]) == c["raw"]
                and (c["what"] == "region" or b["kind"] == c["kind"])]
        if len(live) != 1 or not self.hb(live[0]["made"], node):
            self.issue(node, "inconclusive", f"a retired {c['what']} is unmapped, ambiguous or unordered")
            return {"what": c["what"], "unmapped": True}
        live[0]["gone"] = node
        return {"what": c["what"], "id": live[0]["lid"]}

    def resolve(self, v, node, where):
        """A typed value with raw pointers and handles replaced by their logical identities."""
        if v["type"] == "ptr":
            out = self.resolve_ptr(v["raw"], node)
        elif v["type"] == "handle":
            out = self.resolve_handle(v, node)
        else:
            return dict(v)
        bad = [k for k in ("unmapped", "dangling", "ambiguous", "unordered") if k in out]
        if bad:
            self.issue(node, "inconclusive", f"{where}: unresolved {v['type']} ({bad[0]})")
        return out

    def resolve_ptr(self, raw, node):
        if raw == 0:
            return {"type": "ptr", "null": True}
        if raw in self.h["invalid_ptr"]:
            return {"type": "ptr", "invalid": True}
        live = [r for r in self.regions if r["gone"] is None and r["base"] <= raw < r["base"] + r["size"]]
        if len(live) > 1:
            return {"type": "ptr", "ambiguous": True}
        if live:
            r = live[0]
            if not self.hb(r["made"], node):
                return {"type": "ptr", "unordered": True}
            r["uses"].append(node)
            return {"type": "ptr", "region": r["lid"], "offset": raw - r["base"], "generation": r["gen"]}
        gone = [r for r in self.regions if r["base"] <= raw < r["base"] + r["size"]]
        if gone:
            r = gone[-1]
            if self.hb(r["gone"], node):
                return {"type": "ptr", "dangling": r["lid"], "offset": raw - r["base"]}
            return {"type": "ptr", "unordered": True}
        return {"type": "ptr", "unmapped": True}

    def resolve_handle(self, v, node):
        if v["raw"] in self.h["invalid_handle"]:
            return {"type": "handle", "kind": v["kind"], "invalid": True}
        live = [b for b in self.handles if b["gone"] is None and b["raw"] == v["raw"]]
        if live:
            b = live[0]
            if b["kind"] != v["kind"]:
                return {"type": "handle", "kind": v["kind"], "unmapped": True}
            if not self.hb(b["made"], node):
                return {"type": "handle", "kind": v["kind"], "unordered": True}
            b["uses"].append(node)
            return {"type": "handle", "kind": v["kind"], "id": b["lid"], "generation": b["gen"]}
        gone = [b for b in self.handles if b["raw"] == v["raw"] and b["kind"] == v["kind"]]
        if gone and self.hb(gone[-1]["gone"], node):
            return {"type": "handle", "kind": v["kind"], "dangling": gone[-1]["lid"]}
        return {"type": "handle", "kind": v["kind"], "unordered" if gone else "unmapped": True}

    # -- outputs: bounds first, then the bytes
    def output(self, o, enter, node, k):
        h, pw = self.h, self.h["pointer_width"]
        where = f"output {k}"
        n = {"arg": o["arg"], "capacity": o["capacity"]}
        if o["capacity"] is None:
            self.issue(node, "inconclusive", f"{where}: unbounded_output (no trustworthy size; scalars only)")
            return n
        self.checked["outputs"] += 1
        cap, raw = o["capacity"], enter["args"][o["arg"]]["raw"]
        target = self.resolve_ptr(raw, node)
        service = f"{enter['module']}.{enter['operation']}"
        ceiling = h["bounds"]["services"].get(service, h["bounds"]["max_output_bytes"])
        why = []
        if h["capture"]["outputs"] == "sampled" or o["sampled"] is not None:
            why.append(f"sampled_prefix ({len(o['after'])} of {cap} bytes captured)")
        if cap > ceiling:
            why.append(f"over_ceiling ({cap} bytes, the ceiling for {service} is {ceiling})")
        if o["size_from"]:
            product = 1
            for a in o["size_from"]:
                product *= _unsigned(enter["args"][a])
            if product >= 1 << pw:
                why.append(f"wrapped_length (the size arguments multiply past {pw} bits)")
            elif product != cap:
                why.append(f"size_mismatch (the size arguments give {product}, the capacity is {cap})")
        if raw + cap > 1 << pw:
            why.append(f"wrapped_length (the output wraps past the {pw}-bit address space)")
        elif "region" in target and target["offset"] + cap > self._size(target["region"]):
            why.append("output_past_region (the output runs past its region)")
        elif "region" not in target:
            why.append("the output pointer is not in a live region")
        before, after = o["before"], o["after"]
        if o["terminator"] == "nul" and not any(0 in after[s:e] for s, e in o["defined"]):
            why.append("missing_terminator (no NUL within the defined bytes)")
        for w in why:
            self.issue(node, "inconclusive", f"{where}: {w}")
        defined = set()
        for s, e in o["defined"]:
            defined.update(range(s, e))
        sentinel = [i for i in range(len(after)) if i not in defined]
        self.checked["sentinel_bytes"] += len(sentinel)
        for i in sentinel:
            if after[i] != before[i]:
                self.issue(node, "violation", {"field": "sentinel", "output": k, "offset": i,
                                               "before": before[i:i + 1].hex(), "after": after[i:i + 1].hex()})
                break
        if "guard" in o:
            self.checked["guard_bytes"] += len(o["guard"][0])
            if o["guard"][0] != o["guard"][1]:
                at = next(i for i in range(len(o["guard"][0])) if o["guard"][0][i] != o["guard"][1][i])
                self.issue(node, "violation", {"field": "guard", "output": k, "offset": cap + at,
                                               "before": o["guard"][0].hex(), "after": o["guard"][1].hex()})
        n.update(defined=[[s, e] for s, e in o["defined"]], terminator=o["terminator"])
        if why:
            n["inconclusive"] = True
            return n
        width, masked = pw // 8, bytearray(after)
        n["pointers"] = {}
        for p in o["pointers"]:
            value = int.from_bytes(after[p:p + width], h["byte_order"])
            n["pointers"][str(p)] = self.resolve({"type": "ptr", "raw": value}, node, f"{where} pointer at {p}")
            masked[p:p + width] = b"\0" * width
        n["bytes"] = [[s, masked[s:e].hex()] for s, e in o["defined"]]
        n["changes"] = changes(before, after)
        self.checked["defined_bytes"] += len(defined)
        if "region" in target:
            self.writes.append((target["region"], target["offset"], target["offset"] + cap, node))
        return n

    def _size(self, lid):
        return next(r["size"] for r in self.regions if r["lid"] == lid)

    def _terminal(self):
        lasts = {tid: self.threads[tid][-1]["type"] for tid in self.order if self.threads[tid]}
        ends = {t for t in lasts.values() if t in ("fault", "missing_service", "unsupported")}
        if self.terminal in ("fault", "missing_service", "unsupported") and self.terminal not in ends:
            self.problem(f"inconsistent status: the terminal is {self.terminal} but no thread ends in it")
        if self.terminal in ("exit", "stall") and ends & {"missing_service", "unsupported"}:
            self.problem(f"inconsistent status: the terminal is {self.terminal} but a thread ends in "
                         f"{sorted(ends)[0]}")
        self.milestones = {e["name"] for evs in self.threads.values() for e in evs if e["type"] == "milestone"}

    def stream(self, tid):
        return [(i, self.threads[tid][i], self.norm.get((tid, i))) for i in range(len(self.threads.get(tid, [])))]

    def ended_as_expected(self):
        x = self.h["expect"]
        return self.terminal == x["terminal"] and (x["milestone"] is None or x["milestone"] in self.milestones)


def _unsigned(v):
    if INTS[v["type"]][0] == 64:
        return int(v["value"], 16)
    return v["value"] % (1 << INTS[v["type"]][0])


# ----------------------------------------------------------------------------------------------------------- compare

def strip(v):
    """A normalised value without its run-local parts (generations), for comparison."""
    if isinstance(v, dict):
        return {k: strip(x) for k, x in v.items() if k != "generation"}
    if isinstance(v, list):
        return [strip(x) for x in v]
    return v


def summary(e, n):
    out = {"seq": e["seq"], "event": e["type"]}
    if n and "operation" in n:
        out["operation"] = n["operation"]
    return out


def compare_event(a, b):
    """The first difference between two normalised events, or None."""
    if a["type"] != b["type"]:
        return {"field": "event", "native": a["type"], "reference": b["type"]}
    if a.get("operation") != b.get("operation"):
        return {"field": "operation", "native": a.get("operation"), "reference": b.get("operation")}
    if a["type"] == "enter":
        if len(a["args"]) != len(b["args"]):
            return {"field": "args", "native": len(a["args"]), "reference": len(b["args"])}
        deltas = [{"arg": i, "native": x, "reference": y} for i, (x, y) in enumerate(zip(a["args"], b["args"]))
                  if strip(x) != strip(y)]
        if deltas:
            return {"field": "args", "args": deltas}
    if a["type"] == "return":
        if strip(a["result"]) != strip(b["result"]):
            return {"field": "result", "native": a["result"], "reference": b["result"]}
        if strip(a["creates"]) != strip(b["creates"]):
            return {"field": "creates", "native": a["creates"], "reference": b["creates"]}
        if len(a["outputs"]) != len(b["outputs"]):
            return {"field": "outputs", "native": len(a["outputs"]), "reference": len(b["outputs"])}
        for k, (x, y) in enumerate(zip(a["outputs"], b["outputs"])):
            for f in ("arg", "capacity", "defined", "terminator"):
                if x.get(f) != y.get(f):
                    return {"field": f"output {k} {f}", "native": x.get(f), "reference": y.get(f)}
            if "bytes" in x and "bytes" in y:
                d = byte_delta(x["bytes"], y["bytes"])
                if d:
                    return {"field": f"output {k} bytes", "arg": x["arg"], "bytes": d}
                if strip(x["pointers"]) != strip(y["pointers"]):
                    return {"field": f"output {k} pointers", "native": x["pointers"], "reference": y["pointers"]}
        if strip(a["retires"]) != strip(b["retires"]):
            return {"field": "retires", "native": a["retires"], "reference": b["retires"]}
    for k in sorted(set(a) | set(b)):
        if k not in ("args", "result", "creates", "outputs", "retires") and strip(a.get(k)) != strip(b.get(k)):
            return {"field": k, "native": a.get(k), "reference": b.get(k)}
    return None


def byte_delta(xs, ys):
    """The first differing defined byte: offset and an eight-byte window from each run."""
    for (s, hx), (_, hy) in zip(xs, ys):
        bx, by = bytes.fromhex(hx), bytes.fromhex(hy)
        for i in range(min(len(bx), len(by))):
            if bx[i] != by[i]:
                return {"offset": s + i, "native": bx[i:i + 8].hex(), "reference": by[i:i + 8].hex()}
    return None


def load_status(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = _loads(f.read(), path)
    except OSError as e:
        raise Invalid(f"{path}: {e}") from None
    if not isinstance(data, dict) or data.get("schema") != STATUS:
        raise Invalid(f"{path}: not a {STATUS} file")
    rows = data.get("rows")
    if not isinstance(rows, list) or not isinstance(data.get("counts"), dict):
        raise Invalid(f"{path}: rows and counts are missing")
    for r in rows:
        if not isinstance(r, dict) or r.get("what") not in ("import", "syscall") or not isinstance(r.get("id"), str) \
                or not isinstance(r.get("status"), str):
            raise Invalid(f"{path}: a row without what, id and status")
    return data


def compare(native, ref, status=None, static_build=None, static_run=None):
    reasons, divs, event_reasons = [], [], []
    for run in (native, ref):
        reasons += [f"{run.name}: {p}" for p in run.problems]
    for k in ("fixture", "scenario", "seed", "byte_order", "pointer_width", "bounds", "expect", "capture"):
        if native.h[k] != ref.h[k]:
            reasons.append(f"the headers differ in {k}")
    for k, fields in (("regions", ("id", "size")), ("handles", ("id", "kind"))):
        if [[r[f] for f in fields] for r in native.h[k]] != [[r[f] for f in fields] for r in ref.h[k]]:
            reasons.append(f"the headers declare different {k}")
    if not ref.problems and not ref.ended_as_expected():
        reasons.append(f"reference: it did not reach its expected ending ({ref.h['expect']['terminal']}"
                       f"{', milestone ' + ref.h['expect']['milestone'] if ref.h['expect']['milestone'] else ''})")
    comparable = not reasons
    threads = sorted(set(native.threads) | set(ref.threads), key=thread_key)
    counts = {t: {"native": len(native.threads.get(t, [])), "reference": len(ref.threads.get(t, []))}
              for t in threads}
    later = 0
    if comparable:
        stall = native.terminal == "stall"
        for tid in threads:
            ns, rs = native.stream(tid), ref.stream(tid)
            first, good, enter_ok = None, None, False
            for k in range(max(len(ns), len(rs))):
                if k >= len(ns):
                    if stall:
                        break
                    d = {"field": "missing_event", "reference": summary(rs[k][1], rs[k][2])}
                    loc = rs[k]
                elif k >= len(rs):
                    d = {"field": "extra_event", "native": summary(ns[k][1], ns[k][2])}
                    loc = ns[k]
                else:
                    loc = ns[k]
                    d = compare_event(ns[k][2], rs[k][2])
                    nis = native.issues.get((tid, k), {})
                    ris = ref.issues.get((tid, k), {})
                    if d is None and nis.get("violation"):
                        d = dict(nis["violation"][0])
                    for v in ris.get("violation", []):
                        event_reasons.append(f"reference {pos(tid, rs[k][1]['seq'])}: its {v['field']} changed")
                    for side, iss in (("native", nis), ("reference", ris)):
                        for w in iss.get("inconclusive", []):
                            event_reasons.append(f"{side} {pos(tid, loc[1]['seq'])}: {w}")
                if d is None:
                    e = ns[k][1]
                    if e["type"] == "enter":
                        enter_ok = True
                    elif e["type"] in COMPLETIONS:
                        if enter_ok:
                            entered = native.enters[(tid, k)][1]
                            good = {"thread": tid, "entered_at": entered["seq"], "completed_at": e["seq"],
                                    "operation": ns[k][2]["operation"]}
                        enter_ok = False
                    continue
                if first is not None:
                    later += 1
                    continue
                e = loc[1]
                op, entered = (loc[2] or {}).get("operation"), None
                if e["type"] == "enter":
                    entered = e["seq"]
                elif e["type"] in COMPLETIONS:
                    run = native if loc is not None and k < len(ns) else ref
                    entered = run.enters[(tid, k)][1]["seq"]
                d.update(thread=tid, seq=e["seq"], event=ns[k][1]["type"] if k < len(ns) else None,
                         reference_event=rs[k][1]["type"] if k < len(rs) else None, operation=op,
                         entered_at=entered, previous_good=good)
                first = d
            if first:
                divs.append(first)
    static = None
    if status is not None:
        static = {"build": static_build, "syscall_coverage": "known" if "syscalls" in status["counts"] else "unknown",
                  "gaps": sorted(({"what": r["what"], "module": r.get("module"), "id": r["id"]}
                                  for r in status["rows"] if r["status"] == "missing"),
                                 key=lambda r: (r["what"], r["id"]))}
        if static_build != native.h["build"]:
            reasons.append(f"the static report is for build {static_build}, the native trace is build "
                           f"{native.h['build']}")
        if status.get("fatal") is not None and static_run != native.h["run"]:
            reasons.append(f"the static report carries a fatal from run {static_run or 'unknown'}, not run "
                           f"{native.h['run']}")
    report = {"schema": REPORT, "fixture": native.h["fixture"], "scenario": native.h["scenario"],
              "native": {"build": native.h["build"], "run": native.h["run"], "terminal": native.terminal},
              "reference": {"build": ref.h["build"], "run": ref.h["run"], "terminal": ref.terminal},
              "threads": counts, "first_divergence": divs[0] if divs else None, "candidates": divs[1:],
              "later_failures": later + max(0, len(divs) - 1), "static": static, "blocker": None, "stall": None,
              "checked": dict(native.checked, writes_outside_outputs="guard bytes after each output"
                              if native.h["capture"]["guards"] else "not checked (no guard regions declared)")}
    if reasons:
        result = "inconclusive"
    elif divs:
        first = divs[0]
        if first["event"] in ("missing_service", "unsupported"):
            result = "observed_blocker"
            report["blocker"] = blocker(native, first, status)
        else:
            result = "contract_divergence"
    elif event_reasons:
        result = "inconclusive"
    elif native.terminal == "stall":
        result = "stall"
        report["stall"] = {"expected": native.h["expect"]["milestone"], "outstanding": native.outstanding,
                           "last_milestone": {t: next((e["name"] for e in reversed(native.threads[t])
                                                       if e["type"] == "milestone"), None) for t in native.order}}
    elif not native.ended_as_expected():
        result = "contract_divergence"
        report["first_divergence"] = {"field": "terminal", "native": native.terminal,
                                      "reference": ref.terminal, "previous_good": None}
    elif static and static["gaps"]:
        result = "static_gap"
    elif static and static["syscall_coverage"] == "unknown":
        result = "inconclusive"
        reasons.append("the static report has no syscall coverage: unknown, not complete")
    else:
        result = "pass"
    report["result"] = result
    report["reasons"] = sorted(set(reasons + event_reasons))
    return report


def blocker(native, first, status):
    tid = first["thread"]
    k = next(i for i, e in enumerate(native.threads[tid]) if e["seq"] == first["seq"])
    e, enter = native.threads[tid][k], native.enters[(tid, k)][1]
    nid, sc = e.get("nid", enter.get("nid")), e.get("syscall", enter.get("syscall"))
    row = None
    for r in (status or {}).get("rows", []):
        if (nid is not None and r["what"] == "import" and _int16(r["id"]) == nid) or \
                (sc is not None and r["what"] == "syscall" and r["id"] == str(sc)):
            row = {f: r.get(f) for f in ("what", "module", "id", "name", "status")}
    return {"thread": tid, "seq": first["seq"], "entered_at": enter["seq"], "event": e["type"],
            "operation": f"{enter['module']}.{enter['operation']}", "nid": None if nid is None else f"0x{nid:08x}",
            "syscall": sc, "milestone": next((x["name"] for x in reversed(native.threads[tid][:k])
                                              if x["type"] == "milestone"), None), "static_row": row}


def _int16(text):
    try:
        return int(text, 16)
    except ValueError:
        return None


# -------------------------------------------------------------------------------------------------------------- text

def show(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def text_lines(r):
    out = [f"SERVICE fixture={r['fixture']} native={r['native']['build']}/{r['native']['run']} "
           f"reference={r['reference']['build']}/{r['reference']['run']}"]
    for t, c in r["threads"].items():
        out.append(f"THREAD {t} native={c['native']} reference={c['reference']}")
    f = r["first_divergence"]
    if f:
        where = f"{f['thread']}:{f['seq']} " if "thread" in f else ""
        what = f"{f.get('operation') or f.get('event') or ''}".strip()
        entered = f" (entered at seq {f['entered_at']})" if f.get("entered_at") else ""
        detail = {k: f[k] for k in ("args", "bytes", "native", "reference") if k in f}
        out.append(f"FIRST {where}{what}{entered} {f['field']}: {show(detail)}")
        g = f.get("previous_good")
        out.append(f"  after {g['thread']}:{g['entered_at']} {g['operation']} (matched)" if g else
                   "  after no matched call")
    for c in r["candidates"]:
        out.append(f"CANDIDATE {c['thread']}:{c['seq']} {c.get('operation') or c.get('event')} {c['field']}")
    if r["later_failures"]:
        out.append(f"LATER {r['later_failures']} more difference(s)")
    for why in r["reasons"]:
        out.append(f"INCONCLUSIVE {why}")
    if r["blocker"]:
        b = r["blocker"]
        row = b["static_row"]
        out.append(f"BLOCKER {b['event']} {b['operation']} at {b['thread']}:{b['seq']} after milestone "
                   f"{b['milestone']}" + (f"; static row {row['what']} {row['id']} {row['status']}" if row else ""))
    if r["stall"]:
        s = r["stall"]
        out.append(f"STALL expected {s['expected']}; last milestones {show(s['last_milestone'])}; outstanding "
                   f"{show(s['outstanding'])}")
    if r["static"]:
        out.append(f"STATIC build={r['static']['build']} gaps={len(r['static']['gaps'])} "
                   f"syscalls={r['static']['syscall_coverage']}")
    ch = r["checked"]
    out.append(f"CHECKED calls={ch['calls']} outputs={ch['outputs']} defined_bytes={ch['defined_bytes']} "
               f"sentinel_bytes={ch['sentinel_bytes']} guard_bytes={ch['guard_bytes']}")
    out.append("SERVICE PASS" if r["result"] == "pass" else f"SERVICE FAIL {r['result']}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="read one trace and check its stream")
    c.add_argument("trace")
    p = sub.add_parser("compare", help="compare a native trace with a reference trace")
    p.add_argument("--native", required=True)
    p.add_argument("--reference", required=True)
    p.add_argument("--static", help="a loom.import-status/1 report from lift/imports/import_status.py --json")
    p.add_argument("--static-build", help="the build the static report was made for (required with --static)")
    p.add_argument("--static-run", help="the run whose fatal the static report carries, if it carries one")
    p.add_argument("--json")
    p.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check":
            run = Run(read_trace(args.trace), "trace")
            for why in run.problems:
                print(f"INCOMPLETE {why}")
            print("TRACE OK" if not run.problems else "TRACE INCOMPLETE")
            return 0 if not run.problems else 1
        if args.static and not args.static_build:
            raise Invalid("--static needs --static-build: a report is bound to the build it was made for")
        status = load_status(args.static) if args.static else None
        report = compare(Run(read_trace(args.native), "native"), Run(read_trace(args.reference), "reference"),
                         status, args.static_build, args.static_run)
    except Invalid as e:
        print(f"service_trace: {e}", file=sys.stderr)
        return 2
    lines = text_lines(report)
    for line in lines if not args.quiet else lines[-1:]:
        print(line)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, sort_keys=True)
            f.write("\n")
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
