/* addons/port_kit/native/spu_rt/pk_spu_float.h
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * SPU single-precision arithmetic as plain native functions, for native rewrites of SPU job bodies that must be
 * bit-exact with their reference. This is ISA semantics compiled natively (kz3-godot docs/route-b.md s.3.3, "the SPU float helpers
 * are ISA semantics ... and stay as the bit-exact reference for rewrites"); it models no SPU state.
 *
 * WHICH semantics. The reference the gates compare against is the frozen recomp port's lifted SPU code, which runs on
 * ps3recomp's helpers (KZ3 patches 1035-1106, MIT). Those are NOT the hardware's in every bit: they use the host's IEEE
 * single operations under the default rounding mode (round to nearest even, gradual underflow), and recompute exactly,
 * under the SPU's own rules (truncation, no Inf/NaN, exponent 255 an ordinary binade, saturation at +-Smax), only the
 * lanes where an operand or the host result has biased exponent 255; fused multiply-adds are correctly rounded and
 * then flushed to a signed zero when the result is subnormal. The functions below reproduce exactly that:
 *   - pk_spu_fa/fs/fm:   host IEEE op; a result with exponent 255 -> the exact SPU lane value;
 *   - pk_spu_fma/fms/fnms: exponent-255 operand or result -> exact SPU lane; else the correctly rounded fused value,
 *     a subnormal result -> +-0 (sign kept);
 *   - conversions cfltu/cflts (scale 2^(173-i8), clamp, truncate), cuflt/csflt (scale 2^(i8-155), one rounding);
 *   - compares fceq/fcgt/fcmeq/fcmgt (host compares; exponent-255 lanes by the SPU's ordering);
 *   - frsqest and frest (tables of RPCS3's values, see below) and fi (the reference's rounding), with fi_exact beside it.
 * The hardware's own semantics are public too, as the *_exact functions (fa, fm, fma, the four conversions, the four
 * compares, fi; see "hardware-exact functions" below), each separate from its default and never used by it except on
 * exponent-255 lanes.
 * A hardware-exact mode (truncating fa/fm) is possible with the *_exact lane functions here, but it would differ from
 * the frozen port and from every existing capture; switching is a project decision (fidelity tolerance, kz3-godot docs/route-b.md Q9).
 *
 * The exact lane code (pk_spu__sf_pack .. pk_spu__cfl_lane) is NoahBPeterson's "spu: hardware-exact float semantics"
 * (sp00nznet/ps3recomp PR #287, MIT, Copyright (c) 2026 Ned Heller / sp00nznet and contributors), as carried by
 * ps3recomp's runtime/spu/spu_helpers.h in the KZ3 tree; reformatted, same operations.
 *
 * Build rules (checked by addons/port_kit/native/test/devjobs/test_units.cpp): no -ffast-math, -ffp-contract=off, SSE2 float math
 * (x86-64 default), and worker threads run with the default MXCSR (no FTZ/DAZ, round to nearest): pk_spu_fpenv_ok().
 * Needs a compiler with unsigned __int128 (GCC, Clang, llvm-mingw); MSVC is not supported. */
#ifndef PK_SPU_FLOAT_H
#define PK_SPU_FLOAT_H

#include <math.h>
#include <stdint.h>
#include <string.h>
#if defined(__SSE__) || defined(__x86_64__)
#include <xmmintrin.h>
#define PK_SPU_X86 1
#endif

/* ---- bit casts ---- */
static inline float pk_spu_f(uint32_t b)
{
    float f;
    memcpy(&f, &b, 4);
    return f;
}
static inline uint32_t pk_spu_b(float f)
{
    uint32_t b;
    memcpy(&b, &f, 4);
    return b;
}
static inline int pk_spu_x255(uint32_t v) { return (v & 0x7F800000u) == 0x7F800000u; }

/* ---- exact SPU lanes (PR #287) ---- */
static inline uint32_t pk_spu__sf_pack(uint32_t sign, unsigned __int128 sig, int e2)
{
    const uint64_t hi = (uint64_t)(sig >> 64), lo = (uint64_t)sig;
    const int top = hi ? 127 - __builtin_clzll(hi) : 63 - __builtin_clzll(lo);
    const int biased = top + e2 + 127;
    if (biased > 255) return sign | 0x7FFFFFFFu;
    if (biased < 1) return 0;
    const uint32_t m24 = top >= 23 ? (uint32_t)(sig >> (top - 23)) : (uint32_t)(sig << (23 - top));
    return sign | ((uint32_t)biased << 23) | (m24 & 0x7FFFFFu);
}
static inline int pk_spu__sf_split(uint32_t x, uint32_t* sig, int* e2)
{
    const uint32_t be = (x >> 23) & 0xFFu;
    if (!be) return 0;
    *sig = (x & 0x7FFFFFu) | 0x800000u;
    *e2 = (int)be - 150;
    return 1;
}
static inline uint32_t pk_spu__sf_sum(uint32_t s1, uint64_t m1, int e1, uint32_t s2, uint64_t m2, int e2)
{
    if (e1 < e2) {
        uint32_t ts = s1; s1 = s2; s2 = ts;
        uint64_t tm = m1; m1 = m2; m2 = tm;
        int te = e1; e1 = e2; e2 = te;
    }
    const int d = e1 - e2;
    if (d > 79) {
        if (s1 == s2) return pk_spu__sf_pack(s1, m1, e1);
        return pk_spu__sf_pack(s1, ((unsigned __int128)m1 << 1) - 1, e1 - 1);
    }
    const unsigned __int128 a = (unsigned __int128)m1 << d, b = m2;
    if (s1 == s2) return pk_spu__sf_pack(s1, a + b, e2);
    if (a == b) return 0;
    return a > b ? pk_spu__sf_pack(s1, a - b, e2) : pk_spu__sf_pack(s2, b - a, e2);
}
static inline uint32_t pk_spu_fa_exact(uint32_t x, uint32_t y)
{
    uint32_t mx, my;
    int ex, ey;
    const int nx = pk_spu__sf_split(x, &mx, &ex), ny = pk_spu__sf_split(y, &my, &ey);
    if (!nx) return ny ? y : 0;
    if (!ny) return x;
    return pk_spu__sf_sum(x & 0x80000000u, mx, ex, y & 0x80000000u, my, ey);
}
static inline uint32_t pk_spu_fm_exact(uint32_t x, uint32_t y)
{
    uint32_t mx, my;
    int ex, ey;
    if (!pk_spu__sf_split(x, &mx, &ex) || !pk_spu__sf_split(y, &my, &ey)) return 0;
    return pk_spu__sf_pack((x ^ y) & 0x80000000u, (uint64_t)mx * my, ex + ey);
}
/* x*y + z with the product sign flipped by negp and z's sign by negc */
static inline uint32_t pk_spu_fma_exact(uint32_t x, uint32_t y, uint32_t z, uint32_t negp, uint32_t negc)
{
    uint32_t mx = 0, my = 0, mz = 0;
    int ex = 0, ey = 0, ez = 0;
    const int np = pk_spu__sf_split(x, &mx, &ex) & pk_spu__sf_split(y, &my, &ey);
    const int nz = pk_spu__sf_split(z, &mz, &ez);
    const uint32_t sp = ((x ^ y) & 0x80000000u) ^ negp, sz = (z & 0x80000000u) ^ negc;
    if (!np) return nz ? (sz | (z & 0x7FFFFFFFu)) : 0;
    const uint64_t p = (uint64_t)mx * my;
    if (!nz) return pk_spu__sf_pack(sp, p, ex + ey);
    return pk_spu__sf_sum(sp, p, ex + ey, sz, mz, ez);
}
static inline int64_t pk_spu__sf_key(uint32_t x)
{
    if (!(x & 0x7F800000u)) return 0;
    const int64_t m = x & 0x7FFFFFFFu;
    return (x & 0x80000000u) ? -m : m;
}
static inline int64_t pk_spu__sf_mag(uint32_t x) { return (x & 0x7F800000u) ? (int64_t)(x & 0x7FFFFFFFu) : 0; }
static inline uint32_t pk_spu__cfl_lane(uint32_t x, int scale, int is_unsigned)
{
    uint32_t m;
    int e;
    if (!pk_spu__sf_split(x, &m, &e)) return 0;
    const int sh = e + scale, neg = (x >> 31) != 0;
    if (is_unsigned) {
        if (neg) return 0;
        if (sh >= 9) return 0xFFFFFFFFu;
        return sh >= 0 ? m << sh : (sh <= -24 ? 0 : m >> -sh);
    }
    if (sh >= 8) return neg ? 0x80000000u : 0x7FFFFFFFu;
    const uint32_t v = sh >= 0 ? m << sh : (sh <= -24 ? 0 : m >> -sh);
    return neg ? 0u - v : v;
}

/* ---- the reference runtime's semantics (see the header comment) ---- */
static inline uint32_t pk_spu_fa(uint32_t a, uint32_t b)
{
    const uint32_t r = pk_spu_b(pk_spu_f(a) + pk_spu_f(b));
    return pk_spu_x255(r) ? pk_spu_fa_exact(a, b) : r;
}
static inline uint32_t pk_spu_fs(uint32_t a, uint32_t b)
{
    const uint32_t r = pk_spu_b(pk_spu_f(a) - pk_spu_f(b));
    return pk_spu_x255(r) ? pk_spu_fa_exact(a, b ^ 0x80000000u) : r;
}
static inline uint32_t pk_spu_fm(uint32_t a, uint32_t b)
{
    const uint32_t r = pk_spu_b(pk_spu_f(a) * pk_spu_f(b));
    return pk_spu_x255(r) ? pk_spu_fm_exact(a, b) : r;
}
/* correctly rounded float fma (one rounding). The product of two floats is exact in double, so the double sum has
 * one rounding; its rounding to float equals the fused result unless it sits exactly on a float midpoint or outside
 * the normal float range, which take fmaf (correctly rounded by C99 Annex F). The same rule as the reference. */
static inline float pk_spu__fmaf(float a, float b, float c)
{
#if defined(__FMA__)
    return __builtin_fmaf(a, b, c);
#else
    const double s = (double)a * (double)b + (double)c;
    uint64_t u;
    memcpy(&u, &s, sizeof u);
    const uint32_t e = (uint32_t)(u >> 52) & 0x7FFu;
    if ((u & 0x1FFFFFFFull) != 0x10000000ull && e - (1023u - 126u) < 254u) return (float)s;
    return fmaf(a, b, c);
#endif
}
static inline uint32_t pk_spu__fma4(uint32_t a, uint32_t b, uint32_t c, uint32_t negb, uint32_t negc)
{
    if (pk_spu_x255(a) | pk_spu_x255(b) | pk_spu_x255(c)) return pk_spu_fma_exact(a, b, c, negb, negc);
    uint32_t r = pk_spu_b(pk_spu__fmaf(pk_spu_f(a), pk_spu_f(b ^ negb), pk_spu_f(c ^ negc)));
    if (pk_spu_x255(r)) return pk_spu_fma_exact(a, b, c, negb, negc);
    if ((r & 0x7F800000u) == 0 && (r & 0x7FFFFFu)) r &= 0x80000000u; /* subnormal -> signed zero */
    return r;
}
/* a*b + c */
static inline uint32_t pk_spu_fma(uint32_t a, uint32_t b, uint32_t c) { return pk_spu__fma4(a, b, c, 0, 0); }
/* a*b - c */
static inline uint32_t pk_spu_fms(uint32_t a, uint32_t b, uint32_t c) { return pk_spu__fma4(a, b, c, 0, 0x80000000u); }
/* c - a*b */
static inline uint32_t pk_spu_fnms(uint32_t a, uint32_t b, uint32_t c) { return pk_spu__fma4(a, b, c, 0x80000000u, 0); }

static inline double pk_spu__pow2d(int e)
{
    const uint64_t u = (uint64_t)(1023 + e) << 52;
    double d;
    memcpy(&d, &u, 8);
    return d;
}
/* float -> u32 of a * 2^(173-i8), clamped to [0, 2^32-1], truncated */
static inline uint32_t pk_spu_cfltu(uint32_t a, int i8)
{
    if (pk_spu_x255(a)) return pk_spu__cfl_lane(a, 173 - (i8 & 0xFF), 1);
    double v = (double)pk_spu_f(a) * pk_spu__pow2d(173 - i8);
    if (!(v > 0.0)) return 0;
    if (v > 4294967295.0) v = 4294967295.0;
    return (uint32_t)v;
}
/* float -> s32 of a * 2^(173-i8), clamped, truncated */
static inline uint32_t pk_spu_cflts(uint32_t a, int i8)
{
    if (pk_spu_x255(a)) return pk_spu__cfl_lane(a, 173 - (i8 & 0xFF), 0);
    double v = (double)pk_spu_f(a) * pk_spu__pow2d(173 - i8);
    if (v > 2147483647.0) v = 2147483647.0;
    if (v < -2147483648.0) v = -2147483648.0;
    return (uint32_t)(int32_t)v;
}
/* u32 -> float of a * 2^(i8-155), one rounding */
static inline uint32_t pk_spu_cuflt(uint32_t a, int i8)
{
    const uint32_t r = pk_spu_b((float)((double)a * pk_spu__pow2d(i8 - 155)));
    if (pk_spu_x255(r)) return a ? pk_spu__sf_pack(0, a, -(155 - (i8 & 0xFF))) : 0;
    return r;
}
/* s32 -> float of a * 2^(i8-155), one rounding */
static inline uint32_t pk_spu_csflt(uint32_t a, int i8)
{
    const int32_t s = (int32_t)a;
    const uint32_t r = pk_spu_b((float)((double)s * pk_spu__pow2d(i8 - 155)));
    if (pk_spu_x255(r))
        return s ? pk_spu__sf_pack(s < 0 ? 0x80000000u : 0, s < 0 ? 0u - a : a, -(155 - (i8 & 0xFF))) : 0;
    return r;
}
/* compares: all-ones / zero masks */
static inline uint32_t pk_spu_fceq(uint32_t a, uint32_t b)
{
    if (pk_spu_x255(a) | pk_spu_x255(b)) return pk_spu__sf_key(a) == pk_spu__sf_key(b) ? 0xFFFFFFFFu : 0u;
    return pk_spu_f(a) == pk_spu_f(b) ? 0xFFFFFFFFu : 0u;
}
static inline uint32_t pk_spu_fcgt(uint32_t a, uint32_t b)
{
    if (pk_spu_x255(a) | pk_spu_x255(b)) return pk_spu__sf_key(a) > pk_spu__sf_key(b) ? 0xFFFFFFFFu : 0u;
    return pk_spu_f(a) > pk_spu_f(b) ? 0xFFFFFFFFu : 0u;
}
static inline uint32_t pk_spu_fcmeq(uint32_t a, uint32_t b)
{
    if (pk_spu_x255(a) | pk_spu_x255(b)) return pk_spu__sf_mag(a) == pk_spu__sf_mag(b) ? 0xFFFFFFFFu : 0u;
    return fabsf(pk_spu_f(a)) == fabsf(pk_spu_f(b)) ? 0xFFFFFFFFu : 0u;
}
static inline uint32_t pk_spu_fcmgt(uint32_t a, uint32_t b)
{
    if (pk_spu_x255(a) | pk_spu_x255(b)) return pk_spu__sf_mag(a) > pk_spu__sf_mag(b) ? 0xFFFFFFFFu : 0u;
    return fabsf(pk_spu_f(a)) > fabsf(pk_spu_f(b)) ? 0xFFFFFFFFu : 0u;
}

/* ---- hardware-exact functions ----
 * The SPU's own rules, for a native body whose reference is the hardware rather than the reference runtime: every
 * conversion truncates, exponent 255 is an ordinary binade (no Inf or NaN), denormal inputs are zero, and results
 * saturate at the largest magnitude. These are the internal exact lanes (pk_spu__cfl_lane, pk_spu__sf_pack,
 * pk_spu__sf_key, pk_spu__sf_mag) under public names. The defaults above stay as they are, because the gates compare
 * against the reference runtime. Where they differ:
 *   - csflt and cuflt: the defaults round to nearest, these truncate to 24 significant bits. On random words at scale
 *     155 they differ on about half of all inputs. Below exponent 1 these give 0;
 *   - cflts and cfltu: the defaults scale a denormal input (2^-149 at i8 = 0 gives 2^24), these read it as 0. On
 *     normal inputs below exponent 255 they agree;
 *   - the compares: the defaults order a denormal as nonzero, these compare it as zero (so +0, -0 and every denormal
 *     are equal). Without denormals they agree.
 * Only the low 8 bits of i8 count. The ISA defines cflts and cfltu for i8 46..173 and csflt and cuflt for
 * i8 28..155; outside those ranges these functions extend the same formula. Compares return an all-ones or
 * all-zero mask. */
/* float -> s32 of a * 2^(173-i8), truncated toward zero, saturating */
static inline uint32_t pk_spu_cflts_exact(uint32_t a, int i8) { return pk_spu__cfl_lane(a, 173 - (i8 & 0xFF), 0); }
/* float -> u32 of a * 2^(173-i8), truncated, saturating; negative inputs give 0 */
static inline uint32_t pk_spu_cfltu_exact(uint32_t a, int i8) { return pk_spu__cfl_lane(a, 173 - (i8 & 0xFF), 1); }
/* u32 -> float of a * 2^(i8-155), truncated to 24 significant bits */
static inline uint32_t pk_spu_cuflt_exact(uint32_t a, int i8)
{
    return a ? pk_spu__sf_pack(0, a, (i8 & 0xFF) - 155) : 0;
}
/* s32 -> float of a * 2^(i8-155), truncated to 24 significant bits */
static inline uint32_t pk_spu_csflt_exact(uint32_t a, int i8)
{
    const int32_t s = (int32_t)a;
    return s ? pk_spu__sf_pack(s < 0 ? 0x80000000u : 0, s < 0 ? 0u - a : a, (i8 & 0xFF) - 155) : 0;
}
static inline uint32_t pk_spu_fceq_exact(uint32_t a, uint32_t b)
{
    return pk_spu__sf_key(a) == pk_spu__sf_key(b) ? 0xFFFFFFFFu : 0u;
}
static inline uint32_t pk_spu_fcgt_exact(uint32_t a, uint32_t b)
{
    return pk_spu__sf_key(a) > pk_spu__sf_key(b) ? 0xFFFFFFFFu : 0u;
}
/* magnitudes */
static inline uint32_t pk_spu_fcmeq_exact(uint32_t a, uint32_t b)
{
    return pk_spu__sf_mag(a) == pk_spu__sf_mag(b) ? 0xFFFFFFFFu : 0u;
}
static inline uint32_t pk_spu_fcmgt_exact(uint32_t a, uint32_t b)
{
    return pk_spu__sf_mag(a) > pk_spu__sf_mag(b) ? 0xFFFFFFFFu : 0u;
}

/* ---- reciprocal square root estimate (frsqest) and interpolate (fi) ----
 * SPU ISA v1.2 ("Floating Reciprocal Absolute Square Root Estimate", "Floating Interpolate"): frsqest returns a base
 * and a step in one word (sign, biased exponent, 13-bit base fraction, 10-bit step fraction), which fi turns into an
 * estimate: RT = (-1)^S * (1.BaseFraction - 0.000StepFraction * Y) * 2^(BiasedExponent-127), Y = 0.RA[13:31]
 * (IBM bit numbers; RA's low 19 bits here).
 *
 * The ISA calls frsqest a table lookup and doesn't give the table. These 64 base/step fractions are the values of
 * spu_frsqest_fraction_lut in RPCS3's rpcs3/Emu/Cell/SPUThread.cpp (GPL-2.0; see CREDITS.md), as ps3recomp carries
 * them, read here as a black box from the frozen KZ3 port's helpers (index i: the result's low 23 bits for input
 * 0x3F000000 | i << 18). No other part of RPCS3 was taken. The index is the input's lowest exponent bit and top five fraction bits (bits 18-23); the result's exponent
 * is (380 - e) >> 1 for input exponent e, or 255 when e is 0; the sign is always 0. Checked against the frozen helpers
 * on all 2^32 inputs by test/devjobs/estimates_oracle.sh. */
static const uint32_t pk_spu__frsqest_frac[64] = {
    0x350160u, 0x34E954u, 0x2F993Du, 0x2F993Du, 0x2AA523u, 0x2AA523u, 0x26190Du, 0x26190Du,
    0x21E4F9u, 0x21E4F9u, 0x1E00E9u, 0x1E00E9u, 0x1A5CD9u, 0x1A5CD9u, 0x16F8CBu, 0x16F8CBu,
    0x13CCC0u, 0x13CCC0u, 0x10CCB3u, 0x10CCB3u, 0x0E00AAu, 0x0E00AAu, 0x0B58A1u, 0x0B58A1u,
    0x08D498u, 0x08D498u, 0x067491u, 0x067491u, 0x043089u, 0x043089u, 0x020C83u, 0x020C83u,
    0x7FFDF4u, 0x7FD1DEu, 0x7859C8u, 0x783DBAu, 0x71559Cu, 0x71559Cu, 0x6AE57Cu, 0x6AE57Cu,
    0x64F561u, 0x64F561u, 0x5F7149u, 0x5F7149u, 0x5A4D33u, 0x5A4D33u, 0x55811Fu, 0x55811Fu,
    0x51050Fu, 0x51050Fu, 0x4CC8FEu, 0x4CC8FEu, 0x48D0F0u, 0x48D0F0u, 0x4510E4u, 0x4510E4u,
    0x4180D7u, 0x4180D7u, 0x3E24CCu, 0x3E24CCu, 0x3AF4C3u, 0x3AF4C3u, 0x37E8BAu, 0x37E8BAu
};
/* frsqest with a given fraction table (the tests pass perturbed tables to prove they catch a wrong entry) */
static inline uint32_t pk_spu__frsqest_t(uint32_t x, const uint32_t* frac)
{
    const uint32_t e = (x >> 23) & 0xFFu;
    return ((e ? (380u - e) >> 1 : 255u) << 23) | frac[(x >> 18) & 63u];
}
static inline uint32_t pk_spu_frsqest(uint32_t x) { return pk_spu__frsqest_t(x, pk_spu__frsqest_frac); }

/* ---- reciprocal estimate (frest) ----
 * SPU ISA v1.2 ("Floating Reciprocal Estimate"): the same result format as frsqest (sign, biased exponent, 13-bit base
 * fraction, 10-bit step fraction), which fi turns into an estimate of 1/x. The ISA doesn't give this table either.
 * These 32 base/step fractions are the values of spu_frest_fraction_lut in RPCS3's rpcs3/Emu/Cell/SPUThread.cpp
 * (GPL-2.0; see CREDITS.md), as ps3recomp carries them, read here as a black box from another port's runtime that
 * carries them (index i: the result's low 23 bits for input 0x3F800000 | i << 18). No other part of RPCS3 was taken. The index is the input's top five fraction bits
 * (bits 18-22); the result's exponent is 253 - e for input exponent e, clamped at 0 (e >= 253 gives exponent 0 with
 * the fraction kept), and the sign is the input's; when e is 0 (zero or denormal) the result is the sign | 0x7FFFFFFF.
 * Checked against that runtime on all 2^32 inputs by test/devjobs/estimates_oracle.sh. */
static const uint32_t pk_spu__frest_frac[32] = {
    0x7FFBE0u, 0x7F87A6u, 0x70EF72u, 0x708B40u, 0x638B12u, 0x633AEAu, 0x5792C4u, 0x574AA0u,
    0x4CCA7Eu, 0x4C9262u, 0x430A44u, 0x42D62Au, 0x3A2E12u, 0x39FDFAu, 0x3215E4u, 0x31F1D2u,
    0x2AA9BEu, 0x2A85ACu, 0x23D59Au, 0x23BD8Eu, 0x1D8576u, 0x1D8576u, 0x17AD5Au, 0x17AD5Au,
    0x124543u, 0x124543u, 0x0D392Du, 0x0D392Du, 0x08851Au, 0x08851Au, 0x041D07u, 0x041D07u
};
/* frest with a given fraction table (the tests pass perturbed tables to prove they catch a wrong entry) */
static inline uint32_t pk_spu__frest_t(uint32_t x, const uint32_t* frac)
{
    const uint32_t sign = x & 0x80000000u, e = (x >> 23) & 0xFFu;
    if (e == 0) return sign | 0x7FFFFFFFu;
    return sign | (e < 253u ? 253u - e : 0u) << 23 | frac[(x >> 18) & 31u];
}
static inline uint32_t pk_spu_frest(uint32_t x) { return pk_spu__frest_t(x, pk_spu__frest_frac); }

/* fi exactly as the ISA's equation reads: computed exactly and truncated to 24 bits, in the SPU's extended range
 * (exponent 255 is an ordinary binade, with no Inf or NaN; a result below exponent 1 is 0). The reference runtime uses
 * this on exponent-255 lanes only. Below exponent 255 it has no hardware oracle here. */
static inline uint32_t pk_spu_fi_exact(uint32_t a, uint32_t b)
{
    const uint64_t base = (uint64_t)(0x2000u | ((b >> 10) & 0x1FFFu)) << 19; /* 1.Base, in units of 2^-32 */
    const uint64_t mag = base - (uint64_t)(b & 0x3FFu) * (a & 0x7FFFFu);   /* 0.000Step * Y, same units */
    return pk_spu__sf_pack(b & 0x80000000u, mag, (int)((b >> 23) & 0xFFu) - 127 - 32);
}
/* 2^k as a float, for -149 <= k <= 127 */
static inline float pk_spu__pow2f(int k)
{
    return pk_spu_f(k >= -126 ? (uint32_t)(k + 127) << 23 : 1u << (k + 149));
}
/* fi as the reference runtime computes it (what the gates compare against): below exponent 255, the base (rb with the
 * step bits cleared, read as a float) minus step * Y in single precision, the product and the difference each rounded
 * to nearest; the step takes the base's sign only when the base compares below zero, so a -0 base keeps a positive
 * step. Exponent-255 lanes use the exact form. Found black-box against the frozen port: see estimates_oracle.sh. */
static inline uint32_t pk_spu_fi(uint32_t a, uint32_t b)
{
    const int e = (int)((b >> 23) & 0xFFu);
    if (e == 255) return pk_spu_fi_exact(a, b);
    const float base = pk_spu_f(b & 0xFFFFFC00u);
    float step = (float)(b & 0x3FFu) * pk_spu__pow2f(e - 140);
    if (base < 0.0f) step = -step;
    const float y = (float)(a & 0x7FFFFu) * 0x1p-19f;
    const float p = step * y;
    return pk_spu_b(base - p);
}

/* ---- four lanes (a quad), lane i = the SPU's word i ---- */
typedef struct pk_q {
    uint32_t w[4];
} pk_q;
static inline pk_q pk_q_splat(uint32_t v)
{
    pk_q r = {{v, v, v, v}};
    return r;
}
#define PK_Q_OP2(name)                                                                                               \
    static inline pk_q pk_q_##name(pk_q a, pk_q b)                                                                   \
    {                                                                                                                \
        pk_q r;                                                                                                      \
        for (int i = 0; i < 4; i++) r.w[i] = pk_spu_##name(a.w[i], b.w[i]);                                       \
        return r;                                                                                                    \
    }
#define PK_Q_OP3(name)                                                                                               \
    static inline pk_q pk_q_##name(pk_q a, pk_q b, pk_q c)                                                           \
    {                                                                                                                \
        pk_q r;                                                                                                      \
        for (int i = 0; i < 4; i++) r.w[i] = pk_spu_##name(a.w[i], b.w[i], c.w[i]);                                \
        return r;                                                                                                    \
    }
#define PK_Q_CVT(name)                                                                                               \
    static inline pk_q pk_q_##name(pk_q a, int i8)                                                                   \
    {                                                                                                                \
        pk_q r;                                                                                                      \
        for (int i = 0; i < 4; i++) r.w[i] = pk_spu_##name(a.w[i], i8);                                            \
        return r;                                                                                                    \
    }
PK_Q_OP2(fa)
PK_Q_OP2(fs)
PK_Q_OP2(fm)
PK_Q_OP3(fma)
PK_Q_OP3(fms)
PK_Q_OP3(fnms)
PK_Q_OP2(fceq)
PK_Q_OP2(fcgt)
PK_Q_OP2(fcmeq)
PK_Q_OP2(fcmgt)
PK_Q_CVT(cfltu)
PK_Q_CVT(cflts)
PK_Q_CVT(cuflt)
PK_Q_CVT(csflt)
PK_Q_OP2(fi)
PK_Q_OP2(fi_exact)
PK_Q_OP2(fa_exact)
PK_Q_OP2(fm_exact)
PK_Q_OP2(fceq_exact)
PK_Q_OP2(fcgt_exact)
PK_Q_OP2(fcmeq_exact)
PK_Q_OP2(fcmgt_exact)
PK_Q_CVT(cfltu_exact)
PK_Q_CVT(cflts_exact)
PK_Q_CVT(cuflt_exact)
PK_Q_CVT(csflt_exact)
#undef PK_Q_OP2
#undef PK_Q_OP3
#undef PK_Q_CVT
static inline pk_q pk_q_frsqest(pk_q a)
{
    pk_q r;
    for (int i = 0; i < 4; i++) r.w[i] = pk_spu_frsqest(a.w[i]);
    return r;
}
/* x*y + z per lane, the product's sign flipped by negp and z's by negc (0 or 0x80000000), as pk_spu_fma_exact */
static inline pk_q pk_q_fma_exact(pk_q a, pk_q b, pk_q c, uint32_t negp, uint32_t negc)
{
    pk_q r;
    for (int i = 0; i < 4; i++) r.w[i] = pk_spu_fma_exact(a.w[i], b.w[i], c.w[i], negp, negc);
    return r;
}
static inline pk_q pk_q_frest(pk_q a)
{
    pk_q r;
    for (int i = 0; i < 4; i++) r.w[i] = pk_spu_frest(a.w[i]);
    return r;
}

/* 1 when this thread's float environment is the one the semantics above assume: round to nearest, no FTZ, no DAZ.
 * The native job manager checks it at worker start (a Godot or driver thread could change MXCSR). */
static inline int pk_spu_fpenv_ok(void)
{
#if defined(PK_SPU_X86)
    const unsigned m = _mm_getcsr();
    return (m & 0x6000u) == 0 && (m & 0x8000u) == 0 && (m & 0x0040u) == 0;
#else
    return 1;
#endif
}

#endif
