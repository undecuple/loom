"""Write PKJREC01 records for the demo bodies (demo_jobs.h), with the expected outputs computed here, independently
of the C++ bodies, from their documented rules. Synthetic only.

    python3 make_demo_records.py OUT_FOLDER [--seed N]

Writes OUT/sum/*.pkjr (unit job:1) and OUT/scale/*.pkjr (unit job:2) and prints the counts."""
import os
import random
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "devjobs"))
import pkjr  # noqa: E402

OK, EPROTO = 0, 6


def be32(*values):
    return struct.pack(">%dI" % len(values), *values)


def sum_record(rng, count, counter_value, flag):
    src, dst, counter = 0x10000, 0x20000, 0x30000 if counter_value is not None else 0
    words = [rng.getrandbits(32) for _ in range(count)]
    total, h = 0, 0x9E3779B9
    for v in words:
        total = (total + v) & 0xFFFFFFFF
        h = ((h ^ v) * 16777619) & 0xFFFFFFFF
    r = pkjr.Record("job:1").add("in.params", be32(src, count, dst, counter, flag))
    if count:
        r.add("in.mem", be32(*words), ea=src)
    r.add("out.mem", be32(total, h), ea=dst)
    status, events = OK, b""
    if counter:
        r.add("in.mem", be32(counter_value), ea=counter)
        if counter_value == 0:
            status = EPROTO                          # the counter stays 0 and no event is set
        else:
            r.add("out.mem", be32(counter_value - 1), ea=counter)
    if status == OK and flag:
        events = struct.pack(">QH", flag, 1)
    return r.add("out.status", be32(status)).add("out.events", events)


def f32(bits):
    return struct.unpack(">f", struct.pack(">I", bits))[0]


def bits(x):
    return struct.unpack(">I", struct.pack(">f", x))[0]


def scale_record(rng, count):
    addr = 0x40000
    gain = bits(rng.uniform(-4.0, 4.0))
    floats = [bits(rng.uniform(-1000.0, 1000.0)) for _ in range(count)]
    # Normal ranges only: here the SPU multiply is the host IEEE single product, which Python gets exactly by
    # multiplying the two singles in double precision (exact) and rounding once to single.
    scaled = [bits(f32(v) * f32(gain)) for v in floats]
    r = pkjr.Record("job:2").add("in.params", be32(addr, count)).add("in.consts", be32(gain))
    if count:
        r.add("in.mem", be32(*floats), ea=addr).add("out.mem", be32(*scaled), ea=addr)
    else:
        r.meta("trivial", 1)                         # nothing to do: a do-nothing body also matches
    return r.add("out.status", be32(OK)).add("out.events", b"")


def main(argv):
    out = argv[0]
    seed = int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 1
    rng = random.Random(seed)
    os.makedirs(os.path.join(out, "sum"), exist_ok=True)
    os.makedirs(os.path.join(out, "scale"), exist_ok=True)
    cases = [(0, None, 0), (1, 1, 0x50000), (4, 3, 0x50000), (16, None, 0x50000), (5, 0, 0x50000), (64, 2, 0)]
    cases += [(rng.randrange(1, 200), rng.choice([None, 1, 7]), rng.choice([0, 0x50000])) for _ in range(30)]
    for i, (count, counter, flag) in enumerate(cases):
        sum_record(rng, count, counter, flag).write(os.path.join(out, "sum", "%03d.pkjr" % i))
    sizes = [0, 1, 2, 7] + [rng.randrange(1, 300) for _ in range(20)]
    for i, count in enumerate(sizes):
        scale_record(rng, count).write(os.path.join(out, "scale", "%03d.pkjr" % i))
    print("records: sum=%d scale=%d" % (len(cases), len(sizes)))


if __name__ == "__main__":
    main(sys.argv[1:])
