#!/usr/bin/env python3
"""A synthetic PPC64 program for lifter tests: hand-encoded big-endian words, no game code or data.

    synth_ppc.py OUT_DIR      writes OUT_DIR/synth.bin (raw, based at BASE) and OUT_DIR/synth.functions.json

It is deliberately odd, so a lifter change shows up in its output: calls and tail calls, a loop, an indirect call
through CTR, a jump-free compare chain, load-reserve and store-conditional, a syscall, double-precision float, VMX
float and integer ops, condition-register logic and rotates. Every instruction is encoded here from its field layout.
"""
import json
import os
import struct
import sys

BASE = 0x10000


def d_form(op, rt, ra, imm):
    return (op << 26) | (rt << 21) | (ra << 16) | (imm & 0xFFFF)


def x_form(op, rt, ra, rb, xo, rc=0):
    return (op << 26) | (rt << 21) | (ra << 16) | (rb << 11) | (xo << 1) | rc


def addi(rt, ra, imm): return d_form(14, rt, ra, imm)
def addis(rt, ra, imm): return d_form(15, rt, ra, imm)
def lwz(rt, d, ra): return d_form(32, rt, ra, d)
def stw(rs, d, ra): return d_form(36, rs, ra, d)
def lfd(ft, d, ra): return d_form(50, ft, ra, d)
def stfd(fs, d, ra): return d_form(54, fs, ra, d)
def std(rs, d, ra): return (62 << 26) | (rs << 21) | (ra << 16) | (d & 0xFFFC)
def ld(rt, d, ra): return (58 << 26) | (rt << 21) | (ra << 16) | (d & 0xFFFC)
def stdu(rs, d, ra): return (62 << 26) | (rs << 21) | (ra << 16) | (d & 0xFFFC) | 1
def cmpwi(crf, ra, imm): return (11 << 26) | (crf << 23) | (ra << 16) | (imm & 0xFFFF)
def add(rt, ra, rb): return x_form(31, rt, ra, rb, 266)
def subf(rt, ra, rb): return x_form(31, rt, ra, rb, 40)
def mullw(rt, ra, rb): return x_form(31, rt, ra, rb, 235)
def and_(ra, rs, rb): return x_form(31, rs, ra, rb, 28)
def or_(ra, rs, rb): return x_form(31, rs, ra, rb, 444)
def lwarx(rt, ra, rb): return x_form(31, rt, ra, rb, 20)
def stwcx(rs, ra, rb): return x_form(31, rs, ra, rb, 150, 1)
def rlwinm(ra, rs, sh, mb, me): return (21 << 26) | (rs << 21) | (ra << 16) | (sh << 11) | (mb << 6) | (me << 1)
def mtspr(spr, rs): return (31 << 26) | (rs << 21) | ((spr & 0x1F) << 16) | ((spr >> 5) << 11) | (467 << 1)
def mfspr(rt, spr): return (31 << 26) | (rt << 21) | ((spr & 0x1F) << 16) | ((spr >> 5) << 11) | (339 << 1)
def fadd(ft, fa, fb): return (63 << 26) | (ft << 21) | (fa << 16) | (fb << 11) | (21 << 1)
def fmul(ft, fa, fc): return (63 << 26) | (ft << 21) | (fa << 16) | (fc << 6) | (25 << 1)
def fmadd(ft, fa, fc, fb): return (63 << 26) | (ft << 21) | (fa << 16) | (fb << 11) | (fc << 6) | (29 << 1)
def vaddfp(vd, va, vb): return (4 << 26) | (vd << 21) | (va << 16) | (vb << 11) | 10
def vmaddfp(vd, va, vc, vb): return (4 << 26) | (vd << 21) | (va << 16) | (vb << 11) | (vc << 6) | 46
def vadduwm(vd, va, vb): return (4 << 26) | (vd << 21) | (va << 16) | (vb << 11) | 128
def vxor(vd, va, vb): return (4 << 26) | (vd << 21) | (va << 16) | (vb << 11) | 1220
def lvx(vd, ra, rb): return x_form(31, vd, ra, rb, 103)
def stvx(vs, ra, rb): return x_form(31, vs, ra, rb, 231)
def crxor(bt, ba, bb): return (19 << 26) | (bt << 21) | (ba << 16) | (bb << 11) | (193 << 1)
# Byte and halfword loads and stores, the byte-reversed word forms, and the condition-register moves.
def lbz(rt, d, ra): return d_form(34, rt, ra, d)
def stb(rs, d, ra): return d_form(38, rs, ra, d)
def lhz(rt, d, ra): return d_form(40, rt, ra, d)
def sth(rs, d, ra): return d_form(44, rs, ra, d)
def lwbrx(rt, ra, rb): return x_form(31, rt, ra, rb, 534)
def stwbrx(rs, ra, rb): return x_form(31, rs, ra, rb, 662)
def mfcr(rt): return x_form(31, rt, 0, 0, 19)
def mtcrf(fxm, rs): return (31 << 26) | (rs << 21) | ((fxm & 0xFF) << 12) | (144 << 1)
def cmpw(crf, ra, rb): return (31 << 26) | (crf << 23) | (ra << 16) | (rb << 11)
def mftb(rt): return (31 << 26) | (rt << 21) | (((268 & 0x1F) << 5 | 268 >> 5) << 11) | (371 << 1)


BLR, BCTRL, BCTR, SC, NOP = 0x4E800020, 0x4E800421, 0x4E800420, 0x44000002, 0x60000000
LR, CTR = 8, 9


def mflr(rt): return mfspr(rt, LR)
def mtlr(rs): return mtspr(LR, rs)
def mtctr(rs): return mtspr(CTR, rs)


def prologue(frame, save_cr=True):
    """Words of a full prologue: LR to its save slot at 16(r1), CR (through r12) to 8(r1), then `stdu r1,-frame(r1)`.
    r0 and r12 are left holding LR and CR, as a compiler's prologue leaves them."""
    words = [mflr(0), std(0, 16, 1)]
    if save_cr:
        words += [mfcr(12), stw(12, 8, 1)]
    return words + [stdu(1, -frame, 1)]


def epilogue(frame, restore_cr=True):
    """The matching epilogue: pop the frame, reload LR (and the saved CR fields 2-4) from the caller's frame header,
    and return."""
    words = [addi(1, 1, frame), ld(0, 16, 1), mtlr(0)]
    if restore_cr:
        words += [lwz(12, 8, 1), mtcrf(0x38, 12)]
    return words + [BLR]


class Program:
    def __init__(self):
        self.words, self.labels, self.fixups, self.funcs = [], {}, [], []

    def here(self):
        return BASE + 4 * len(self.words)

    def label(self, name):
        self.labels[name] = self.here()

    def emit(self, *words):
        self.words.extend(words)

    def branch(self, target, link=False):
        self.fixups.append((len(self.words), target, "b", link))
        self.words.append(0)

    def bc(self, bo, bi, target):
        self.fixups.append((len(self.words), target, ("bc", bo, bi), False))
        self.words.append(0)

    def function(self, name, body):
        start = self.here()
        self.label(name)
        body(self)
        self.funcs.append({"name": name, "start": hex(start), "end": hex(self.here())})

    def assemble(self):
        for at, target, kind, link in self.fixups:
            disp = self.labels[target] - (BASE + 4 * at)
            if kind == "b":
                self.words[at] = (18 << 26) | (disp & 0x03FFFFFC) | (1 if link else 0)
            else:
                _, bo, bi = kind
                self.words[at] = (16 << 26) | (bo << 21) | (bi << 16) | (disp & 0xFFFC)
        return b"".join(struct.pack(">I", w) for w in self.words), self.funcs


def build():
    p = Program()

    def leaf_sum(p):  # r3 = r3 + r4 * 3, rotated
        p.emit(addi(5, 0, 3), mullw(4, 4, 5), add(3, 3, 4), rlwinm(3, 3, 4, 0, 27), BLR)

    def loop_count(p):  # r3 = sum 1..r3 with a counted loop
        p.emit(or_(6, 3, 3), addi(3, 0, 0))
        p.label("loop_count.top")
        p.emit(cmpwi(0, 6, 0))
        p.bc(12, 2, "loop_count.out")  # beq
        p.emit(add(3, 3, 6), addi(6, 6, -1))
        p.branch("loop_count.top")
        p.label("loop_count.out")
        p.emit(BLR)

    def atomic_inc(p):  # *(u32*)r3 += 1 with lwarx/stwcx.
        p.label("atomic_inc.retry")
        p.emit(lwarx(5, 0, 3), addi(5, 5, 1), stwcx(5, 0, 3))
        p.bc(4, 2, "atomic_inc.retry")  # bne-
        p.emit(BLR)

    def float_mix(p):  # f1 = f1 * f2 + f3, stored and reloaded
        p.emit(fmadd(1, 1, 2, 3), fadd(4, 1, 1), fmul(1, 4, 2), stfd(1, 16, 1), lfd(1, 16, 1), BLR)

    def vector_mix(p):  # v2 = v0 * v1 + v2 on the block at r3
        p.emit(addi(4, 0, 16), lvx(0, 0, 3), lvx(1, 3, 4), vmaddfp(2, 0, 1, 2), vaddfp(3, 2, 0),
               vadduwm(4, 0, 1), vxor(5, 4, 4), stvx(3, 0, 3), BLR)

    def tail_to_leaf(p):  # a tail call
        p.emit(addi(4, 0, 7))
        p.branch("leaf_sum")

    def call_indirect(p):  # calls through CTR, with a frame
        p.emit(mfspr(0, LR), std(0, 16, 1), stdu(1, -128, 1))
        p.emit(addis(12, 0, BASE >> 16), addi(12, 12, 0), mtspr(CTR, 12), BCTRL)
        p.branch("loop_count", link=True)
        p.emit(crxor(6, 6, 6), addi(1, 1, 128), ld(0, 16, 1), mtspr(LR, 0), BLR)

    def entry(p):
        p.emit(mfspr(0, LR), std(0, 16, 1), stdu(1, -112, 1))
        p.branch("call_indirect", link=True)
        p.branch("tail_to_leaf", link=True)
        p.emit(subf(3, 4, 3), and_(3, 3, 3), addi(11, 0, 3), SC, NOP)
        p.emit(addi(1, 1, 112), ld(0, 16, 1), mtspr(LR, 0), BLR)

    for name, body in (("leaf_sum", leaf_sum), ("loop_count", loop_count), ("atomic_inc", atomic_inc),
                       ("float_mix", float_mix), ("vector_mix", vector_mix), ("tail_to_leaf", tail_to_leaf),
                       ("call_indirect", call_indirect), ("entry", entry)):
        p.function(name, body)
    return p.assemble()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: synth_ppc.py OUT_DIR", file=sys.stderr)
        return 2
    out = argv[0]
    os.makedirs(out, exist_ok=True)
    code, funcs = build()
    with open(os.path.join(out, "synth.bin"), "wb") as f:
        f.write(code)
    with open(os.path.join(out, "synth.functions.json"), "w") as f:
        json.dump(funcs, f, indent=1)
    print(f"SYNTH words={len(code) // 4} functions={len(funcs)} base=0x{BASE:x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
