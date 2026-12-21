/* addons/port_kit/native/lzma/pk_lzma.cpp: the LZMA decoder (see pk_lzma.h). Written for Loom from the published
 * description of the LZMA format (the LZMA specification in the public-domain LZMA SDK); no decoder code is taken
 * from it or from any other implementation.
 *
 * Streaming works on whole symbols: a symbol (a literal, a match or a short rep) is decoded only when at least
 * PK_LZMA_LOOKAHEAD input bytes are buffered, or when the input is final, so a symbol is never split across calls.
 * Output is resumable: a match longer than the output space keeps its remaining length for the next call. */
#include "pk_lzma.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace {

constexpr unsigned kLookahead = 20;   /* the most input one symbol can consume */
constexpr unsigned kProbBits = 11, kMoveBits = 5;
constexpr uint32_t kTop = 1u << 24;
constexpr unsigned kStates = 12, kPosBitsMax = 4, kLenToPosStates = 4, kAlignBits = 4, kEndPosModel = 14;
constexpr unsigned kFullDistances = 128, kMatchMin = 2, kDictMin = 4096;
constexpr unsigned kBuf = 4096;

struct LenProbs {
    uint16_t choice, choice2, low[1 << kPosBitsMax][8], mid[1 << kPosBitsMax][8], high[256];
};

struct Probs {
    uint16_t is_match[kStates << kPosBitsMax], is_rep[kStates], is_rep_g0[kStates], is_rep_g1[kStates],
        is_rep_g2[kStates], is_rep0_long[kStates << kPosBitsMax];
    uint16_t pos_slot[kLenToPosStates][64], pos[1 + kFullDistances - kEndPosModel], align[1 << kAlignBits];
    LenProbs len, rep_len;
};

enum Phase { HEADER, RC_INIT, RUN, END, FAILED };

}  // namespace

struct pk_lzma {
    Phase phase;
    int result;                 /* the sticky DONE or error code */
    char message[160];
    /* properties */
    unsigned lc, lp, pb;
    uint32_t dict_size;         /* declared (at least kDictMin) */
    uint32_t max_dict;
    uint64_t size;              /* declared uncompressed size, or PK_LZMA_SIZE_UNKNOWN */
    bool raw;
    /* buffered input */
    uint8_t buf[kBuf];
    size_t buf_pos, buf_len;
    bool input_short;           /* a symbol needed more input than was there */
    uint64_t total_in, total_out;
    /* range decoder */
    uint32_t range, code;
    /* model */
    uint16_t* lit;
    Probs p;
    unsigned state;
    uint32_t rep[4];
    /* dictionary window */
    uint8_t* win;
    uint32_t win_pos;
    bool win_full;
    uint32_t pending;           /* bytes still to copy from the current match */
    uint8_t header[13];
    unsigned header_len;
};

namespace {

int fail(pk_lzma* d, int code, const char* what) {
    std::snprintf(d->message, sizeof d->message, "lzma: %s (at output offset %llu)", what,
                  (unsigned long long)d->total_out);
    d->phase = FAILED;
    d->result = code;
    return code;
}

void init_probs(uint16_t* p, size_t n) {
    for (size_t i = 0; i < n; i++) p[i] = 1u << (kProbBits - 1);
}

uint8_t next_byte(pk_lzma* d) {
    if (d->buf_pos >= d->buf_len) {
        d->input_short = true;
        return 0;
    }
    return d->buf[d->buf_pos++];
}

void normalize(pk_lzma* d) {
    if (d->range < kTop) {
        d->range <<= 8;
        d->code = (d->code << 8) | next_byte(d);
    }
}

unsigned bit(pk_lzma* d, uint16_t* prob) {
    uint32_t bound = (d->range >> kProbBits) * *prob;
    unsigned b;
    if (d->code < bound) {
        d->range = bound;
        *prob = (uint16_t)(*prob + (((1u << kProbBits) - *prob) >> kMoveBits));
        b = 0;
    } else {
        d->range -= bound;
        d->code -= bound;
        *prob = (uint16_t)(*prob - (*prob >> kMoveBits));
        b = 1;
    }
    normalize(d);
    return b;
}

uint32_t direct_bits(pk_lzma* d, unsigned n, bool* corrupt) {
    uint32_t res = 0;
    while (n--) {
        d->range >>= 1;
        d->code -= d->range;
        uint32_t t = 0u - (d->code >> 31);
        d->code += d->range & t;
        if (d->code == d->range) *corrupt = true;
        normalize(d);
        res = (res << 1) + (t + 1);
    }
    return res;
}

unsigned tree(pk_lzma* d, uint16_t* probs, unsigned n) {
    unsigned m = 1;
    for (unsigned i = 0; i < n; i++) m = (m << 1) + bit(d, &probs[m]);
    return m - (1u << n);
}

unsigned tree_reverse(pk_lzma* d, uint16_t* probs, unsigned n) {
    unsigned m = 1, sym = 0;
    for (unsigned i = 0; i < n; i++) {
        unsigned b = bit(d, &probs[m]);
        m = (m << 1) + b;
        sym |= b << i;
    }
    return sym;
}

unsigned decode_len(pk_lzma* d, LenProbs* l, unsigned pos_state) {
    if (!bit(d, &l->choice)) return tree(d, l->low[pos_state], 3);
    if (!bit(d, &l->choice2)) return 8 + tree(d, l->mid[pos_state], 3);
    return 16 + tree(d, l->high, 8);
}

uint32_t decode_distance(pk_lzma* d, unsigned len, bool* corrupt) {
    unsigned len_state = len < kLenToPosStates - 1 ? len : kLenToPosStates - 1;
    unsigned slot = tree(d, d->p.pos_slot[len_state], 6);
    if (slot < 4) return slot;
    unsigned nbits = (slot >> 1) - 1;
    uint32_t dist = (2u | (slot & 1u)) << nbits;
    if (slot < kEndPosModel) return dist + tree_reverse(d, d->p.pos + dist - slot, nbits);
    dist += direct_bits(d, nbits - kAlignBits, corrupt) << kAlignBits;
    return dist + tree_reverse(d, d->p.align, kAlignBits);
}

uint8_t win_get(const pk_lzma* d, uint32_t dist) {  /* dist >= 1 bytes back */
    uint32_t i = d->win_pos >= dist ? d->win_pos - dist : d->dict_size - dist + d->win_pos;
    return d->win[i];
}

void put(pk_lzma* d, uint8_t b, uint8_t* out, size_t* produced) {
    d->win[d->win_pos++] = b;
    if (d->win_pos == d->dict_size) {
        d->win_pos = 0;
        d->win_full = true;
    }
    out[(*produced)++] = b;
    d->total_out++;
}

bool size_known(const pk_lzma* d) { return d->size != PK_LZMA_SIZE_UNKNOWN; }
uint64_t remaining(const pk_lzma* d) { return d->size - d->total_out; }

int setup(pk_lzma* d, uint8_t props, uint32_t dict, uint64_t size) {
    if (props >= 9 * 5 * 5) {
        char what[64];
        std::snprintf(what, sizeof what, "properties byte 0x%02x is above 0xe0", props);
        return fail(d, PK_LZMA_ERR_PROPS, what);
    }
    d->lc = props % 9;
    d->lp = (props / 9) % 5;
    d->pb = props / 45;
    d->dict_size = dict < kDictMin ? kDictMin : dict;
    d->size = size;
    if (d->dict_size > d->max_dict) {
        char what[96];
        std::snprintf(what, sizeof what, "the stream declares a %u-byte dictionary, above the limit of %u", dict,
                      d->max_dict);
        return fail(d, PK_LZMA_ERR_LIMIT, what);
    }
    size_t nlit = (size_t)0x300 << (d->lc + d->lp);
    d->lit = (uint16_t*)std::malloc(nlit * sizeof(uint16_t));
    d->win = (uint8_t*)std::malloc(d->dict_size);
    if (!d->lit || !d->win) return fail(d, PK_LZMA_ERR_LIMIT, "out of memory");
    init_probs(d->lit, nlit);
    init_probs((uint16_t*)&d->p, sizeof d->p / sizeof(uint16_t));
    d->phase = RC_INIT;
    return PK_LZMA_MORE;
}

pk_lzma* make(uint32_t max_dict) {
    pk_lzma* d = (pk_lzma*)std::calloc(1, sizeof(pk_lzma));
    if (d) d->max_dict = max_dict ? max_dict : 64u << 20;
    return d;
}

/* Decode one symbol. Returns PK_LZMA_MORE to go on, DONE at the end marker, or an error. */
int symbol(pk_lzma* d, uint8_t* out, size_t* produced) {
    unsigned pos_state = (unsigned)(d->total_out & ((1u << d->pb) - 1));
    unsigned s = d->state;
    if (!bit(d, &d->p.is_match[(s << kPosBitsMax) + pos_state])) {
        if (size_known(d) && remaining(d) == 0) return fail(d, PK_LZMA_ERR_SIZE, "data continues past the declared size");
        uint8_t prev = (d->total_out || d->win_full) ? win_get(d, 1) : 0;
        uint16_t* probs = d->lit + 0x300 * ((((uint32_t)d->total_out & ((1u << d->lp) - 1)) << d->lc) + (prev >> (8 - d->lc)));
        unsigned sym = 1;
        if (s >= 7) {
            unsigned match_byte = win_get(d, d->rep[0] + 1);
            do {
                unsigned match_bit = (match_byte >> 7) & 1;
                match_byte <<= 1;
                unsigned b = bit(d, &probs[((1 + match_bit) << 8) + sym]);
                sym = (sym << 1) | b;
                if (match_bit != b) break;
            } while (sym < 0x100);
        }
        while (sym < 0x100) sym = (sym << 1) | bit(d, &probs[sym]);
        put(d, (uint8_t)sym, out, produced);
        d->state = s < 4 ? 0 : s < 10 ? s - 3 : s - 6;
        return PK_LZMA_MORE;
    }
    unsigned len;
    if (bit(d, &d->p.is_rep[s])) {
        if (size_known(d) && remaining(d) == 0) return fail(d, PK_LZMA_ERR_SIZE, "data continues past the declared size");
        if (d->total_out == 0) return fail(d, PK_LZMA_ERR_DATA, "a repeated match before any output");
        if (!bit(d, &d->p.is_rep_g0[s])) {
            if (!bit(d, &d->p.is_rep0_long[(s << kPosBitsMax) + pos_state])) {
                d->state = s < 7 ? 9 : 11;
                put(d, win_get(d, d->rep[0] + 1), out, produced);
                return PK_LZMA_MORE;
            }
        } else {
            uint32_t dist;
            if (!bit(d, &d->p.is_rep_g1[s])) {
                dist = d->rep[1];
            } else {
                if (!bit(d, &d->p.is_rep_g2[s])) {
                    dist = d->rep[2];
                } else {
                    dist = d->rep[3];
                    d->rep[3] = d->rep[2];
                }
                d->rep[2] = d->rep[1];
            }
            d->rep[1] = d->rep[0];
            d->rep[0] = dist;
        }
        len = decode_len(d, &d->p.rep_len, pos_state);
        d->state = s < 7 ? 8 : 11;
    } else {
        d->rep[3] = d->rep[2];
        d->rep[2] = d->rep[1];
        d->rep[1] = d->rep[0];
        len = decode_len(d, &d->p.len, pos_state);
        d->state = s < 7 ? 7 : 10;
        bool corrupt = false;
        d->rep[0] = decode_distance(d, len, &corrupt);
        if (corrupt) return fail(d, PK_LZMA_ERR_DATA, "corrupt distance bits");
        if (d->rep[0] == 0xFFFFFFFFu) {
            if (d->input_short) return PK_LZMA_MORE;  /* caught by the caller as truncation */
            if (size_known(d) && remaining(d) != 0)
                return fail(d, PK_LZMA_ERR_SIZE, "the end marker comes before the declared size");
            if (d->code != 0) return fail(d, PK_LZMA_ERR_DATA, "the range coder is not clean at the end marker");
            return PK_LZMA_DONE;
        }
        if (size_known(d) && remaining(d) == 0) return fail(d, PK_LZMA_ERR_SIZE, "data continues past the declared size");
        if (d->rep[0] >= d->dict_size) {
            char what[112];
            std::snprintf(what, sizeof what, "a match %u bytes back reaches past the declared %u-byte dictionary",
                          d->rep[0] + 1, d->dict_size);
            return fail(d, PK_LZMA_ERR_DIST, what);
        }
        if (!d->win_full && d->rep[0] >= d->win_pos) {
            char what[96];
            std::snprintf(what, sizeof what, "a match %u bytes back reaches before the start of the output",
                          d->rep[0] + 1);
            return fail(d, PK_LZMA_ERR_DIST, what);
        }
    }
    len += kMatchMin;
    if (size_known(d) && remaining(d) < len) return fail(d, PK_LZMA_ERR_SIZE, "a match runs past the declared size");
    d->pending = len;
    return PK_LZMA_MORE;
}

}  // namespace

extern "C" {

pk_lzma* pk_lzma_new(uint32_t max_dict) { return make(max_dict); }

pk_lzma* pk_lzma_new_raw(uint8_t props, uint32_t dict, uint64_t size, uint32_t max_dict) {
    pk_lzma* d = make(max_dict);
    if (d) {
        d->raw = true;
        setup(d, props, dict, size);
    }
    return d;
}

void pk_lzma_free(pk_lzma* d) {
    if (!d) return;
    std::free(d->lit);
    std::free(d->win);
    std::free(d);
}

const char* pk_lzma_message(const pk_lzma* d) { return d ? d->message : "lzma: no decoder"; }
uint64_t pk_lzma_total_in(const pk_lzma* d) { return d->total_in; }
uint64_t pk_lzma_total_out(const pk_lzma* d) { return d->total_out; }

int pk_lzma_props(const pk_lzma* d, unsigned* lc, unsigned* lp, unsigned* pb, uint32_t* dict, uint64_t* size) {
    if (d->phase == HEADER || (d->phase == FAILED && !d->lit)) return 0;
    if (lc) *lc = d->lc;
    if (lp) *lp = d->lp;
    if (pb) *pb = d->pb;
    if (dict) *dict = d->dict_size;
    if (size) *size = d->size;
    return 1;
}

int pk_lzma_decode(pk_lzma* d, const uint8_t* in, size_t* in_len, uint8_t* out, size_t* out_len, int finish) {
    size_t in_avail = *in_len, out_cap = *out_len, used = 0, produced = 0;
    *in_len = 0;
    *out_len = 0;
    if (d->phase == FAILED || d->phase == END) return d->result;
    for (;;) {
        /* top up the buffer */
        if (d->buf_pos > 0 && d->buf_pos == d->buf_len) d->buf_pos = d->buf_len = 0;
        if (used < in_avail && (d->buf_len < kBuf || d->buf_pos > 0)) {
            if (d->buf_pos > 0) {
                std::memmove(d->buf, d->buf + d->buf_pos, d->buf_len - d->buf_pos);
                d->buf_len -= d->buf_pos;
                d->buf_pos = 0;
            }
            size_t n = in_avail - used < kBuf - d->buf_len ? in_avail - used : kBuf - d->buf_len;
            std::memcpy(d->buf + d->buf_len, in + used, n);
            d->buf_len += n;
            used += n;
            d->total_in += n;
        }
        size_t avail = d->buf_len - d->buf_pos;
        bool last = finish && used == in_avail;
        int r = PK_LZMA_MORE;
        if (d->phase == HEADER) {
            while (d->header_len < 13 && d->buf_pos < d->buf_len) d->header[d->header_len++] = d->buf[d->buf_pos++];
            if (d->header_len < 13) {
                if (last) r = fail(d, PK_LZMA_ERR_TRUNCATED, "the input ends inside the 13-byte header");
                else break;
            } else {
                uint32_t dict = 0;
                uint64_t size = 0;
                for (int i = 0; i < 4; i++) dict |= (uint32_t)d->header[1 + i] << (8 * i);
                for (int i = 0; i < 8; i++) size |= (uint64_t)d->header[5 + i] << (8 * i);
                r = setup(d, d->header[0], dict, size);
            }
        } else if (d->phase == RC_INIT) {
            if (avail < 5) {
                if (last) r = fail(d, PK_LZMA_ERR_TRUNCATED, "the input ends before the range coder starts");
                else break;
            } else {
                if (d->buf[d->buf_pos] != 0) {
                    r = fail(d, PK_LZMA_ERR_DATA, "the range coder's first byte is not zero");
                } else {
                    d->code = 0;
                    for (int i = 1; i < 5; i++) d->code = (d->code << 8) | d->buf[d->buf_pos + i];
                    d->buf_pos += 5;
                    d->range = 0xFFFFFFFFu;
                    d->phase = RUN;
                    if (d->code == d->range) r = fail(d, PK_LZMA_ERR_DATA, "the range coder starts corrupt");
                }
            }
        } else {  /* RUN */
            if (d->pending) {
                if (produced == out_cap) break;
                while (d->pending && produced < out_cap) {
                    put(d, win_get(d, d->rep[0] + 1), out, &produced);
                    d->pending--;
                }
                continue;
            }
            if (size_known(d) && remaining(d) == 0 && d->code == 0) {
                d->phase = END;
                d->result = PK_LZMA_DONE;
                break;
            }
            if (avail < kLookahead && !last) {
                if (used == in_avail) break;  /* wait for more input */
                continue;
            }
            if (produced == out_cap && !(size_known(d) && remaining(d) == 0)) break;
            size_t before = d->buf_pos;
            d->input_short = false;
            r = symbol(d, out, &produced);
            if (d->input_short && d->phase != FAILED) {
                d->buf_pos = before;  /* unreachable with the lookahead unless the input is final */
                r = fail(d, PK_LZMA_ERR_TRUNCATED, "the input ends inside the stream");
            } else if (r == PK_LZMA_DONE) {
                d->phase = END;
                d->result = PK_LZMA_DONE;
            }
            /* Input used up before the declared size is not truncation by itself: the last symbols of a stream
             * without an end marker can decode from bytes the range coder already holds. A real read past the end
             * sets input_short above. Each symbol outputs at least one byte (or a match) or ends the stream, so
             * the loop still ends. */
        }
        if (r != PK_LZMA_MORE) break;
    }
    /* When the stream is over, unread buffered input is handed back: *in_len marks where the stream ended in this
     * call's input, and total_in becomes the stream's exact length. */
    if (d->phase == END) {
        size_t extra = d->buf_len - d->buf_pos;
        used -= extra < used ? extra : used;
        d->total_in -= extra;
        d->buf_len = d->buf_pos;
    }
    *in_len = used;
    *out_len = produced;
    if (d->phase == END) return PK_LZMA_DONE;
    if (d->phase == FAILED) return d->result;
    return PK_LZMA_MORE;
}

int pk_lzma_decode_all(const uint8_t* in, size_t in_len, uint8_t* out, size_t out_cap, size_t* out_len,
                       uint32_t max_dict) {
    pk_lzma* d = pk_lzma_new(max_dict);
    if (!d) return PK_LZMA_ERR_LIMIT;
    size_t il = in_len, ol = out_cap;
    int r = pk_lzma_decode(d, in, &il, out, &ol, 1);
    *out_len = ol;
    if (r == PK_LZMA_MORE && ol == out_cap) {
        /* The output is full: the stream may still end here (its end marker needs no space). */
        uint8_t spare;
        size_t il2 = in_len - il, ol2 = 1;
        r = pk_lzma_decode(d, in + il, &il2, &spare, &ol2, 1);
        if (ol2) r = PK_LZMA_ERR_SIZE;
    }
    if (r == PK_LZMA_MORE) r = PK_LZMA_ERR_TRUNCATED;
    pk_lzma_free(d);
    return r;
}

}  // extern "C"
