"""A small LZMA encoder for the tests: alone streams with a known size and no end marker. Standard library only.

Python's lzma (liblzma) always ends a stream with an end marker, and its FORMAT_ALONE header always says "size
unknown"; it has no way to write the other form, a stream that simply stops at its declared size, which is what a
decoder often meets in game data. This encoder writes that form: a range encoder, literal and matched-literal coding,
the length and distance coders, and a greedy parse with a short hash chain, written from the LZMA format description.
Every stream it makes is decoded by liblzma (oracle_check) before a test uses it.

Origin: the same author's test encoder from another port's test kit (MIT), ported here as the encoder alone; that
kit's format-specific parts were left out.
"""
import lzma

_MASK = 0xFFFFFFFF
_TOP = 1 << 24
_P0 = 1024
MATCH_MAX = 273
DICT = 1 << 16


class _RangeEnc:
    def __init__(self):
        self.low, self.range, self.cache, self.cache_size, self.out = 0, _MASK, 0, 1, bytearray()

    def _shift_low(self):
        if (self.low & _MASK) < 0xFF000000 or (self.low >> 32) != 0:
            carry = self.low >> 32
            temp = self.cache
            while True:
                self.out.append((temp + carry) & 0xFF)
                temp = 0xFF
                self.cache_size -= 1
                if self.cache_size == 0:
                    break
            self.cache = (self.low >> 24) & 0xFF
        self.cache_size += 1
        self.low = (self.low & 0x00FFFFFF) << 8

    def bit(self, probs, i, b):
        p = probs[i]
        bound = (self.range >> 11) * p
        if b == 0:
            self.range = bound
            probs[i] = p + ((2048 - p) >> 5)
        else:
            self.low += bound
            self.range -= bound
            probs[i] = p - (p >> 5)
        while self.range < _TOP:
            self.range = (self.range << 8) & _MASK
            self._shift_low()

    def direct(self, value, n):
        for i in range(n - 1, -1, -1):
            self.range >>= 1
            if (value >> i) & 1:
                self.low += self.range
            while self.range < _TOP:
                self.range = (self.range << 8) & _MASK
                self._shift_low()

    def tree(self, probs, base, bits, value):
        m = 1
        for i in range(bits - 1, -1, -1):
            b = (value >> i) & 1
            self.bit(probs, base + m, b)
            m = (m << 1) | b

    def reverse(self, probs, base, bits, value):
        m = 1
        for i in range(bits):
            b = (value >> i) & 1
            self.bit(probs, base + m, b)
            m = (m << 1) | b

    def flush(self):
        for _ in range(5):
            self._shift_low()
        return bytes(self.out)


class _LenEnc:
    def __init__(self):
        self.choice = [_P0] * 2
        self.low = [_P0] * (16 << 3)
        self.mid = [_P0] * (16 << 3)
        self.high = [_P0] * 256

    def encode(self, rc, n, pos_state):
        if n < 8:
            rc.bit(self.choice, 0, 0)
            rc.tree(self.low, pos_state << 3, 3, n)
        elif n < 16:
            rc.bit(self.choice, 0, 1)
            rc.bit(self.choice, 1, 0)
            rc.tree(self.mid, pos_state << 3, 3, n - 8)
        else:
            rc.bit(self.choice, 0, 1)
            rc.bit(self.choice, 1, 1)
            rc.tree(self.high, 0, 8, n - 16)


def _parse(data, dict_size, chain=8):
    """Greedy (literal | (distance, length)) parse; distances up to dict_size, lengths 3..273."""
    ops, heads, i, n = [], {}, 0, len(data)
    while i < n:
        best_len, best_dist = 0, 0
        if i + 3 <= n:
            for j in reversed(heads.get(data[i:i + 3], ())):
                dist = i - j
                if dist > dict_size:
                    break
                k = 0
                while k < MATCH_MAX and i + k < n and data[j + k] == data[i + k]:
                    k += 1
                if k > best_len:
                    best_len, best_dist = k, dist
        step = best_len if best_len >= 3 else 1
        for p in range(i, min(i + step, n - 2)):
            lst = heads.setdefault(data[p:p + 3], [])
            lst.append(p)
            if len(lst) > chain:
                del lst[0]
        ops.append((best_dist, best_len) if best_len >= 3 else None)
        i += step
    return ops


def encode(data, lc=3, lp=0, pb=2, dict_size=DICT, header_dict=None):
    """One alone block: header with the known size, range-coded data, no end marker. Matches reach back at most
    dict_size; the header says header_dict (default dict_size)."""
    data = bytes(data)
    rc = _RangeEnc()
    lit = [_P0] * (0x300 << (lc + lp))
    is_match = [_P0] * (12 << 4)
    is_rep = [_P0] * 12
    pos_slot = [_P0] * (4 << 6)
    pos_special = [_P0] * (1 + 114)
    align = [_P0] * 16
    length = _LenEnc()
    state, rep0, pos = 0, 0, 0
    pb_mask, lp_mask = (1 << pb) - 1, (1 << lp) - 1
    for op in _parse(data, dict_size):
        pos_state = pos & pb_mask
        if op is None:
            rc.bit(is_match, (state << 4) + pos_state, 0)
            prev = data[pos - 1] if pos else 0
            base = 0x300 * (((pos & lp_mask) << lc) + (prev >> (8 - lc)))
            byte, sym = data[pos], 1
            if state >= 7:
                match = data[pos - rep0 - 1]
                i = 7
                while i >= 0:
                    mbit = (match >> i) & 1
                    b = (byte >> i) & 1
                    rc.bit(lit, base + ((1 + mbit) << 8) + sym, b)
                    sym = (sym << 1) | b
                    i -= 1
                    if mbit != b:
                        break
                while i >= 0:
                    b = (byte >> i) & 1
                    rc.bit(lit, base + sym, b)
                    sym = (sym << 1) | b
                    i -= 1
            else:
                for i in range(7, -1, -1):
                    b = (byte >> i) & 1
                    rc.bit(lit, base + sym, b)
                    sym = (sym << 1) | b
            state = 0 if state < 4 else (state - 3 if state < 10 else state - 6)
            pos += 1
            continue
        dist, n = op
        rc.bit(is_match, (state << 4) + pos_state, 1)
        rc.bit(is_rep, state, 0)
        length.encode(rc, n - 2, pos_state)
        state = 7 if state < 7 else 10
        d = dist - 1
        if d < 4:
            slot = d
        else:
            top = d.bit_length() - 1
            slot = (top << 1) | ((d >> (top - 1)) & 1)
        rc.tree(pos_slot, min(n - 2, 3) << 6, 6, slot)
        if slot >= 4:
            bits = (slot >> 1) - 1
            base = (2 | (slot & 1)) << bits
            reduced = d - base
            if slot < 14:
                rc.reverse(pos_special, base - slot, bits, reduced)
            else:
                rc.direct(reduced >> 4, bits - 4)
                rc.reverse(align, 0, 4, reduced & 15)
        rep0 = d
        pos += n
    props = (pb * 5 + lp) * 9 + lc
    header_dict = dict_size if header_dict is None else header_dict
    header = bytes([props]) + header_dict.to_bytes(4, "little") + len(data).to_bytes(8, "little")
    return header + rc.flush()


def oracle_check(stream, plain):
    """liblzma must decode the alone stream to plain and stop exactly at its end (no end marker, nothing left over)."""
    d = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    if d.decompress(stream) != plain or not d.eof or d.unused_data:
        raise AssertionError("liblzma does not decode the synthetic stream to its plaintext, ending at its end")
    return stream
