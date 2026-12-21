/* addons/port_kit/native/test/devjobs/estimate_sweeps.h
 * Fixed input sweeps for the SPU estimate helpers (pk_spu_frsqest, pk_spu_frest, pk_spu_fi), shared by test_units.cpp
 * and estimates_oracle.sh so both hash exactly the same inputs. Each sweep feeds one function a fixed input set and
 * returns an FNV-1a hash of its results. PK_EST_GOLDEN_* are the hashes of the reference runtime's own results (a port's
 * patched ps3recomp helpers), measured with estimates_oracle.sh; the unit test checks Loom's functions give the same. C and C++. */
#ifndef PK_ESTIMATE_SWEEPS_H
#define PK_ESTIMATE_SWEEPS_H

#include <stdint.h>

/* measured by estimates_oracle.sh against a port's patched tree (ps3recomp ae92407 with its patch series); the flake's
 * estimates_oracle check gets the same from the carried SPU lifter tree, lift/spu/ps3recomp */
#define PK_EST_GOLDEN_FRSQEST 0xD150CDA4E3FB1DA5ull
#define PK_EST_GOLDEN_PAIRS 0xF6D46AE8BA03680Bull
#define PK_EST_GOLDEN_FI 0xDDCE53B1E92A9142ull
#define PK_EST_GOLDEN_FREST 0xB1486FE709DC4175ull
#define PK_EST_GOLDEN_FREST_PAIRS 0x95B89625E5BC1BE4ull

typedef uint32_t (*pk_est_f1)(uint32_t);
typedef uint32_t (*pk_est_f2)(uint32_t, uint32_t);

static inline uint64_t pk_est_mix(uint64_t h, uint32_t v)
{
    for (int i = 0; i < 4; i++) {
        h ^= (v >> (8 * i)) & 0xFFu;
        h *= 0x100000001B3ull;
    }
    return h;
}
static inline uint32_t pk_est_rng(uint64_t* s)
{
    *s ^= *s << 13;
    *s ^= *s >> 7;
    *s ^= *s << 17;
    return (uint32_t)(*s >> 16);
}
/* frsqest over every sign, exponent and table index (x >> 18 = 0..16383), each with four patterns in the low 18 bits */
static inline uint64_t pk_est_hash_frsqest(pk_est_f1 frsqest)
{
    static const uint32_t low[4] = {0, 0x3FFFFu, 0x2A5A5u, 0x15A5Au};
    uint64_t h = 0xCBF29CE484222325ull;
    for (uint32_t k = 0; k < 16384u; k++)
        for (int j = 0; j < 4; j++) h = pk_est_mix(h, frsqest((k << 18) | low[j]));
    return h;
}
/* fi(|x|, frsqest(x)), the pairing the ISA describes, over 2^22 inputs spread across every word */
static inline uint64_t pk_est_hash_pairs(pk_est_f1 frsqest, pk_est_f2 fi)
{
    uint64_t h = 0xCBF29CE484222325ull;
    for (uint32_t i = 0; i < (1u << 22); i++) {
        const uint32_t x = i * 0x9E3779B1u + 0x7F4A7C15u;
        h = pk_est_mix(h, fi(x & 0x7FFFFFFFu, frsqest(x)));
    }
    return h;
}
/* frest over the same inputs as the frsqest sweep: every sign, exponent and table index, four low-bit patterns each */
static inline uint64_t pk_est_hash_frest(pk_est_f1 frest) { return pk_est_hash_frsqest(frest); }
/* fi(x, frest(x)), the pairing the ISA describes for frest, over the same 2^22 inputs as the frsqest pairs */
static inline uint64_t pk_est_hash_frest_pairs(pk_est_f1 frest, pk_est_f2 fi)
{
    uint64_t h = 0xCBF29CE484222325ull;
    for (uint32_t i = 0; i < (1u << 22); i++) {
        const uint32_t x = i * 0x9E3779B1u + 0x7F4A7C15u;
        h = pk_est_mix(h, fi(x, frest(x)));
    }
    return h;
}
/* fi on arbitrary operands: 2^22 random pairs; 2^20 with rb's exponent forced to 0 and to 255; and every step with a
 * +0 and a -0 base (the sign rule for a zero base) */
static inline uint64_t pk_est_hash_fi(pk_est_f2 fi)
{
    uint64_t h = 0xCBF29CE484222325ull, s = 0x243F6A8885A308D3ull;
    for (uint32_t i = 0; i < (1u << 22); i++) {
        const uint32_t a = pk_est_rng(&s), b = pk_est_rng(&s);
        h = pk_est_mix(h, fi(a, b));
    }
    for (uint32_t i = 0; i < (1u << 20); i++) {
        const uint32_t a = pk_est_rng(&s), b = pk_est_rng(&s) & 0x807FFFFFu;
        h = pk_est_mix(h, fi(a, b));
        h = pk_est_mix(h, fi(a, b | 0x7F800000u));
    }
    for (uint32_t step = 0; step < 1024u; step++)
        for (uint32_t sign = 0; sign < 2u; sign++) {
            const uint32_t a = pk_est_rng(&s);
            h = pk_est_mix(h, fi(a, (sign << 31) | step));
        }
    return h;
}

#endif
