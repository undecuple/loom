#!/usr/bin/env python3
"""The behaviour check's reference runner (test only): the independent side of the gate's test.

    python3 -I -B addons/port_kit/native/test/bcheck/bcheck_ref.py OUT_DIR       ($CXX or clang++)

Lifts bc_programs.py's synthetic program with the carried lifter, builds bcheck_ref_harness.cpp.in over the lift (its
own memory, accessors, drain and host stubs; nothing of the gate), runs every case, derives each byte's provenance from
the harness's access log, and checks every case against its hand-written model. Only when all of them match does it
write the records (pkbc_records.py), one folder per function under OUT_DIR/rec, and the check table OUT_DIR/table.json
(validated with bcheck_table.py). Prints "REF PASS ..." or "FAIL bcheck.ref <what>"; exit 0 only on PASS.
"""
import copy
import json
import os
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", "..", "..", "..", ".."))
BCHECK = os.path.join(REPO, "addons", "port_kit", "native", "bcheck")
sys.path.insert(0, HERE)
sys.path.insert(0, BCHECK)
import bc_programs as P  # noqa: E402
import pkbc_records  # noqa: E402

TEMPLATE = os.path.join(HERE, "bcheck_ref_harness.cpp.in")
LIFTER = os.path.join(REPO, "lift", "ppu", "ps3recomp", "tools", "ppu_lifter.py")
RUNTIME = os.path.join(REPO, "lift", "ppu", "ps3recomp", "runtime", "ppu")
SWITCHES = ["-DPPU_NO_INLINE_LOADS", "-DPPU_NO_INLINE_STORES", "-DPPU_VMI_DISABLE"]
STACK_WINDOW = 0x10000

# Test hooks for the plants (run_test.sh): MUTATE {"<case>.<i>": how} spoils a record (how: "cut_ctx", "long_tag",
# "add_dev", "low_stack", "trivial_lie", "wrap_seg", "wrap_r1"); RENAME {"<case>.<i>": "<name>"} writes it as
# <name>.pkjr.
MUTATE = {}
RENAME = {}


class RefFail(Exception):
    pass


def fail(what):
    raise RefFail(what)


def run(cmd, what, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        sys.stdout.write((r.stdout + r.stderr)[-4000:])
        fail(f"{what} failed (exit {r.returncode})")
    return r.stdout


def c_bytes(data):
    return "{" + ", ".join(f"0x{b:02X}" for b in data) + "}"


def arr(items, sentinel):
    """A C initialiser list, ending in a sentinel so that no array is empty."""
    return "{" + ", ".join(list(items) + [sentinel]) + "};"


def case_data(funcs_by_name, all_cases):
    """The C++ case table: start state, memory, timebase, host script and printed windows of every record."""
    out, entries = [], []
    for fname, recs in all_cases:
        for r in recs:
            n = r.name.replace(".", "_")
            s = r.state
            mem = [f"static const uint8_t m_{n}_{i}[] = {c_bytes(d)};" for i, d in enumerate(r.mem.values())]
            out += mem
            out.append(f"static const MemInit mi_{n}[] = " + arr(
                (f"{{0x{ea:08X}u, m_{n}_{i}, {len(d)}}}" for i, (ea, d) in enumerate(r.mem.items())), "{0, nullptr, 0}"))
            out.append(f"static const uint64_t tb_{n}[] = " + arr((f"{v}ull" for v in r.tb), "0"))
            steps = []
            for j, st in enumerate(r.script):
                p = f"{n}_{j}"
                out.append(f"static const InRange in_{p}[] = " + arr(
                    (f"{{{ptr}, {lr if lr is not None else -1}, {ln}}}" for ptr, lr, ln in st["ins"]), "{0, 0, 0}"))
                for k, (ptr, data) in enumerate(st["outs"]):
                    out.append(f"static const uint8_t ob_{p}_{k}[] = {c_bytes(data)};")
                out.append(f"static const OutWrite out_{p}[] = " + arr(
                    (f"{{{ptr}, ob_{p}_{k}, {len(data)}}}" for k, (ptr, data) in enumerate(st["outs"])), "{0, nullptr, 0}"))
                for k, (ea, data) in enumerate(st["unseen"]):
                    out.append(f"static const uint8_t ub_{p}_{k}[] = {c_bytes(data)};")
                out.append(f"static const Unseen un_{p}[] = " + arr(
                    (f"{{0x{ea:08X}u, ub_{p}_{k}, {len(data)}}}" for k, (ea, data) in enumerate(st["unseen"])),
                    "{0, nullptr, 0}"))
                out.append(f"static const RegSet rs_{p}[] = " + arr(
                    (f"{{{reg}, 0x{v:X}ull}}" for reg, v in st["rets"].items()), "{0, 0}"))
                kind = pkbc_records.KINDS[st["kind"]]
                steps.append(f"{{{kind}, {st['target']}ull, in_{p}, {len(st['ins'])}, out_{p}, {len(st['outs'])}, "
                             f"un_{p}, {len(st['unseen'])}, rs_{p}, {len(st['rets'])}}}")
            out.append(f"static const Step st_{n}[] = " + arr(steps, "{0, 0, nullptr, 0, nullptr, 0, nullptr, 0, nullptr, 0}"))
            out.append(f"static const Window wi_{n}[] = " + arr((f"{{0x{ea:08X}u, {ln}}}" for ea, ln in r.windows), "{0, 0}"))
            fn = funcs_by_name[fname]
            entries.append(
                f'    {{"{r.name}", {fn}, {{{", ".join(f"0x{v:X}ull" for v in s["gpr"])}}}, '
                f'{{{", ".join(f"0x{v:X}ull" for v in s["fpr"])}}}, 0x{s["cr"]:X}u, 0x{s["lr"]:X}ull, 0x{s["ctr"]:X}ull, '
                f'0x{s["xer"]:X}u, 0x{s["fpscr"]:X}u, 0x{s["vscr"]:X}u, 0x{s["vrsave"]:X}u, {s["thread_id"]}ull, '
                f'mi_{n}, {len(r.mem)}, tb_{n}, {len(r.tb)}, st_{n}, {len(r.script)}, wi_{n}, {len(r.windows)}}},')
    out.append("static const Case k_cases[] = {")
    out += entries
    out.append("};")
    return "\n".join(out)


def parse(text):
    """{(case, mode): {...}} from the harness output."""
    runs, cur = {}, None
    for line in text.splitlines():
        w = line.split()
        if not w:
            continue
        if w[0] == "FATAL":
            fail(f"the reference harness stopped: {line}")
        if w[0] == "CASE":
            cur = {"A": [], "HC": [], "HG": {}, "HX": [], "HR": [], "T": [], "GPR": {}, "FPR": {}, "MEM": {},
                   "PEND": None}
            runs[(w[1], w[2])] = cur
        elif w[0] == "A":
            cur["A"].append((int(w[1]), int(w[2]), w[3], int(w[4], 16), int(w[5]), bytes.fromhex(w[6]),
                             bytes.fromhex(w[7]), int(w[8], 16)))
        elif w[0] in ("CTX0", "CTX1"):
            cur[w[0]] = bytes.fromhex(w[1])
        elif w[0] == "HX":
            cur["HX"].append(bytes.fromhex(w[1]))
        elif w[0] == "HR":
            cur["HR"].append(bytes.fromhex(w[1]))
        elif w[0] == "HC":
            cur["HC"].append((int(w[2]), int(w[3])))
        elif w[0] == "HG":
            cur["HG"][int(w[1])] = [int(x, 16) for x in w[2:]]
        elif w[0] == "T":
            cur["T"].append(int(w[1]))
        elif w[0] == "GPR":
            cur["GPR"][int(w[1])] = int(w[2], 16)
        elif w[0] == "FPR":
            cur["FPR"][int(w[1])] = int(w[2], 16)
        elif w[0] == "CR":
            cur["CR"] = int(w[1], 16)
        elif w[0] == "MEM":
            cur["MEM"][int(w[1], 16)] = int(w[2], 16)
        elif w[0] == "PEND":
            cur["PEND"] = int(w[1], 16)
        elif w[0] in ("MX0", "MX1", "R1"):
            cur[w[0]] = int(w[1], 16)
        elif w[0] == "HOSTS":
            cur["HOSTS"], cur["TB"] = int(w[1]), int(w[3])
        elif w[0] == "MEMHASH":
            cur["MEMHASH"] = w[1]
    return runs


KIND_NAMES = {v: k for k, v in pkbc_records.KINDS.items()}


def model_mismatch(model, got):
    """The first difference between a case's model and its lifted run, or None."""
    for i, v in enumerate(model["gpr"]):
        if got["GPR"].get(i) != v:
            return f"r{i} model=0x{v:016X} lifted=0x{got['GPR'].get(i, 0):016X}"
    for ea in sorted(set(model["mem"]) | set(got["MEM"])):
        if model["mem"].get(ea) != got["MEM"].get(ea):
            m, g = model["mem"].get(ea), got["MEM"].get(ea)
            return (f"memory 0x{ea:08X} model={'none' if m is None else f'{m:02X}'} "
                    f"lifted={'none' if g is None else f'{g:02X}'}")
    if len(model["hosts"]) != len(got["HC"]):
        return f"host calls model={len(model['hosts'])} lifted={len(got['HC'])}"
    for n, ((kind, target, args), (gk, gt)) in enumerate(zip(model["hosts"], got["HC"])):
        if (pkbc_records.KINDS[kind], target) != (gk, gt):
            return f"host call #{n} model={kind}:{target} lifted={KIND_NAMES.get(gk)}:{gt}"
        for reg, v in args.items():
            if got["HG"][n][reg] != v:
                return f"host call #{n} r{reg} model=0x{v:X} lifted=0x{got['HG'][n][reg]:X}"
    if model["pending"] != got["PEND"]:
        return f"pending model={model['pending']} lifted={got['PEND']}"
    for i, v in model["fpr"].items():
        if got["FPR"][i] != v:
            return f"f{i} model=0x{v:016X} lifted=0x{got['FPR'][i]:016X}"
    if model["cr"] is not None and got["CR"] != model["cr"]:
        return f"cr model=0x{model['cr']:08X} lifted=0x{got['CR']:08X}"
    return None


def provenance(rec, got):
    """The record's byte sets from the access log (README, "The behaviour check (gate)": provenance)."""
    script = rec.script

    def k_of(done):
        return 0 if all(s["exhaustive"] for s in script[:done]) else done

    tags, start, host_in, host_out, final = {}, {}, {}, {}, {}
    for depth, done, rw, ea, n, before, after, _r1 in got["A"]:
        for i in range(n):
            a = ea + i
            if a not in tags and a not in host_out_all(host_out):
                if rw == "r":
                    tags[a] = ("U" if depth == 0 else "R", k_of(done))
                    start[a] = before[i]
                elif depth == 0:
                    tags[a] = ("W", 0)
                    start[a] = before[i]
            if depth == 1 and rw == "r":
                host_in.setdefault(done, {}).setdefault(a, before[i])
            if rw == "w":
                if depth == 1:
                    host_out.setdefault(done, {})[a] = after[i]
                final[a] = after[i]
    return tags, start, host_in, host_out, final


def host_out_all(host_out):
    s = set()
    for v in host_out.values():
        s |= set(v)
    return s


def make_record(rec, got, noop, lifter_pin):
    addr = P.ADDR[rec.case]
    tags, start, host_in, host_out, final = provenance(rec, got)
    entry = got["R1"]
    end_r1 = got["GPR"][1]           # the harness's own print of the final r1
    lo_stack = entry - STACK_WINDOW
    r1s = [r1 for depth, *_x, r1 in got["A"] if depth == 0] + [entry, end_r1]
    lowest_r1 = min(r1s)
    touched = [ea + i for depth, _d, _rw, ea, n, *_y in got["A"] if depth == 0 for i in range(n)
               if lo_stack <= ea + i < entry]
    lowest_addr = min(touched + [lowest_r1])
    out_mem = {a: v for a, v in final.items() if not (lo_stack <= a < min(entry, end_r1))}
    hosts = []
    for n in range(len(got["HC"])):
        kind, target = got["HC"][n]
        hosts.append({"kind": KIND_NAMES[kind], "target": target, "ctx": got["HX"][n], "ret": got["HR"][n],
                      "in": host_in.get(n, {}), "out": host_out.get(n, {})})
    trivial = all(noop[k] == got[k] for k in ("CTX1", "MEMHASH", "HOSTS", "TB", "PEND"))
    r = pkbc_records.fn_record(
        addr, got["CTX0"], got["CTX1"], start, tags, got["T"], hosts, out_mem, got["PEND"], (got["MX0"], got["MX1"]),
        (entry, lowest_r1, lowest_addr),
        [("source", "ref"), ("case", rec.name), ("lifter_pin", lifter_pin), ("switches", "check"),
         ("fpmode", "nearest")], trivial)
    how = MUTATE.get(rec.name)
    if how == "cut_ctx":
        r.blobs = [(nm, fl, ea, d[:-1] if nm == "in.ctx" else d) for nm, fl, ea, d in r.blobs]
    elif how == "long_tag":
        nm, fl, ea, d = r.find("in.mem.tag")
        ea0, ln, cls, k = struct.unpack_from("<IIB3xI", d, 0)
        d = struct.pack("<IIB3xI", ea0, ln + 1, cls, k) + d[16:]
        r.blobs = [(b[0], b[1], b[2], d) if b[0] == "in.mem.tag" else b for b in r.blobs]
    elif how == "add_dev":
        r.add("in.dev.0", b"\0" * 16)
    elif how == "low_stack":    # meta.stack's lowest stack address far below the lowest r1
        r.blobs = [(nm, fl, ea, struct.pack("<QQQ", entry, lowest_r1, 0x10000) if nm == "meta.stack" else d)
                   for nm, fl, ea, d in r.blobs]
    elif how == "trivial_lie":  # meta.trivial says a do-nothing body matches
        r.blobs = [(nm, fl, ea, b"\x01" if nm == "meta.trivial" else d) for nm, fl, ea, d in r.blobs]
    elif how == "wrap_seg":     # an out.mem segment whose end wraps past 2**64
        r.add("out.mem", b"\0" * 16, ea=(1 << 64) - 8)
    elif how == "wrap_r1":      # an entry r1 (in meta.stack and in.ctx) whose frame end wraps past 2**64
        top = (1 << 64) - 0x800
        r.blobs = [(nm, fl, ea, struct.pack("<QQQ", top, top, top) if nm == "meta.stack" else
                    d[:8] + struct.pack("<Q", top) + d[16:] if nm == "in.ctx" else d) for nm, fl, ea, d in r.blobs]
    elif how:
        fail(f"unknown MUTATE {how}")
    return r


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    out = os.path.abspath(argv[1])
    try:
        return build(out)
    except RefFail as e:
        print(f"FAIL bcheck.ref {e}")
        return 1


def build(out):
    cxx = os.environ.get("CXX") or shutil.which("clang++")
    if not cxx:
        fail("no C++ compiler (set CXX or put clang++ on PATH)")
    # Independence: the template includes nothing of the gate.
    with open(TEMPLATE, encoding="utf-8") as f:
        template = f.read()
    if "pk_bc" in template:
        fail("the reference template names a pk_bc file; it must include nothing of the gate")
    if os.path.exists(out) and os.listdir(out):
        fail(f"{out} is not empty: give the runner a new folder")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "synth.bin"), "wb") as f:
        f.write(P.CODE)
    with open(os.path.join(out, "functions.json"), "w", encoding="utf-8") as f:
        json.dump(P.FUNCS, f, indent=1)
    with open(os.path.join(out, "overrides.txt"), "w", encoding="utf-8") as f:
        f.write("".join(f"0x{a:08X}\n" for a in P.overrides()))
    lift = os.path.join(out, "lift")
    run([sys.executable, "-I", "-B", LIFTER, os.path.join(out, "synth.bin"), "--raw", "--base", hex(P.BASE), "--jobs",
         "1", "--functions", os.path.join(out, "functions.json"), "--overrides", os.path.join(out, "overrides.txt"),
         "-o", lift], "the lift", timeout=600)
    pin = run([sys.executable, "-I", os.path.join(REPO, "lift", "ppu", "pinned.py"), "--print-pin"], "pinned.py").strip()
    overrides = set(P.overrides())
    host = {int(k[3:], 16) for k in P.SIGS if k.startswith("fn:")}
    names = {f["name"]: int(f["start"], 16) for f in P.FUNCS}
    bindings, table = [], []
    for name, a in sorted(names.items(), key=lambda kv: kv[1]):
        if a in host:
            bindings.append(f"void func_{a:08X}(ppu_context* c) {{ host_call(3, 0x{a:08X}u, c); }}")
        elif a in overrides:
            bindings.append(f"void func_{a:08X}(ppu_context* c) {{ func_{a:08X}__lifted(c); }}")
        table.append(f"    {{0x{a:08X}u, func_{a:08X}, {1 if a in host else 0}}},")
    cases = P.cases()
    src = (template.replace("@@BINDINGS@@", "\n".join(bindings)).replace("@@FNTABLE@@", "\n".join(table))
           .replace("@@CASEDATA@@", case_data({n: f"func_{a:08X}" for n, a in names.items()}, cases)))
    with open(os.path.join(out, "ref_harness.cpp"), "w", encoding="utf-8") as f:
        f.write(src)
    exe = os.path.join(out, "ref_harness")
    cmd = [cxx, "-std=gnu++17", "-O1", "-w", "-ffp-contract=off", "-fno-fast-math", *SWITCHES, "-I", lift, "-I", RUNTIME,
           os.path.join(out, "ref_harness.cpp"), "-o", exe]
    if any("pk_bc" in c for c in cmd):
        fail("the reference harness's compile command names a pk_bc path")
    if any(os.path.basename(os.path.normpath(c)) in ("bcheck", "gate") for c in cmd):
        fail("the reference harness's compile command names a folder of the gate's sources")
    run(cmd, "the reference harness build", timeout=600)
    runs = parse(run([exe], "the reference harness run", timeout=120))
    # Every case against its model, and a planted wrong expectation (one byte more) that must not match.
    nrec = 0
    for _fname, recs in cases:
        for r in recs:
            got = runs.get((r.name, "lifted"))
            if got is None or "MEMHASH" not in got:
                fail(f"{r.name}: no complete run in the harness output")
            bad = model_mismatch(r.model, got)
            if bad:
                fail(f"{r.name}: the lifted run differs from the model: {bad}")
            nrec += 1
    first = cases[0][1][0]
    planted = copy.deepcopy(first.model)
    planted["mem"][max(planted["mem"]) + 1] = 0
    if model_mismatch(planted, runs[(first.name, "lifted")]) is None:
        fail("a planted wrong expectation (one byte more) was not detected")
    # The records and the table.
    trivial = 0
    for fname, recs in cases:
        d = os.path.join(out, "rec", fname)
        os.makedirs(d, exist_ok=True)
        for r in recs:
            rec = make_record(r, runs[(r.name, "lifted")], runs[(r.name, "noop")], pin)
            trivial += rec.find("meta.trivial")[3] == b"\x01"
            rec.write(os.path.join(d, f"{RENAME.get(r.name, r.name)}.pkjr"))
    with open(os.path.join(out, "table.json"), "w", encoding="utf-8") as f:
        json.dump(P.table(), f, indent=1)
    t = subprocess.run([sys.executable, "-I", "-B", os.path.join(BCHECK, "bcheck_table.py"), "check",
                        os.path.join(out, "table.json")], capture_output=True, text=True)
    if t.returncode != 0:
        sys.stdout.write(t.stdout + t.stderr)
        return 1
    with open(os.path.join(out, "units.txt"), "w", encoding="utf-8") as f:
        f.write("".join(f"{fname} fn:0x{P.ADDR[fname]:08X}\n" for fname, _ in cases))
    print(f"REF PASS cases={len(cases)} records={nrec} trivial={trivial} models=match planted=detected pin={pin}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
