"""A synthetic big-endian PPC64 executable holding SPU images, for spu_carve's tests. Nothing in it comes from a game.

Layout (file offset -> what), with two PT_LOAD segments mapped at different deltas:
    text  file 0x1000-0x4000, va = file + 0x10000
      0x1100  SPU ELF with sections (one executable PT_LOAD) and a trailing PT_NOTE after the section table
      0x1400  SPU ELF without sections, two executable PT_LOADs
      0x1800  wrapper SPU ELF: one PT_LOAD at file +0x80, LS 0x4000, holding job module W
      0x2000  policy module, 0x200 bytes (raw LS image)
    data  file 0x4000-0x6000, va = file + 0x7C000
      0x4100  job A: base 0x4000, footprint 0x100 (smaller than the gap)
      0x4400  job B: base 0x4000, footprint 0x1000 (the next header is nearer)
      0x4500  a marker whose base word is 0x8000 (not accepted)
      0x4600  job C: base 0 (loaded at 0x4000 by default), runs to the segment end
      0x5F00  the policy module's (EA, size) pair; 0x5F08 a pointer to job A and its size
"""
import struct

TEXT_OFF, TEXT_END, TEXT_DELTA = 0x1000, 0x4000, 0x10000
DATA_OFF, DATA_END, DATA_DELTA = 0x4000, 0x6000, 0x7C000
SPU_ELF1, SPU_ELF2, WRAPPER, POLICY = 0x1100, 0x1400, 0x1800, 0x2000
ELF1_NOTE = 0x24
JOB_A, JOB_B, DECOY, JOB_C, PAIR = 0x4100, 0x4400, 0x4500, 0x4600, 0x5F00
PM_SIZE = 0x200
PAYLOAD_SIZE = 0x100


def va(off):
    return off + (TEXT_DELTA if off < TEXT_END else DATA_DELTA)


def filler(n, seed):
    """Bytes below 0x40, so no ELF magic or job marker appears by chance."""
    return bytes(((i * 37 + seed * 11) & 0x3F) for i in range(n))


def spu_elf(entry, loads, sections, note=0):
    """An SPU ELF32: header, program headers, then each load's bytes at its file offset; optional section table;
    optional PT_NOTE of `note` bytes after everything else (the ELF's last bytes, outside every PT_LOAD)."""
    phoff, phnum = 52, len(loads) + (1 if note else 0)
    body_end = max(o + n for o, _ls, n, _x in loads)
    shoff = (body_end + 15) & ~15 if sections else 0
    shnum = sections
    head = struct.pack(">4sBBBBB7sHHIIIIIHHHHHH", b"\x7fELF", 1, 2, 1, 0, 0, bytes(7), 2, 23, 1, entry, phoff,
                       shoff, 0, 52, 32, phnum, 40 if sections else 0, shnum, 0)
    out = bytearray(head)
    for o, ls, n, x in loads:
        out += struct.pack(">IIIIIIII", 1, o, ls, ls, n, n, 5 if x else 6, 16)
    note_off = phdr_note = None
    if note:
        phdr_note = len(out)
        out += bytes(32)
    out += bytes(max(0, body_end - len(out)))
    for i, (o, _ls, n, _x) in enumerate(loads):
        out[o:o + n] = filler(n, 3 + i)
    if sections:
        out += bytes(shoff - len(out)) + bytes(40 * shnum)
    if note:
        note_off = (len(out) + 3) & ~3
        out += bytes(note_off - len(out)) + filler(note, 11)
        struct.pack_into(">IIIIIIII", out, phdr_note, 4, note_off, 0, 0, note, 0, 4, 4)
    return bytes(out)


def job_header(entry_off, footprint, base):
    h = bytearray(filler(0x30, 9))
    struct.pack_into(">II", h, 0x10, entry_off, footprint)
    struct.pack_into(">I", h, 0x20, 0xC0DEC0DE)
    struct.pack_into(">I", h, 0x28, base)
    return bytes(h)


def build(job_a_entry=0x10, link_target=None):
    data = bytearray(filler(DATA_END, 1))
    ehdr = struct.pack(">4sBBBBB7sHHIQQQIHHHHHH", b"\x7fELF", 2, 2, 1, 0, 0, bytes(7), 2, 21, 1, va(TEXT_OFF), 64, 0,
                       0, 64, 56, 2, 0, 0, 0)
    data[0:64] = ehdr
    for i, (o, end, d, flags) in enumerate(((TEXT_OFF, TEXT_END, TEXT_DELTA, 5), (DATA_OFF, DATA_END, DATA_DELTA, 6))):
        struct.pack_into(">IIQQQQQQ", data, 64 + 56 * i, 1, flags, o, o + d, o + d, end - o, end - o, 0x10000)
    elf1 = spu_elf(0x0, [(0x100, 0x0, 0x80, True)], sections=2, note=ELF1_NOTE)
    elf2 = spu_elf(0x3090, [(0x80, 0x3000, 0xC0, True), (0x140, 0x8000, 0x40, True)], sections=0)
    wrapper = bytearray(spu_elf(0x4080, [(0x80, 0x4000, PAYLOAD_SIZE, True)], sections=0))
    wrapper[0x80:0x80 + 0x30] = job_header(0x80, PAYLOAD_SIZE + 0x20, 0x4000)
    for off, blob in ((SPU_ELF1, elf1), (SPU_ELF2, elf2), (WRAPPER, bytes(wrapper))):
        data[off:off + len(blob)] = blob
    data[JOB_A:JOB_A + 0x30] = job_header(job_a_entry, 0x100, 0x4000)
    data[JOB_B:JOB_B + 0x30] = job_header(0x20, 0x1000, 0x4000)
    data[DECOY:DECOY + 0x30] = job_header(0x20, 0x40, 0x8000)
    data[JOB_C:JOB_C + 0x30] = job_header(0x40, 0x5000, 0)
    struct.pack_into(">II", data, PAIR, va(POLICY), PM_SIZE)
    struct.pack_into(">II", data, PAIR + 8, va(JOB_A) if link_target is None else link_target, 0x100)
    return bytes(data)


TITLES = {"schema": "loom.titles/1", "titles": {"demo": 0x20, "kz3": 2},
          "reserved": [{"from": 0x11, "to": 0x1F, "for": "tests"}]}


def layout(**changes):
    """The layout file a title would write for this executable."""
    base = {
        "schema": "loom.spu-carve/1", "title": "demo", "executable": "DEMO.ELF",
        "scan": {"spu_elf": True, "job_marker": {"marker_off": 32, "accept_bases": [0x4000, 0]},
                 "wrapper": {"payload_off": 128, "ls_base": 0x4000}},
        "expect": {"spu_elf": 3, "job_wrapped": 1, "job": 3, "pm": 1},
        "pm": [{"key": 2, "name": "policy", "locate": {"by": "ea_size_pair", "pair_va": hex(va(PAIR))},
                "ls_base": "0xA00", "entry": "0xA00", "code_buffer_slot": "0x1F00", "frozen_id": 2}],
        "images": [
            {"key": 30, "frozen_id": 30, "kind": "spu_elf", "va": hex(va(SPU_ELF1)), "name": "task.a"},
            {"key": 31, "frozen_id": 31, "kind": "spu_elf", "va": hex(va(SPU_ELF2)), "name": "task.b"},
            {"key": 32, "frozen_id": 32, "kind": "spu_elf", "va": hex(va(WRAPPER)), "name": "wrapper.w"},
            {"key": 200, "frozen_id": 200, "kind": "job_wrapped", "va": hex(va(WRAPPER + 0x80)), "name": "Job.W"},
            {"key": 201, "frozen_id": 201, "kind": "job", "va": hex(va(JOB_A)), "name": "Job.A"},
            {"key": 202, "frozen_id": 202, "kind": "job", "va": hex(va(JOB_B)), "name": "Job.B"},
            {"key": 203, "frozen_id": 203, "kind": "job", "va": hex(va(JOB_C)), "name": "Job.C", "extra_bases": ["0x8000"]},
        ],
        "links": [{"key": 201, "ptr_va": hex(va(PAIR + 8)), "size_va": hex(va(PAIR + 12)), "what": "Job.A slot"}],
        "consts": [{"name": "demo.a.table", "key": 201,
                    "pieces": [{"ls": "0x4030", "size": 16}, {"ls": "0x4080", "size": 8}]}],
    }
    base.update(changes)
    return base
