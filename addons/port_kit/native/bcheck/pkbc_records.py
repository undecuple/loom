"""Behaviour-check records (unit fn:0x%08X, README "The behaviour check (gate)") written from Python on top of
devjobs/pkjr.py, standard library only. Developer only.

The reference runner (test/bcheck/bcheck_ref.py) writes its records with this; the gate reads them with its own C++
reader (pk_bc_record.cpp), so the two codecs check each other. Nothing here imports or calls gate code, and context
bytes go in exactly as the reference harness printed them: no field offsets are computed here.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "devjobs"))
import pkjr  # noqa: E402

CTX_SIZE = 1104
KINDS = {"syscall": 1, "import": 2, "native-bound": 3, "opaque": 4}


def segments(byte_map):
    """{ea: value} as [(ea, bytes)] runs of consecutive addresses."""
    out = []
    for ea in sorted(byte_map):
        if out and out[-1][0] + len(out[-1][1]) == ea:
            out[-1][1].append(byte_map[ea])
        else:
            out.append((ea, bytearray([byte_map[ea]])))
    return [(ea, bytes(b)) for ea, b in out]


def tag_runs(tags):
    """{ea: (class, k)} as [(ea, len, class, k)] runs of consecutive addresses with one class and k."""
    out = []
    for ea in sorted(tags):
        cls, k = tags[ea]
        if out and out[-1][0] + out[-1][1] == ea and out[-1][2] == cls and out[-1][3] == k:
            out[-1][1] += 1
        else:
            out.append([ea, 1, cls, k])
    return [tuple(r) for r in out]


def fn_record(addr, ctx_in, ctx_out, mem_in, tags, tb, hosts, mem_out, pending, mxcsr, stack, capture, trivial):
    """A pkjr.Record for one unit.

    ctx_in, ctx_out: the raw 1,104-byte contexts. mem_in: {ea: start value} of every U, W and R byte; tags: {ea: (class,
    k)} for the same bytes. tb: timebase values in read order. hosts: [{"kind", "target", "ctx", "ret", "in": {ea: v},
    "out": {ea: v}}]. mem_out: {ea: final value}. pending: None or the target address. mxcsr: (entry, end). stack:
    (entry r1, lowest r1, lowest stack address). capture: [(key, value)] for meta.capture."""
    if len(ctx_in) != CTX_SIZE or len(ctx_out) != CTX_SIZE:
        raise ValueError("a context is not 1,104 bytes")
    if set(mem_in) != set(tags):
        raise ValueError("every in.mem byte needs exactly one tag")
    r = pkjr.Record(f"fn:0x{addr:08X}")
    r.add("meta.ctx_layout", b"loom.ppu-ctx/1")
    r.add("meta.capture", "".join(f"{k}={v}\n" for k, v in capture).encode())
    r.add("meta.fpenv", struct.pack("<II", *mxcsr))
    r.add("meta.stack", struct.pack("<QQQ", *stack))
    r.add("in.ctx", ctx_in)
    for ea, data in segments(mem_in):
        r.add("in.mem", data, ea=ea)
    r.add("in.mem.tag", b"".join(struct.pack("<IIB3xI", ea, n, ord(cls), k) for ea, n, cls, k in tag_runs(tags)))
    r.add("in.tb", b"".join(struct.pack("<Q", v) for v in tb))
    for n, h in enumerate(hosts):
        r.add(f"in.host.{n}", struct.pack("<B7xQ", KINDS[h["kind"]], h["target"]))
        r.add(f"in.host.{n}.ctx", h["ctx"])
        r.add(f"in.host.{n}.ret", h["ret"])
        for ea, data in segments(h["in"]):
            r.add(f"in.host.{n}.in", data, ea=ea)
        for ea, data in segments(h["out"]):
            r.add(f"in.host.{n}.out", data, ea=ea)
    r.add("out.ctx", ctx_out)
    for ea, data in segments(mem_out):
        r.add("out.mem", data, ea=ea)
    r.add("out.pending", struct.pack("<B7xQ", 1 if pending is not None else 0, pending or 0))
    r.add("meta.trivial", bytes([1 if trivial else 0]))
    return r
