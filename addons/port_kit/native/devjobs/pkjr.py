"""PKJREC01 job I/O records (port_kit/native/devjobs/pk_jrec.h) from Python, standard library only.

Developer-only. Moved from kz3-godot tests/devjobs/pkjr.py (1d0f082) under MIT.
"""
import struct

MAGIC = b"PKJREC01"


class Record:
    def __init__(self, unit):
        self.unit = unit
        self.blobs = []  # (name, flags, ea, bytes)

    def add(self, name, data, ea=0, flags=0):
        self.blobs.append((name, flags, ea, bytes(data)))
        return self

    def meta(self, key, text):
        return self.add("meta." + key, str(text).encode())

    def find(self, name):
        for b in self.blobs:
            if b[0] == name:
                return b
        return None

    def to_bytes(self):
        u = self.unit.encode()
        out = [MAGIC, struct.pack("<II", len(self.blobs), len(u)), u]
        for name, flags, ea, data in self.blobs:
            n = name.encode()
            out += [struct.pack("<I", len(n)), n, struct.pack("<IQQ", flags, ea, len(data)), data]
        return b"".join(out)

    def write(self, path):
        with open(path, "wb") as f:
            f.write(self.to_bytes())


def read(path):
    with open(path, "rb") as f:
        b = f.read()
    if b[:8] != MAGIC:
        raise ValueError(f"{path}: not a PKJREC01 file")
    n, ul = struct.unpack_from("<II", b, 8)
    o = 16
    r = Record(b[o:o + ul].decode())
    o += ul
    for _ in range(n):
        (nl,) = struct.unpack_from("<I", b, o)
        o += 4
        name = b[o:o + nl].decode()
        o += nl
        flags, ea, size = struct.unpack_from("<IQQ", b, o)
        o += 20
        r.blobs.append((name, flags, ea, b[o:o + size]))
        o += size
    if o != len(b):
        raise ValueError(f"{path}: trailing bytes")
    return r
