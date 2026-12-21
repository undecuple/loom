"""Synthetic inputs for the lift tools' tests: a big-endian ELF64 with chosen PT_LOAD segments, a fake decoder, and
lift output in the ps3recomp lifter's text shapes. No game data."""
import os
import struct

PF_X, PF_W, PF_R = 1, 2, 4


def make_elf(path, segments):
    """segments: [(vaddr, bytes, flags)] -> a minimal ELF64 big-endian file with one PT_LOAD per segment."""
    ehsize, phentsize = 64, 56
    off = ehsize + phentsize * len(segments)
    ph, blobs = b"", b""
    for vaddr, data, flags in segments:
        ph += struct.pack(">IIQQQQQQ", 1, flags, off + len(blobs), vaddr, vaddr, len(data), len(data), 0x10000)
        blobs += data
    ident = b"\x7fELF" + bytes([2, 2, 1, 0x66]) + bytes(8)
    eh = ident + struct.pack(">HHIQQQIHHHHHH", 2, 21, 1, 0, ehsize, 0, 0, ehsize, phentsize, len(segments), 0, 0, 0)
    with open(path, "wb") as f:
        f.write(eh + ph + blobs)


def words(*ws):
    return b"".join(struct.pack(">I", w & 0xFFFFFFFF) for w in ws)


def b_to(src, dst, link=False):
    """The opcode-18 branch word at src that jumps to dst."""
    return 0x48000000 | ((dst - src) & 0x03FFFFFC) | (1 if link else 0)


FAKE_DISASM = '''
class _I:
    def __init__(self, m):
        self.mnemonic = m
        self.operands = ""
def decode(w, addr=0):
    if (w >> 16) == 0xDEAD:
        return _I(".word")
    if w >> 26 == 18:
        return _I("bl" if w & 1 else "b")
    if (w >> 26) == 31 and ((w >> 1) & 0x3FF) == 597:
        return _I("lswi")
    return _I("ok")
'''


def write_fake_disasm(folder):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "ppu_disasm.py"), "w") as f:
        f.write(FAKE_DISASM)


def write_lift(folder, table_rows, functions):
    """table_rows: [(addr, symbol)]; functions: {addr: [lines of body]} written as one chunk file."""
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "ppu_recomp_table.cpp"), "w") as f:
        f.write('#include "ppu_recomp.h"\nconst func_entry function_table[] = {\n')
        for a, s in table_rows:
            f.write(f'    {{ 0x{a:08X}ULL, {s}, "{s}" }},\n')
        f.write("    { 0, NULL, NULL }\n};\nconst uint64_t function_table_count = %d;\n" % len(table_rows))
    with open(os.path.join(folder, "ppu_recomp_000.cpp"), "w") as f:
        for a, body in functions.items():
            f.write(f"void func_{a:08X}(ppu_context* ctx) {{\n")
            for line in body:
                f.write(line + "\n")
            f.write("}\n\n")
