"""The behaviour check's synthetic program and its cases (test only, no game code or data).

One synth_ppc.Program holds every function. Each case names a function, its start registers and memory, the script
its host calls follow in the reference harness, and a hand-written model of what the function must do (PowerISA
semantics for the instructions used): final GPRs, the memory of the case's windows, the host calls in order with
their argument registers, the pending target, and for some cases f1 and CR. The reference runner (bcheck_ref.py)
checks the lifted program against these models before it writes any record.
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "..", "..", "lift", "ppu"))
from synth_ppc import (BASE, BCTR, BLR, SC, Program, add, addi, addis, cmpw, epilogue, fadd, fmul, lbz, ld,  # noqa: E402
                       lhz, lwbrx, lwz, mftb, mtctr, or_, prologue, std, stb, sth, stw, stwbrx, subf, mullw)

SRC, OUT = 0x00020000, 0x00020FF0       # leaf_mem: the result's last word ends a page
BUF, OUTB, DESC, WAITB = 0x00030000, 0x00031000, 0x00032000, 0x00033000
ENTRY_R1, LR0, CR0 = 0x0007FF00, 0x0001FFF0, 0x24000000
MASK64 = (1 << 64) - 1


def build():
    p = Program()

    def leaf_mem(p):  # a word, a halfword and a byte-reversed word in; four stores out (two byte-swapped)
        p.emit(lwz(5, 0, 4), lhz(6, 4, 4), addi(8, 4, 8), lwbrx(7, 0, 8), add(5, 5, 6), add(5, 5, 7),
               lbz(9, 6, 4), stb(9, 4, 3), sth(6, 6, 3), stwbrx(5, 0, 3), stw(5, 12, 3), or_(3, 5, 5), BLR)

    def tail_cont(p):  # r5 = 7, then a tail branch to cont_add (a continuation to a lifted target)
        p.emit(addi(5, 0, 7))
        p.branch("cont_add")

    def cont_add(p):
        p.emit(add(3, 3, 5), BLR)

    def tail_host(p):  # r3 += 1, then a tail branch to a native-bound host function (left pending)
        p.emit(addi(3, 3, 1))
        p.branch("host_fn")

    def host_fn(p):
        p.emit(BLR)

    def host_fn2(p):
        p.emit(BLR)

    def ind_bctr(p):  # ctr = ind_target, r5 = 2, bctr
        p.emit(addis(12, 0, 0), addi(12, 12, 0), mtctr(12), addi(5, 0, 2), BCTR)

    def ind_target(p):  # r3 += 5, then a continuation to cont_add
        p.emit(addi(3, 3, 5))
        p.branch("cont_add")

    def framed(p):  # LR and CR saved in the caller's frame header, a frame, r31 kept, a call, the epilogue
        p.emit(*prologue(112), std(31, 104, 1), or_(31, 3, 3))
        p.branch("pure_callee", link=True)
        p.emit(add(3, 3, 31), ld(31, 104, 1), *epilogue(112))

    def pure_callee(p):
        p.emit(mullw(3, 3, 4), addi(3, 3, 9), BLR)

    def svc_buf(p):  # fill 16 bytes at r4, sc 100 (in r4:r5, out r3:16), read the output
        p.emit(or_(10, 3, 3), addi(6, 5, 0x100), stw(6, 0, 4), addi(6, 6, 1), stw(6, 4, 4), addi(6, 6, 1), stw(6, 8, 4),
               addi(6, 6, 1), stw(6, 12, 4), addi(11, 0, 100), SC, lwz(4, 0, 10), lwz(5, 4, 10), add(3, 3, 4), add(3, 3, 5),
               BLR)

    def svc_wait(p):  # sc 101 (a wait; another writer changes the byte at r4), read that byte, sc 103 with it
        p.emit(addi(11, 0, 101), SC, lbz(6, 0, 4), or_(3, 6, 6), addi(11, 0, 103), SC, BLR)

    def svc_ronly(p):  # sc 102, whose callee reads a descriptor the function never touches
        p.emit(addi(11, 0, 102), SC, BLR)

    def tb_read(p):
        p.emit(mftb(5), mftb(6), subf(3, 5, 6), BLR)

    def fp_mix(p):
        p.emit(fadd(1, 1, 2), fmul(1, 1, 3), BLR)

    def cr_set(p):
        p.emit(cmpw(2, 3, 4), BLR)

    def chain2(p):  # r5 = 3, then a continuation to chain_mid, which continues to cont_add: two drain steps
        p.emit(addi(5, 0, 3))
        p.branch("chain_mid")

    def chain_mid(p):
        p.emit(addi(3, 3, 1))
        p.branch("cont_add")

    for name, body in (("leaf_mem", leaf_mem), ("tail_cont", tail_cont), ("cont_add", cont_add), ("tail_host", tail_host),
                       ("host_fn", host_fn), ("host_fn2", host_fn2), ("ind_bctr", ind_bctr), ("ind_target", ind_target),
                       ("framed", framed), ("pure_callee", pure_callee), ("svc_buf", svc_buf), ("svc_wait", svc_wait),
                       ("svc_ronly", svc_ronly), ("tb_read", tb_read), ("fp_mix", fp_mix), ("cr_set", cr_set),
                       ("chain2", chain2), ("chain_mid", chain_mid)):
        p.function(name, body)
    # ind_bctr's target address, patched into its addis/addi pair
    t = p.labels["ind_target"]
    i = (p.labels["ind_bctr"] - BASE) // 4
    hi, lo = (t + 0x8000) >> 16, t & 0xFFFF
    p.words[i] = addis(12, 0, hi)
    p.words[i + 1] = addi(12, 12, lo - 0x10000 if lo >= 0x8000 else lo)
    code, funcs = p.assemble()
    return code, funcs, dict(p.labels)


CODE, FUNCS, ADDR = build()


def fbits(x):
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def base_state():
    """The start context every case begins from (named fields; the harness sets them by name)."""
    gpr = [0x1000 + 0x111 * i for i in range(32)]
    gpr[1], gpr[2] = ENTRY_R1, 0x8000
    return {"gpr": gpr, "fpr": [fbits(i + 0.25) for i in range(32)], "cr": CR0, "lr": LR0, "ctr": 0x55, "xer": 0,
            "fpscr": 0, "vscr": 0x00010000, "vrsave": 0xFFFFFFFF, "thread_id": 1}


def be32(v):
    return list((v & 0xFFFFFFFF).to_bytes(4, "big"))


# Host-call signatures: the check table's, and what the reference harness's stubs know of the declared ranges.
SIGS = {
    "sys:100": {"args": ["r3", "r4", "r5"], "results": ["r3"], "in": [{"ptr": "r4", "len": "r5"}],
                "out": [{"ptr": "r3", "len": 16}], "exhaustive": False},
    "sys:101": {"args": ["r3"], "results": ["r3"], "exhaustive": False},
    "sys:102": {"args": ["r3"], "results": ["r3"], "in": [{"ptr": "r3", "len": 4}]},
    "sys:103": {"args": ["r3"], "results": ["r3"], "exhaustive": True},
    f"fn:0x{ADDR['host_fn']:08X}": {"args": ["r3"], "results": ["r3"]},
    f"fn:0x{ADDR['host_fn2']:08X}": {"args": ["r3"], "results": ["r3"]},
}


def step(target, ins=(), outs=(), unseen=(), rets=None, kind="syscall"):
    """One scripted host call: ins are (ptr reg, len reg or None, len) ranges the stub reads, outs (ptr reg, bytes) it
    writes, unseen (ea, bytes) it writes without reporting them (another writer during a wait), rets {reg: value}."""
    key = f"sys:{target}" if kind == "syscall" else f"fn:0x{target:08X}"
    return {"kind": kind, "target": target, "ins": list(ins), "outs": list(outs), "unseen": list(unseen),
            "rets": rets or {}, "exhaustive": bool(SIGS[key].get("exhaustive", False))}


class Rec:
    def __init__(self, case, idx, regs=None, mem=None, tb=(), script=(), windows=(), fpr=None, cr=None):
        self.case, self.idx = case, idx
        self.state = base_state()
        for k, v in (regs or {}).items():
            self.state["gpr"][k] = v
        for k, v in (fpr or {}).items():
            self.state["fpr"][k] = v
        if cr is not None:
            self.state["cr"] = cr
        self.mem = dict(mem or {})       # {ea: bytes} start memory (everything else 0)
        self.tb = list(tb)
        self.script = list(script)
        self.windows = list(windows)     # (ea, n) the model states and the harness prints
        self.model = None                # filled by the case's model function

    @property
    def name(self):
        return f"{self.case}.{self.idx}"

    def start_byte(self, ea):
        for base, data in self.mem.items():
            if base <= ea < base + len(data):
                return data[ea - base]
        return 0


def model_mem(rec, writes):
    """The final bytes of the case's windows and of every byte the model writes: the start memory with `writes`
    ({ea: value}) applied. The harness prints the windows only, so a written byte outside them is a mismatch."""
    out = {}
    for ea, n in rec.windows:
        for a in range(ea, ea + n):
            out[a] = writes.get(a, rec.start_byte(a))
    out.update(writes)
    return out


def result(rec, gpr=None, writes=None, hosts=(), pending=None, fpr=None, cr=None):
    g = list(rec.state["gpr"])
    for k, v in (gpr or {}).items():
        g[k] = v & MASK64
    rec.model = {"gpr": g, "mem": model_mem(rec, writes or {}), "hosts": list(hosts), "pending": pending,
                 "fpr": dict(fpr or {}), "cr": cr}
    return rec


# ---- the models ----

def m_leaf_mem(rec):
    s = bytes(rec.start_byte(SRC + i) for i in range(16))
    w, h = int.from_bytes(s[0:4], "big"), int.from_bytes(s[4:6], "big")
    br = int.from_bytes(s[8:12], "little")             # lwbrx: the word byte-reversed
    total = w + h + br
    out = {OUT + 4: s[6]}
    out.update({OUT + 6 + i: b for i, b in enumerate(h.to_bytes(2, "big"))})
    out.update({OUT + i: b for i, b in enumerate((total & 0xFFFFFFFF).to_bytes(4, "little"))})   # stwbrx
    out.update({OUT + 12 + i: b for i, b in enumerate(be32(total))})
    return result(rec, {3: total, 5: total, 6: h, 7: br, 8: SRC + 8, 9: s[6]}, out)


def m_tail_cont(rec):
    g = rec.state["gpr"]
    return result(rec, {5: 7, 3: g[3] + 7})


def m_tail_host(rec):
    return result(rec, {3: rec.state["gpr"][3] + 1}, pending=ADDR["host_fn"])


def m_chain2(rec):
    return result(rec, {5: 3, 3: rec.state["gpr"][3] + 1 + 3})


def m_ind_bctr(rec):
    t = ADDR["ind_target"]
    return result(rec, {12: t, 5: 2, 3: rec.state["gpr"][3] + 7})


def mullw_model(a, b):
    def s32(x):
        x &= 0xFFFFFFFF
        return x - (1 << 32) if x & 0x80000000 else x
    return (s32(a) * s32(b)) & MASK64


def m_framed(rec):
    g = rec.state["gpr"]
    r3 = (mullw_model(g[3], g[4]) + 9 + g[3]) & MASK64
    sp = ENTRY_R1
    w = {sp + 8 + i: b for i, b in enumerate(be32(CR0))}
    w.update({sp + 16 + i: b for i, b in enumerate(LR0.to_bytes(8, "big"))})
    fr = sp - 112
    w.update({fr + i: b for i, b in enumerate(sp.to_bytes(8, "big"))})
    w.update({fr + 104 + i: b for i, b in enumerate(g[31].to_bytes(8, "big"))})
    return result(rec, {3: r3, 0: LR0, 12: CR0}, w)


def m_pure_callee(rec):
    g = rec.state["gpr"]
    return result(rec, {3: mullw_model(g[3], g[4]) + 9})


SVC_OUT = bytes(range(0xC0, 0xD0))


def m_svc_buf(rec):
    w = {}
    for k in range(4):
        w.update({BUF + 4 * k + i: b for i, b in enumerate(be32(16 + 0x100 + k))})
    w.update({OUTB + i: b for i, b in enumerate(SVC_OUT)})
    a, b = int.from_bytes(SVC_OUT[0:4], "big"), int.from_bytes(SVC_OUT[4:8], "big")
    return result(rec, {10: OUTB, 6: 0x113, 11: 100, 4: a, 5: b, 3: 0x40 + a + b}, w,
                  hosts=[("syscall", 100, {3: OUTB, 4: BUF, 5: 16})])


def m_svc_wait(rec):
    # the byte another writer changes during the wait ends as 0x5A
    return result(rec, {11: 103, 6: 0x5A, 3: 0x77}, {WAITB: 0x5A},
                  hosts=[("syscall", 101, {3: 5}), ("syscall", 103, {3: 0x5A})])


def m_svc_ronly(rec):
    return result(rec, {11: 102, 3: 0x99}, hosts=[("syscall", 102, {3: DESC})])


def m_tb_read(rec):
    return result(rec, {5: rec.tb[0], 6: rec.tb[1], 3: rec.tb[1] - rec.tb[0]})


def m_fp_mix(rec):
    f = [struct.unpack("<d", struct.pack("<Q", rec.state["fpr"][i]))[0] for i in (1, 2, 3)]
    t = f[0] + f[1]
    t = t * f[2]
    bits = 0x7FF8000000000000 if t != t else fbits(t)   # a new NaN is the PPU's default quiet NaN
    return result(rec, fpr={1: bits})


def m_cr_set(rec):
    g = rec.state["gpr"]

    def s32(x):
        x &= 0xFFFFFFFF
        return x - (1 << 32) if x & 0x80000000 else x
    a, b = s32(g[3]), s32(g[4])
    v = (8 if a < b else 4 if a > b else 2) | (rec.state["xer"] >> 31 & 1)
    return result(rec, cr=(rec.state["cr"] & ~(0xF << 20)) | (v << 20))


def leaf_src(i):
    x, out = 0x1234567 + 77 * i, []
    for _ in range(16):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(0x10 | (x >> 16) & 0xEF)              # never zero
    return bytes(out)


def cases():
    """[(function name, [Rec...])] with every model filled in."""
    leaf = [Rec("leaf_mem", i, regs={3: OUT, 4: SRC}, mem={SRC: leaf_src(i)}, windows=[(SRC, 16), (OUT, 16)])
            for i in range(6)]
    fp_in = [{1: fbits(1.5), 2: fbits(2.25), 3: fbits(3.0)},
             {1: fbits(float("inf")), 2: fbits(float("-inf")), 3: fbits(2.0)}]
    out = [
        ("leaf_mem", [m_leaf_mem(r) for r in leaf]),
        ("tail_cont", [m_tail_cont(Rec("tail_cont", 0))]),
        ("tail_host", [m_tail_host(Rec("tail_host", 0))]),
        ("ind_bctr", [m_ind_bctr(Rec("ind_bctr", 0))]),
        ("framed", [m_framed(Rec("framed", 0, windows=[(ENTRY_R1 - 112, 112), (ENTRY_R1, 24)]))]),
        ("pure_callee", [m_pure_callee(Rec("pure_callee", 0, regs={3: 6, 4: 7}))]),
        ("svc_buf", [m_svc_buf(Rec("svc_buf", 0, regs={3: OUTB, 4: BUF, 5: 16}, windows=[(BUF, 16), (OUTB, 16)],
                                   script=[step(100, ins=[(4, 5, 0)], outs=[(3, SVC_OUT)], rets={3: 0x40})]))]),
        ("svc_wait", [m_svc_wait(Rec("svc_wait", 0, regs={3: 5, 4: WAITB}, mem={WAITB: b"\x11"}, windows=[(WAITB, 1)],
                                     script=[step(101, unseen=[(WAITB, b"\x5a")], rets={3: 0}),
                                             step(103, rets={3: 0x77})]))]),
        ("svc_ronly", [m_svc_ronly(Rec("svc_ronly", 0, regs={3: DESC}, mem={DESC: b"\xd0\xd1\xd2\xd3"},
                                       windows=[(DESC, 4)], script=[step(102, ins=[(3, None, 4)], rets={3: 0x99})]))]),
        ("tb_read", [m_tb_read(Rec("tb_read", 0, tb=[1000, 1250]))]),
        ("fp_mix", [m_fp_mix(Rec("fp_mix", i, fpr=f)) for i, f in enumerate(fp_in)]),
        ("cr_set", [m_cr_set(Rec("cr_set", 0, regs={3: 5, 4: 9})),
                    m_cr_set(Rec("cr_set", 1, regs={3: 5, 4: 9}, cr=CR0 | 8 << 20))]),   # already set: trivial
        ("chain2", [m_chain2(Rec("chain2", 0))]),
    ]
    return out


def table(native="auto"):
    """The loom.behaviour-checks/1 source table of the twins' rows."""
    def row(name, **kw):
        r = {"addr": f"0x{ADDR[name]:08X}", "name": name, "class": "gameplay", "exit": "abi", "native_sha256": native}
        r.update(kw)
        return r
    r3 = {"returns": ["r3"]}
    rows = [row("leaf_mem", **r3), row("tail_cont", **r3), row("tail_host"), row("ind_bctr", **r3), row("framed", **r3),
            row("pure_callee", **r3), row("svc_buf", **r3), row("svc_wait", **r3), row("svc_ronly", **r3),
            row("tb_read", **r3),
            row("fp_mix", **{"class": "presentation", "returns": ["f1"],
                             "presentation_reason": "synthetic: f1 stands for a mixer level that no gameplay code reads",
                             "tolerance": [{"where": "f1", "as": "f64", "ulps": 2, "why": "a native mixer may round"}]}),
            row("cr_set"), row("chain2", **r3)]
    return {"schema": "loom.behaviour-checks/1", "ctx_layout": "loom.ppu-ctx/1", "rows": rows, "signatures": SIGS}


def overrides():
    """Every row's function and every native-bound host callee: the lifter emits their bodies as func_<addr>__lifted."""
    t = table()
    addrs = [int(r["addr"], 16) for r in t["rows"]] + [int(k[3:], 16) for k in t["signatures"] if k.startswith("fn:")]
    return sorted(addrs)
