/*
 * ps3recomp - SPU instruction semantics helpers
 *
 * Pure-C, header-only implementation of the per-instruction semantics used
 * by lifter-generated code. Extracted from spu_lifter.py so the helpers
 * have one source of truth and can be unit-tested directly (see
 * runtime/spu/tests/test_spu_helpers.c).
 *
 * Each helper is `static inline u128 spu_<mnemonic>(...)`. Naming, lane
 * widths and big-endian conventions match runtime/spu/spu_context.h.
 */

#ifndef SPU_HELPERS_H
#define SPU_HELPERS_H

#include "spu_context.h"
#include <string.h>
#include <math.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifdef _MSC_VER
#include <intrin.h>
static inline int spu_clz32(uint32_t x) {
    unsigned long idx;
    if (!x) return 32;
    _BitScanReverse(&idx, x);
    return 31 - (int)idx;
}
#else
static inline int spu_clz32(uint32_t x) { return x ? __builtin_clz(x) : 32; }
#endif
#if defined(__SSE4_1__)
/* KZ3 patch 1132 (spu round 111): u128 <-> __m128i for the vector forms below (16-byte moves, no lane stores). */
#include <smmintrin.h>
static inline __m128i spu__vi(u128 a) { __m128i v; memcpy(&v, &a, 16); return v; }
static inline u128 spu__iv(__m128i v) { u128 r; memcpy(&r, &v, 16); return r; }
#endif

/* Architectural SPU barrier -- the lifted `sync`/`dsync`/`syncc` emission.
 * SPU ISA v1.2 §13 (+ the per-instruction pages): order all earlier LS and
 * channel accesses before later ones; LS must be consistent "if it were\n * observed by another entity" (Table 13-6 is exactly this runtime's
 * host-thread producer -> SPU consumer handoff). A no-op is neither a
 * compiler nor a CPU barrier -- MSVC at /O2 may reorder plain LS accesses
 * across an empty statement (the PPU twin of this bug is LESSONS #11d). A
 * full fence: the locked exchange forces total order and is opaque to the
 * optimizer. */
#ifdef _MSC_VER
static inline void spu_arch_fence(void) { long spu_fence_tmp = 0; _InterlockedExchange(&spu_fence_tmp, 1); }
#else
static inline void spu_arch_fence(void) { __atomic_thread_fence(__ATOMIC_SEQ_CST); }
#endif

/* SPU byte position -> our _u8 index.
 * Our u128 is HOST-NATIVE little-endian (_u32[i]=SPU word i as a value via
 * spu_ls_read128's big-endian load), so within each 4-byte word the _u8[]
 * bytes are reversed vs SPU big-endian byte order. Any op defined in terms of
 * SPU *byte positions* (quadword byte rotates/shifts, gen-controls, shuffle
 * insertion) must map SPU byte P to our index W(P). Word-aligned operations
 * are unaffected (W is identity modulo the within-word reversal). */
#define SPU_W(P) (((P) & ~3) | (3 - ((P) & 3)))

/* ---- constructors ---- */
static inline u128 spu_splat_u32(uint32_t v) {
    u128 r; r._u32[0]=v; r._u32[1]=v; r._u32[2]=v; r._u32[3]=v; return r;
}
/* Link register value for brsl/bisl/bisled: the SPU writes the return address
 * into the PREFERRED word (word 0) and ZEROS the other three slots (matches
 * RPCS3 v128::from32r, SPUInterpreter.cpp BRSL). Splatting it (the old bug)
 * corrupts any code that saves/reloads/operates on the full 128-bit link. */
/* An SPU instruction the lifter could not translate. It emits a bare comment,
 * so an unsupported opcode on a live path silently does NOTHING and the guest
 * computes garbage from there on -- which surfaces much later as a wild DMA or
 * atomic address with no hint of where it came from. Most of these are data
 * embedded in .text that never executes; this fires only if one actually runs.
 * One line per site. */
static inline void spu_unsupported(uint32_t pc, const char* mnemonic)
{
    static int warned;
    if (warned < 64) {
        warned++;
        fprintf(stderr, "[spu] UNSUPPORTED %s at LS 0x%05X -- executed, "
                        "result is wrong from here\n", mnemonic, pc);
        fflush(stderr);
    }
}

static inline u128 spu_link(uint32_t addr) {
    u128 r; r._u32[0]=addr; r._u32[1]=0; r._u32[2]=0; r._u32[3]=0; return r;
}
/* Preferred-slot scalar: value in word 0, remaining slots ZERO. CBEA's scalar
 * channel convention -- rchcnt returns the count this way (RPCS3 measured
 * {1,0,0,0} where the old splat gave {1,1,1,1}). Same bug class as spu_link. */
static inline u128 spu_pref_u32(uint32_t v) {
    u128 r; r._u32[0]=v; r._u32[1]=0; r._u32[2]=0; r._u32[3]=0; return r;
}
static inline u128 spu_splat_u16(uint16_t v) {
    u128 r; for (int i=0;i<8;i++) r._u16[i]=v; return r;
}
static inline u128 spu_splat_u8(uint8_t v) {
    u128 r; for (int i=0;i<16;i++) r._u8[i]=v; return r;
}
static inline u128 spu_zero(void) { u128 r; memset(&r,0,sizeof r); return r; }

/* ---- integer arithmetic (SIMD) ---- */
static inline u128 spu_a(u128 a, u128 b)  { u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]+b._u32[i]; return r; }
static inline u128 spu_sf(u128 a, u128 b) { u128 r; for(int i=0;i<4;i++) r._u32[i]=b._u32[i]-a._u32[i]; return r; }
static inline u128 spu_ah(u128 a, u128 b) { u128 r; for(int i=0;i<8;i++) r._u16[i]=a._u16[i]+b._u16[i]; return r; }
static inline u128 spu_sfh(u128 a, u128 b){ u128 r; for(int i=0;i<8;i++) r._u16[i]=b._u16[i]-a._u16[i]; return r; }
static inline u128 spu_ai(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]+(uint32_t)imm; return r; }
static inline u128 spu_ahi(u128 a, int32_t imm){ u128 r; for(int i=0;i<8;i++) r._u16[i]=a._u16[i]+(uint16_t)imm; return r; }
static inline u128 spu_sfi(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)imm-a._u32[i]; return r; }
static inline u128 spu_sfhi(u128 a, int32_t imm){ u128 r; for(int i=0;i<8;i++) r._u16[i]=(uint16_t)imm-a._u16[i]; return r; }

/* ---- multiply (low halfword of each word × ... -> 32-bit, per SPU mpy) ----
 * Sub-lane indexing assumes a little-endian host (matches the recompiler's
 * target). The "low halfword of word i" in SPU BE semantics is _s16[2i] on
 * an LE host (NOT _s16[2i+1], which would be correct on a BE host). */
#if defined(__SSE4_1__)
/* KZ3 patch 1132 (spu round 111): the 16x16 multiplies as pmaddwd / pmulld. GCC vectorized the loops through a
 * gather of the even halfwords (pshufb), two sign extensions and two pmulld on half vectors; spu_mpya alone was 4.6 %
 * of the K4 SPU samples. pmaddwd(x, y) = x.lo*y.lo + x.hi*y.hi per word (signed 16 x 16, exact in 32 bits): with one
 * operand's other halfword zeroed it is the single product. Unsigned products use pmulld on zero-extended halves
 * (< 2^32, exact). Same bits as the loops (tools/spu/test_r111_vec.sh, all 2^32 halfword pairs). */
static inline u128 spu_mpy(u128 a, u128 b)  { return spu__iv(_mm_madd_epi16(_mm_and_si128(spu__vi(a), _mm_set1_epi32(0xFFFF)), spu__vi(b))); }
#else
static inline u128 spu_mpy(u128 a, u128 b)  { u128 r; for(int i=0;i<4;i++) r._s32[i]=(int32_t)a._s16[i*2]*(int32_t)b._s16[i*2]; return r; }
#endif
/* mpya: 16x16 signed multiply of low halves + add rc (per word, RRR form). */
#if defined(__SSE4_1__)
static inline u128 spu_mpya(u128 a, u128 b, u128 c) { return spu__iv(_mm_add_epi32(_mm_madd_epi16(_mm_and_si128(spu__vi(a), _mm_set1_epi32(0xFFFF)), spu__vi(b)), spu__vi(c))); }
#else
static inline u128 spu_mpya(u128 a, u128 b, u128 c) { u128 r; for(int i=0;i<4;i++) r._s32[i]=(int32_t)a._s16[i*2]*(int32_t)b._s16[i*2]+c._s32[i]; return r; }
#endif
/* sfx: extended subtract rb-ra-1+carry; carry-in = low bit of old rt (RT is 3rd src). */
static inline u128 spu_sfx(u128 a, u128 b, u128 t) { u128 r; for(int i=0;i<4;i++) r._u32[i]=b._u32[i]+~a._u32[i]+(t._u32[i]&1u); return r; }
/* ---- KZ3 patch 1071 (spu round 56): SPU extended-range singles on the lanes the host gets wrong ----
 * The SPU single-precision unit is not IEEE (SPU ISA v1.2 section 9.1): biased exponent 255 is an ordinary binade
 * (no Inf/NaN, Smax = 0x7FFFFFFF), exponent 0 is zero, results truncate and saturate at +-Smax. The host ops below
 * read an exponent-255 word as Inf/NaN, so e.g. the normalise idiom x * fi(x, frsqest(x)) with x = 0 gives NaN here
 * (frsqest(0) = exponent 255, fi keeps it, 0 * that = NaN) where the SPU gives 0. KZ3 met it twice: the TextureStreaming
 * job's NaN scores (round 55) and the animation job job_011c8080's bone matrices 0x7FF50000/0xFFF50000 (round 56, the
 * K2 Hammer camera). This patch keeps every existing fast path and its rounding, and only recomputes a lane exactly
 * when an operand or the host result has exponent 255; the exact lane code is NoahBPeterson's from
 * sp00nznet/ps3recomp PR #287 ("spu: hardware-exact float semantics", spu__sf_pack/split/sum, fa/fm/fma lanes, the key
 * compares, cflts lanes and the integer fi), used here only on those lanes. g_kz3_spu_xr = 0 (KZ3_SPU_XR=0) keeps the
 * host results (A/B); it is read only when such a lane occurs. */
extern int g_kz3_spu_xr;
#if defined(__SSE2__)
#include <emmintrin.h>
#endif
static inline uint32_t spu__sf_pack(uint32_t sign, unsigned __int128 sig, int e2) {
    const uint64_t hi = (uint64_t)(sig >> 64), lo = (uint64_t)sig;
    const int top = hi ? 127 - __builtin_clzll(hi) : 63 - __builtin_clzll(lo);
    const int biased = top + e2 + 127;
    if (biased > 255) return sign | 0x7FFFFFFFu;
    if (biased < 1)   return 0;
    const uint32_t m24 = top >= 23 ? (uint32_t)(sig >> (top - 23)) : (uint32_t)(sig << (23 - top));
    return sign | ((uint32_t)biased << 23) | (m24 & 0x7FFFFFu);
}
static inline int spu__sf_split(uint32_t x, uint32_t* sig, int* e2) {
    const uint32_t be = (x >> 23) & 0xFFu;
    if (!be) return 0;
    *sig = (x & 0x7FFFFFu) | 0x800000u;
    *e2 = (int)be - 150;
    return 1;
}
static inline uint32_t spu__sf_sum(uint32_t s1, uint64_t m1, int e1, uint32_t s2, uint64_t m2, int e2) {
    if (e1 < e2) { uint32_t ts = s1; s1 = s2; s2 = ts; uint64_t tm = m1; m1 = m2; m2 = tm; int te = e1; e1 = e2; e2 = te; }
    const int d = e1 - e2;
    if (d > 79) {
        if (s1 == s2) return spu__sf_pack(s1, m1, e1);
        return spu__sf_pack(s1, ((unsigned __int128)m1 << 1) - 1, e1 - 1);
    }
    const unsigned __int128 a = (unsigned __int128)m1 << d, b = m2;
    if (s1 == s2) return spu__sf_pack(s1, a + b, e2);
    if (a == b) return 0;
    return a > b ? spu__sf_pack(s1, a - b, e2) : spu__sf_pack(s2, b - a, e2);
}
static inline uint32_t spu__fa_lane(uint32_t x, uint32_t y) {
    uint32_t mx, my; int ex, ey;
    const int nx = spu__sf_split(x, &mx, &ex), ny = spu__sf_split(y, &my, &ey);
    if (!nx) return ny ? y : 0;
    if (!ny) return x;
    return spu__sf_sum(x & 0x80000000u, mx, ex, y & 0x80000000u, my, ey);
}
static inline uint32_t spu__fm_lane(uint32_t x, uint32_t y) {
    uint32_t mx, my; int ex, ey;
    if (!spu__sf_split(x, &mx, &ex) || !spu__sf_split(y, &my, &ey)) return 0;
    return spu__sf_pack((x ^ y) & 0x80000000u, (uint64_t)mx * my, ex + ey);
}
static inline uint32_t spu__fma_lane(uint32_t x, uint32_t y, uint32_t z, uint32_t negp, uint32_t negc) {
    uint32_t mx, my, mz; int ex, ey, ez;
    const int np = spu__sf_split(x, &mx, &ex) & spu__sf_split(y, &my, &ey);
    const int nz = spu__sf_split(z, &mz, &ez);
    const uint32_t sp = ((x ^ y) & 0x80000000u) ^ negp, sz = (z & 0x80000000u) ^ negc;
    if (!np) return nz ? (sz | (z & 0x7FFFFFFFu)) : 0;
    const uint64_t p = (uint64_t)mx * my;
    if (!nz) return spu__sf_pack(sp, p, ex + ey);
    return spu__sf_sum(sp, p, ex + ey, sz, mz, ez);
}
static inline int64_t spu__sf_key(uint32_t x) {
    if (!(x & 0x7F800000u)) return 0;
    const int64_t m = x & 0x7FFFFFFFu;
    return (x & 0x80000000u) ? -m : m;
}
static inline int64_t spu__sf_mag(uint32_t x) { return (x & 0x7F800000u) ? (int64_t)(x & 0x7FFFFFFFu) : 0; }
static inline uint32_t spu__cfl_lane(uint32_t x, int scale, int is_unsigned) {
    uint32_t m; int e;
    if (!spu__sf_split(x, &m, &e)) return 0;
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
/* PR #287's integer fi (ISA p. 219), used for an exponent-255 estimate. */
static inline uint32_t spu__fi_lane(uint32_t ra, uint32_t est) {
    const uint32_t sign = est & 0x80000000u;
    int exp = (int)((est >> 23) & 0xFFu);
    const uint64_t base = (est >> 10) & 0x1FFFu, step = est & 0x3FFu, y = ra & 0x7FFFFu;
    if (exp == 0) return 0;
    uint64_t m = ((((uint64_t)1 << 13) | base) << 19) - step * y;
    if (m < ((uint64_t)1 << 32)) { m <<= 1; if (--exp == 0) return 0; }
    return sign | ((uint32_t)exp << 23) | (uint32_t)((m >> 9) & 0x7FFFFFu);
}
/* Bit i set when word i has biased exponent 255. */
static inline unsigned spu__xr_mask(u128 v) {
#if defined(__SSE2__)
    __m128i V; memcpy(&V, &v, 16);
    const __m128i e = _mm_set1_epi32(0x7F800000);
    return (unsigned)_mm_movemask_ps(_mm_castsi128_ps(_mm_cmpeq_epi32(_mm_and_si128(V, e), e)));
#else
    unsigned m = 0; for (int i = 0; i < 4; i++) m |= ((v._u32[i] & 0x7F800000u) == 0x7F800000u) << i; return m;
#endif
}
#define SPU_XR_FIXM(mask, r, a, b, expr) do { const unsigned _m = (mask); \
    if (__builtin_expect(_m != 0, 0) && g_kz3_spu_xr) for (int _i = 0; _i < 4; _i++) if (_m >> _i & 1) { \
        const uint32_t x = (a)._u32[_i], y = (b)._u32[_i]; (void)x; (void)y; (r)._u32[_i] = (expr); } } while (0)
/* float result: an exponent-255 operand or result lane is recomputed */
#define SPU_XR_FIX2(r, a, b, expr) SPU_XR_FIXM(spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(r), r, a, b, expr)

/* ---- KZ3 patch 1079 (spu round 62): the float ops inline, the 1071 recompute out of line ----
 * Round 61's level profile had spu_fm (3.2 %) and spu_fa (1.7 % of the SPU samples) as out-of-line calls: with the
 * 1071 lane loop in their bodies the compiler stopped inlining them into the large lifted functions. Each op below is
 * now a forced-inline body (SSE where the host op is one instruction) plus one exponent-255 test over its operands
 * and result (and, cmpeq, or, one movemask). A vector with such a lane goes to spu__xr_fix (cold, not inlined),
 * which runs the same lane code as the 1071 macro on the same lanes, still gated by g_kz3_spu_xr; so every result is
 * bit-identical to the 1071 path (tools/spu/test_spu_xr.c compares both on random and edge words). The SSE forms
 * are the same IEEE single operations as the scalar loops (addps/subps/mulps, cmpeqps/cmpltps: false on NaN, as the
 * C compares), under the same MXCSR. */
#if defined(_MSC_VER) && !defined(__clang__)
#  define SPU_XR_COLD static __declspec(noinline)
#else
#  define SPU_XR_COLD static __attribute__((noinline, cold))
#endif
enum { SPU_XR_FA, SPU_XR_FS, SPU_XR_FM, SPU_XR_FCEQ, SPU_XR_FCGT, SPU_XR_FCMEQ, SPU_XR_FCMGT,
       SPU_XR_CFLTS, SPU_XR_CFLTU, SPU_XR_CSFLT, SPU_XR_CUFLT, SPU_XR_FMA };
/* KZ3 patch 1088 (spu round 67, diagnostic, opt-in): KZ3_SPU_XRSTATS=1 counts the exponent-255 recompute lanes by op
 * and operand class, call site and word (kz3_spu_xr_note in spu_drain.c; one summary every 2^20 lanes). Off: one
 * well-predicted load on the cold path only. */
extern int g_kz3_xr_stats;
void kz3_spu_xr_note(int op, unsigned m, const uint32_t* a, const uint32_t* b, const uint32_t* c, const uint32_t* r,
                     const void* ra);
/* Bit i set when word i of a, b or c has biased exponent 255 (spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(c)). */
static inline unsigned spu__xr_mask3(u128 a, u128 b, u128 c) {
#if defined(__SSE2__)
    __m128i A, B, C; memcpy(&A, &a, 16); memcpy(&B, &b, 16); memcpy(&C, &c, 16);
    const __m128i e = _mm_set1_epi32(0x7F800000);
    const __m128i m = _mm_or_si128(_mm_or_si128(_mm_cmpeq_epi32(_mm_and_si128(A, e), e), _mm_cmpeq_epi32(_mm_and_si128(B, e), e)),
                                   _mm_cmpeq_epi32(_mm_and_si128(C, e), e));
    return (unsigned)_mm_movemask_ps(_mm_castsi128_ps(m));
#else
    return spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(c);
#endif
}
/* The lanes of r selected by m, recomputed exactly (the expressions of the 1071 macros, x = a lane, y = b lane). */
static inline u128 spu__xr_fix_ra(u128 r, u128 a, u128 b, unsigned m, int op, int imm, const void* ra) {
    if (!g_kz3_spu_xr) return r;
    if (__builtin_expect(g_kz3_xr_stats, 0)) kz3_spu_xr_note(op, m, a._u32, b._u32, 0, r._u32, ra);   /* patch 1088 */
    for (int i = 0; i < 4; i++) {
        if (!(m >> i & 1)) continue;
        const uint32_t x = a._u32[i], y = b._u32[i];
        uint32_t v;
        switch (op) {
        case SPU_XR_FA:    v = spu__fa_lane(x, y); break;
        case SPU_XR_FS:    v = spu__fa_lane(x, y ^ 0x80000000u); break;
        case SPU_XR_FM:    v = spu__fm_lane(x, y); break;
        case SPU_XR_FCEQ:  v = spu__sf_key(x) == spu__sf_key(y) ? 0xFFFFFFFFu : 0u; break;
        case SPU_XR_FCGT:  v = spu__sf_key(x) > spu__sf_key(y) ? 0xFFFFFFFFu : 0u; break;
        case SPU_XR_FCMEQ: v = spu__sf_mag(x) == spu__sf_mag(y) ? 0xFFFFFFFFu : 0u; break;
        case SPU_XR_FCMGT: v = spu__sf_mag(x) > spu__sf_mag(y) ? 0xFFFFFFFFu : 0u; break;
        case SPU_XR_CFLTS: v = spu__cfl_lane(x, 173 - (imm & 0xFF), 0); break;
        case SPU_XR_CFLTU: v = spu__cfl_lane(x, 173 - (imm & 0xFF), 1); break;
        case SPU_XR_CSFLT:
            v = (int32_t)x ? spu__sf_pack((int32_t)x < 0 ? 0x80000000u : 0, (int32_t)x < 0 ? 0u - x : x, -(155 - (imm & 0xFF))) : 0;
            break;
        default:           v = x ? spu__sf_pack(0, x, -(155 - (imm & 0xFF))) : 0; break;   /* SPU_XR_CUFLT */
        }
        r._u32[i] = v;
    }
    return r;
}
SPU_XR_COLD u128 spu__xr_fix(u128 r, u128 a, u128 b, unsigned m, int op, int imm) {
    return spu__xr_fix_ra(r, a, b, m, op, imm, __builtin_return_address(0));
}
/* KZ3 patch 1082 (spu round 65): the recompute is called with vector arguments. A u128 argument (a union of integer and
 * float arrays) is passed in two general registers on SysV x86-64 and by a stack copy on Windows x64; the compiler
 * built that argument on the inlined op's main path (result stored to the stack and reloaded into rdi/rsi before the
 * branch: 4 instructions and a store-forward per float op, re-notes-spu Round 64 s.4). __m128 arguments are already
 * in xmm registers, so the main path keeps the result in a register; the conversion to u128 happens inside the cold
 * function. Same lanes, same expressions (spu__xr_fix): bit-identical. */
#if defined(__SSE2__)
SPU_XR_COLD __m128 spu__xr_fixv(__m128 r, __m128 a, __m128 b, unsigned m, int op, int imm) {
    u128 R, A, B; memcpy(&R, &r, 16); memcpy(&A, &a, 16); memcpy(&B, &b, 16);
    R = spu__xr_fix_ra(R, A, B, m, op, imm, __builtin_return_address(0));
    memcpy(&r, &R, 16); return r;
}
#  define SPU_XR_RET(m, r, a, b, op, imm) do { const unsigned _xm = (m); \
    if (__builtin_expect(_xm != 0, 0)) { __m128 _xr, _xa, _xb; memcpy(&_xr, &(r), 16); memcpy(&_xa, &(a), 16); \
        memcpy(&_xb, &(b), 16); _xr = spu__xr_fixv(_xr, _xa, _xb, _xm, op, imm); memcpy(&(r), &_xr, 16); } \
    return r; } while (0)
#else
#  define SPU_XR_RET(m, r, a, b, op, imm) do { const unsigned _xm = (m); \
    if (__builtin_expect(_xm != 0, 0)) return spu__xr_fix(r, a, b, _xm, op, imm); return r; } while (0)
#endif
/* KZ3 patch 1089 (spu round 67): the common exponent-255 lanes of fa/fs/fm without the call. The K4 probe (patch 1088,
 * ~5 M vectors per second) found them nearly all of three kinds: a zero operand (0 * frest(0) = 0 * 0x7FFFFC00, and
 * 0 - 0xFFFFFFFF), Smax (0x7FFFFFFF) plus a normal value, and Smax * Smax. Inside the unlikely branch (the hot path is
 * unchanged), the lanes of m that are one of these get their exact value from a few integer SSE operations, and only
 * the lanes left go to spu__xr_fixv:
 * - fm: an exponent-0 operand -> +0; biased exponents summing to >= 383 (product >= 2^129) -> sign | Smax;
 * - fa/fs (fs: b with its sign flipped, as spu__fa_lane): an exponent-0 operand -> the other word (+0 if both);
 *   exponents more than 28 apart -> the larger word, minus one unit in its last place when the signs differ (the sum
 *   truncated towards zero: the smaller operand is under 1/32 unit), +0 if that leaves exponent 0.
 * Same values as spu__fa_lane / spu__fm_lane (tools/spu/test_spu_xr.c check_1089 compares both on 112 M lanes);
 * KZ3_SPU_XRQ=0 sends every lane to spu__xr_fixv as before. */
#if defined(__SSE4_1__)
#include <smmintrin.h>
extern int g_kz3_spu_xrq;
static inline __attribute__((always_inline)) __m128 spu__xrq(__m128 r, __m128 a, __m128 b, unsigned* m, int op) {
    const __m128i E = _mm_set1_epi32(0x7F800000), Z = _mm_setzero_si128(), S = _mm_set1_epi32((int)0x80000000u);
    const __m128i x = _mm_castps_si128(a);
    __m128i y = _mm_castps_si128(b), v, done;
    if (op == SPU_XR_FS) y = _mm_xor_si128(y, S);
    const __m128i ex = _mm_and_si128(x, E), ey = _mm_and_si128(y, E);
    const __m128i zx = _mm_cmpeq_epi32(ex, Z), zy = _mm_cmpeq_epi32(ey, Z);
    if (op == SPU_XR_FM) {
        const __m128i z = _mm_or_si128(zx, zy);
        const __m128i sat = _mm_cmpgt_epi32(_mm_add_epi32(_mm_srli_epi32(ex, 23), _mm_srli_epi32(ey, 23)), _mm_set1_epi32(382));
        v = _mm_andnot_si128(z, _mm_or_si128(_mm_and_si128(_mm_xor_si128(x, y), S), _mm_set1_epi32(0x7FFFFFFF)));
        done = _mm_or_si128(z, sat);
    } else {
        const __m128i M = _mm_set1_epi32(0x7FFFFFFF);
        const __m128i d = _mm_abs_epi32(_mm_sub_epi32(_mm_srli_epi32(ex, 23), _mm_srli_epi32(ey, 23)));
        __m128i fr = _mm_add_epi32(_mm_blendv_epi8(y, x, _mm_cmpgt_epi32(_mm_and_si128(x, M), _mm_and_si128(y, M))),
                                    _mm_srai_epi32(_mm_xor_si128(x, y), 31));
        fr = _mm_andnot_si128(_mm_cmpeq_epi32(_mm_and_si128(fr, E), Z), fr);
        v = _mm_blendv_epi8(fr, _mm_andnot_si128(zy, y), zx);
        v = _mm_blendv_epi8(v, x, _mm_andnot_si128(zx, zy));
        done = _mm_or_si128(_mm_or_si128(zx, zy), _mm_cmpgt_epi32(d, _mm_set1_epi32(28)));
    }
    const __m128i bit = _mm_setr_epi32(1, 2, 4, 8);
    done = _mm_and_si128(done, _mm_cmpeq_epi32(_mm_and_si128(_mm_set1_epi32((int)*m), bit), bit));
    *m &= ~(unsigned)_mm_movemask_ps(_mm_castsi128_ps(done));
    return _mm_castsi128_ps(_mm_blendv_epi8(_mm_castps_si128(r), v, done));
}
#  define SPU_XR_RET_Q(m, r, a, b, op) do { unsigned _xm = (m); \
    if (__builtin_expect(_xm != 0, 0)) { __m128 _xr, _xa, _xb; memcpy(&_xr, &(r), 16); memcpy(&_xa, &(a), 16); \
        memcpy(&_xb, &(b), 16); if (g_kz3_spu_xrq && g_kz3_spu_xr) _xr = spu__xrq(_xr, _xa, _xb, &_xm, op); \
        if (_xm) _xr = spu__xr_fixv(_xr, _xa, _xb, _xm, op, 0); memcpy(&(r), &_xr, 16); } \
    return r; } while (0)
#else
#  define SPU_XR_RET_Q(m, r, a, b, op) SPU_XR_RET(m, r, a, b, op, 0)
#endif

/* FI decodes the base and step fields produced by the hardware estimate
 * instructions; its second operand is not an ordinary reciprocal float. */
#if defined(__SSE4_1__)
SPU_XR_COLD __attribute__((unused)) u128 spu__fi_ref(u128 a, u128 b) {   /* KZ3 patch 1131: the loop below; 1134: tests only */
#else
SPU_HOT u128 spu_fi(u128 a, u128 b) {
#endif
    u128 r;
    for (int i = 0; i < 4; i++) {
        uint32_t rb = b._u32[i];
        uint32_t ra = a._u32[i];
        uint32_t exp = (rb >> 23) & 0xFFu;
        if (__builtin_expect(exp == 255u, 0) && g_kz3_spu_xr) { r._u32[i] = spu__fi_lane(ra, rb); continue; }   /* patch 1071 */
        uint32_t base_bits = rb & 0xFFFFFC00u;
        float base; memcpy(&base, &base_bits, sizeof base);
        uint32_t step_frac = rb & 0x3FFu;
        /* KZ3 patch 1035: was ldexpf((float)step_frac, exp - 140) and ldexpf(ra & 0x7FFFF, -19), two
         * libm calls per lane. step_frac (10 bits) times 2^(exp-140) is exact in double (exponent built
         * from bits, exp 0..255 stays normal), so the one rounding to float is ldexpf's; the y scale is
         * exact in float (19-bit integer times 2^-19). */
        uint64_t sc_bits = (uint64_t)(1023 + (int)exp - 140) << 52;
        double sc; memcpy(&sc, &sc_bits, sizeof sc);
        float step = (float)((double)step_frac * sc);
        if (base < 0.0f) step = -step;
        float y = (float)(ra & 0x7FFFFu) * 0x1p-19f;
        r._f32[i] = base - step * y;
    }
    return r;
}
#if defined(__SSE4_1__)
/* KZ3 patch 1131 (spu round 110): fi in SSE4.1, the same operations as the loop above on four lanes at once. The loop
 * wrote each lane to memory and the next instruction read the vector back (a failed store-to-load forward on x86,
 * ~12-15 cycles per helper); fi/frest/frsqest/rotm were ~35 % of the 3-bone skinning job's hottest function
 * (job_01242c80 func_5868, K4 profile). Same steps: base = rb & 0xFFFFFC00; step = the 10-bit step field
 * times 2^(exp-140) in double (exact), one rounding to float (cvtpd2ps = the loop's cvtsd2ss), negated when base < 0
 * (an ordered compare: NaN and -0 keep the sign as the loop); y = (ra & 0x7FFFF) * 2^-19 (exact); base - step * y in
 * float (mulps/subps, no contraction, as the loop's mulss/subss). Exponent-255 lanes with the patch-1071 recompute on
 * go through the loop. Same bits: tools/spu/test_r110_vec.sh. */
/* KZ3 patch 1134 (spu round 111): spu__fi_lane (PR #287's integer fi) on four lanes, for the exponent-255 lanes. The
 * 1131 path sent any vector with such a lane to the loop: in K4 that was 1.4 % of the SPU samples (estimates of
 * near-zero values reach fi often). m = ((2^13 | base) << 19) - step*y = 2^32 + L, L = (base << 19) - step*y; when
 * L < 0 (step*y > base << 19, unsigned) m is normalized by one bit (exp - 1) and its bits 9..31 are those of 2L, else
 * those of L (all mod 2^32). Same bits as spu__fi_lane for every exponent (tools/spu/test_r111_vec.sh). */
static inline __m128i spu__fi_int4(__m128i A, __m128i B, __m128i e) {
    const __m128i P = _mm_slli_epi32(_mm_srli_epi32(B, 10), 19);                     /* (base & 0x1FFF) << 19 */
    const __m128i Q = _mm_mullo_epi32(_mm_and_si128(B, _mm_set1_epi32(0x3FF)), _mm_and_si128(A, _mm_set1_epi32(0x7FFFF)));
    const __m128i neg = _mm_xor_si128(_mm_cmpeq_epi32(_mm_max_epu32(P, Q), P), _mm_set1_epi32(-1));   /* P < Q */
    const __m128i L = _mm_sub_epi32(P, Q);
    const __m128i mant = _mm_and_si128(_mm_srli_epi32(_mm_blendv_epi8(L, _mm_add_epi32(L, L), neg), 9), _mm_set1_epi32(0x7FFFFF));
    const __m128i e2 = _mm_add_epi32(e, neg);                                           /* exp - (L < 0) */
    const __m128i zero = _mm_or_si128(_mm_cmpeq_epi32(e, _mm_setzero_si128()), _mm_cmpeq_epi32(e2, _mm_setzero_si128()));
    const __m128i r = _mm_or_si128(_mm_and_si128(B, _mm_set1_epi32((int)0x80000000u)), _mm_or_si128(_mm_slli_epi32(e2, 23), mant));
    return _mm_andnot_si128(zero, r);
}
SPU_HOT u128 spu_fi(u128 a, u128 b) {
    __m128i A, B; memcpy(&A, &a, 16); memcpy(&B, &b, 16);
    const __m128i e = _mm_and_si128(_mm_srli_epi32(B, 23), _mm_set1_epi32(0xFF));
    const __m128i x255 = _mm_cmpeq_epi32(e, _mm_set1_epi32(0xFF));
    const __m128 base = _mm_castsi128_ps(_mm_and_si128(B, _mm_set1_epi32((int)0xFFFFFC00u)));
    const __m128i sf = _mm_and_si128(B, _mm_set1_epi32(0x3FF));
    const __m128i bias = _mm_set1_epi64x(1023 - 140);
    const __m128d scl = _mm_castsi128_pd(_mm_slli_epi64(_mm_add_epi64(_mm_cvtepu32_epi64(e), bias), 52));
    const __m128d sch = _mm_castsi128_pd(_mm_slli_epi64(_mm_add_epi64(_mm_cvtepu32_epi64(_mm_srli_si128(e, 8)), bias), 52));
    const __m128 stl = _mm_cvtpd_ps(_mm_mul_pd(_mm_cvtepi32_pd(sf), scl));
    const __m128 sth = _mm_cvtpd_ps(_mm_mul_pd(_mm_cvtepi32_pd(_mm_srli_si128(sf, 8)), sch));
    __m128 step = _mm_movelh_ps(stl, sth);
    step = _mm_xor_ps(step, _mm_and_ps(_mm_cmplt_ps(base, _mm_setzero_ps()), _mm_castsi128_ps(_mm_set1_epi32((int)0x80000000u))));
    const __m128 y = _mm_mul_ps(_mm_cvtepi32_ps(_mm_and_si128(A, _mm_set1_epi32(0x7FFFF))), _mm_set1_ps(0x1p-19f));
    const __m128 r4 = _mm_sub_ps(base, _mm_mul_ps(step, y));
    if (__builtin_expect(!_mm_testz_si128(x255, x255), 0) && g_kz3_spu_xr)   /* patch 1134 (was spu__fi_ref) */
        return spu__iv(_mm_blendv_epi8(_mm_castps_si128(r4), spu__fi_int4(A, B, e), x255));
    u128 r; memcpy(&r, &r4, 16); return r;
}
#endif
#if defined(__SSE4_1__)
static inline u128 spu_mpyu(u128 a, u128 b) { const __m128i m = _mm_set1_epi32(0xFFFF); return spu__iv(_mm_mullo_epi32(_mm_and_si128(spu__vi(a), m), _mm_and_si128(spu__vi(b), m))); }
#else
static inline u128 spu_mpyu(u128 a, u128 b) { u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)a._u16[i*2]*(uint32_t)b._u16[i*2]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_mpyi(u128 a, int32_t imm) { return spu__iv(_mm_madd_epi16(_mm_and_si128(spu__vi(a), _mm_set1_epi32(0xFFFF)), _mm_set1_epi32((int)(uint16_t)imm))); }
#else
static inline u128 spu_mpyi(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._s32[i]=(int32_t)a._s16[i*2]*(int16_t)imm; return r; }
#endif

/* ---- bitwise logic (whole 128 bits) ---- */
#if defined(__SSE4_1__)
/* KZ3 patch 1132: the whole-register logic ops as SSE2 (pand/por/pxor/pandn). On the two _u64 halves GCC sometimes
 * computed them in general registers and stored 2 x 8 bytes that the next op reloaded as 16 (failed store forward). */
static inline u128 spu_and(u128 a, u128 b) { return spu__iv(_mm_and_si128(spu__vi(a), spu__vi(b))); }
#else
static inline u128 spu_and(u128 a, u128 b) { u128 r; r._u64[0]=a._u64[0]&b._u64[0]; r._u64[1]=a._u64[1]&b._u64[1]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_or(u128 a, u128 b)  { return spu__iv(_mm_or_si128(spu__vi(a), spu__vi(b))); }
#else
static inline u128 spu_or(u128 a, u128 b)  { u128 r; r._u64[0]=a._u64[0]|b._u64[0]; r._u64[1]=a._u64[1]|b._u64[1]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_xor(u128 a, u128 b) { return spu__iv(_mm_xor_si128(spu__vi(a), spu__vi(b))); }
#else
static inline u128 spu_xor(u128 a, u128 b) { u128 r; r._u64[0]=a._u64[0]^b._u64[0]; r._u64[1]=a._u64[1]^b._u64[1]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_nand(u128 a, u128 b){ return spu__iv(_mm_xor_si128(_mm_and_si128(spu__vi(a), spu__vi(b)), _mm_set1_epi32(-1))); }
#else
static inline u128 spu_nand(u128 a, u128 b){ u128 r; r._u64[0]=~(a._u64[0]&b._u64[0]); r._u64[1]=~(a._u64[1]&b._u64[1]); return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_nor(u128 a, u128 b) { return spu__iv(_mm_xor_si128(_mm_or_si128(spu__vi(a), spu__vi(b)), _mm_set1_epi32(-1))); }
#else
static inline u128 spu_nor(u128 a, u128 b) { u128 r; r._u64[0]=~(a._u64[0]|b._u64[0]); r._u64[1]=~(a._u64[1]|b._u64[1]); return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_andc(u128 a, u128 b){ return spu__iv(_mm_andnot_si128(spu__vi(b), spu__vi(a))); }
#else
static inline u128 spu_andc(u128 a, u128 b){ u128 r; r._u64[0]=a._u64[0]&~b._u64[0]; r._u64[1]=a._u64[1]&~b._u64[1]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_orc(u128 a, u128 b) { return spu__iv(_mm_or_si128(spu__vi(a), _mm_xor_si128(spu__vi(b), _mm_set1_epi32(-1)))); }
#else
static inline u128 spu_orc(u128 a, u128 b) { u128 r; r._u64[0]=a._u64[0]|~b._u64[0]; r._u64[1]=a._u64[1]|~b._u64[1]; return r; }
#endif
static inline u128 spu_andi(u128 a, int32_t imm){ u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]&(uint32_t)imm; return r; }
static inline u128 spu_ori(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]|(uint32_t)imm; return r; }
static inline u128 spu_xori(u128 a, int32_t imm){ u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]^(uint32_t)imm; return r; }

/* ---- count leading zeros / population count per byte ---- */
#if defined(__SSE4_1__)
/* KZ3 patch 1132: clz without the per-lane bsr loop (its four lane stores and the vector reload were a failed
 * store-to-load forward). x & ~(x >> 1) keeps the top set bit and clears the bit below it, so its float conversion
 * cannot round up to the next power of two: clz = 158 - biased exponent (min 32 for x = 0); x >= 2^31 gives 0. */
static inline u128 spu_clz(u128 a)  { const __m128i x = spu__vi(a);
    const __m128i e = _mm_srli_epi32(_mm_castps_si128(_mm_cvtepi32_ps(_mm_andnot_si128(_mm_srli_epi32(x, 1), x))), 23);
    const __m128i c = _mm_min_epu32(_mm_sub_epi32(_mm_set1_epi32(158), _mm_and_si128(e, _mm_set1_epi32(0xFF))), _mm_set1_epi32(32));
    return spu__iv(_mm_andnot_si128(_mm_srai_epi32(x, 31), c)); }
#else
static inline u128 spu_clz(u128 a)  { u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)spu_clz32(a._u32[i]); return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_cntb(u128 a) { const __m128i x = spu__vi(a), m = _mm_set1_epi8(0x0F);   /* patch 1132: nibble table */
    const __m128i t = _mm_setr_epi8(0,1,1,2, 1,2,2,3, 1,2,2,3, 2,3,3,4);
    return spu__iv(_mm_add_epi8(_mm_shuffle_epi8(t, _mm_and_si128(x, m)), _mm_shuffle_epi8(t, _mm_and_si128(_mm_srli_epi16(x, 4), m)))); }
#else
static inline u128 spu_cntb(u128 a) { u128 r; for(int i=0;i<16;i++){ uint8_t v=a._u8[i],c=0; while(v){c+=v&1;v>>=1;} r._u8[i]=c; } return r; }
#endif

/* ---- compares: all-ones / all-zeros per lane ---- */
static inline u128 spu_ceq(u128 a, u128 b)  { u128 r; for(int i=0;i<4;i++) r._u32[i]=(a._u32[i]==b._u32[i])?0xFFFFFFFFu:0; return r; }
static inline u128 spu_ceqh(u128 a, u128 b) { u128 r; for(int i=0;i<8;i++) r._u16[i]=(a._u16[i]==b._u16[i])?0xFFFFu:0; return r; }
static inline u128 spu_ceqb(u128 a, u128 b) { u128 r; for(int i=0;i<16;i++) r._u8[i]=(a._u8[i]==b._u8[i])?0xFFu:0; return r; }
static inline u128 spu_cgt(u128 a, u128 b)  { u128 r; for(int i=0;i<4;i++) r._u32[i]=(a._s32[i]>b._s32[i])?0xFFFFFFFFu:0; return r; }
static inline u128 spu_cgth(u128 a, u128 b) { u128 r; for(int i=0;i<8;i++) r._u16[i]=(a._s16[i]>b._s16[i])?0xFFFFu:0; return r; }
static inline u128 spu_cgtb(u128 a, u128 b) { u128 r; for(int i=0;i<16;i++) r._u8[i]=(a._s8[i]>b._s8[i])?0xFFu:0; return r; }
static inline u128 spu_clgt(u128 a, u128 b) { u128 r; for(int i=0;i<4;i++) r._u32[i]=(a._u32[i]>b._u32[i])?0xFFFFFFFFu:0; return r; }
static inline u128 spu_clgth(u128 a, u128 b){ u128 r; for(int i=0;i<8;i++) r._u16[i]=(a._u16[i]>b._u16[i])?0xFFFFu:0; return r; }
static inline u128 spu_clgtb(u128 a, u128 b){ u128 r; for(int i=0;i<16;i++) r._u8[i]=(a._u8[i]>b._u8[i])?0xFFu:0; return r; }
static inline u128 spu_ceqi(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._u32[i]=(a._s32[i]==imm)?0xFFFFFFFFu:0; return r; }
static inline u128 spu_cgti(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._u32[i]=(a._s32[i]>imm)?0xFFFFFFFFu:0; return r; }
static inline u128 spu_clgti(u128 a, int32_t imm){ u128 r; for(int i=0;i<4;i++) r._u32[i]=(a._u32[i]>(uint32_t)imm)?0xFFFFFFFFu:0; return r; }

/* ---- select / shuffle ---- */
#if defined(__SSE4_1__)
static inline u128 spu_selb(u128 a, u128 b, u128 c) {   /* patch 1132 */
    const __m128i C = spu__vi(c);
    return spu__iv(_mm_or_si128(_mm_andnot_si128(C, spu__vi(a)), _mm_and_si128(spu__vi(b), C)));
}
#else
static inline u128 spu_selb(u128 a, u128 b, u128 c) {
    u128 r;
    r._u64[0]=(a._u64[0]&~c._u64[0])|(b._u64[0]&c._u64[0]);
    r._u64[1]=(a._u64[1]&~c._u64[1])|(b._u64[1]&c._u64[1]);
    return r;
}
#endif
/* shufb special selectors per Cell BE ISA:
 *   sel & 0xE0 == 0xE0 -> 0x80
 *   sel & 0xC0 == 0xC0 -> 0xFF
 *   sel & 0xC0 == 0x80 -> 0x00
 *   otherwise           -> concat{a,b}[sel & 0x1F] */
#if defined(__SSE4_1__)
#include <smmintrin.h>
/* pshufb version: one of the hottest SPU ops (~11% of GH3's FMOD mixer task
 * as the byte loop). SPU byte P lives at host byte SPU_W(P), i.e. the bytes
 * of each 32-bit word reversed, so swap into SPU order, select, swap back. */
/* KZ3 patch 1041 (spu round 28): shufb in host byte order, without the three word swaps. Result host byte h is
 * SPU byte h ^ 3, so its control is host byte h of c as it stands; SPU source byte k (k = control & 0x1F) is
 * host byte (k & 15) ^ 3 of a (k < 16) or b. t = (control & 0x1F) ^ 3 keeps bit 4 (the a/b choice):
 * pshufb(a, t + 0x70) zeroes the b bytes (bit 7 set), pshufb(b, t - 0x10) zeroes the a bytes. Controls with
 * bit 7 set (10x -> 0x00, 110 -> 0xFF, 111 -> 0x80) come from a 16-entry table on the high nibble, selected by
 * the control's own sign bit. 11 vector ops instead of ~20. Bit-identical to the reference (host test
 * tools/spu/test_spu_fastcg.sh), so no runtime switch (a flag load per op cost more than it was worth in the
 * round-28 bench); spu_shufb_1035 keeps the previous version for the test's timing comparison. */
SPU_HOT u128 spu_shufb(u128 a, u128 b, u128 c) {   /* patch 1035: forced inline */
    {
        __m128i A, B, C; memcpy(&A, &a, 16); memcpy(&B, &b, 16); memcpy(&C, &c, 16);
        const __m128i t = _mm_xor_si128(_mm_and_si128(C, _mm_set1_epi8(0x1F)), _mm_set1_epi8(3));
        __m128i r = _mm_or_si128(_mm_shuffle_epi8(A, _mm_add_epi8(t, _mm_set1_epi8(0x70))),
                                 _mm_shuffle_epi8(B, _mm_add_epi8(t, _mm_set1_epi8((char)0xF0))));
        const __m128i lut = _mm_setr_epi8(0,0,0,0, 0,0,0,0, 0,0,0,0, (char)0xFF,(char)0xFF,(char)0x80,(char)0x80);
        const __m128i sp = _mm_shuffle_epi8(lut, _mm_and_si128(_mm_srli_epi16(C, 4), _mm_set1_epi8(0x0F)));
        r = _mm_blendv_epi8(r, sp, C);
        u128 out; memcpy(&out, &r, 16); return out;
    }
}
static inline u128 spu_shufb_1035(u128 a, u128 b, u128 c) {
    const __m128i sw = _mm_setr_epi8(3,2,1,0, 7,6,5,4, 11,10,9,8, 15,14,13,12);
    __m128i A, B, C; memcpy(&A, &a, 16); memcpy(&B, &b, 16); memcpy(&C, &c, 16);
    A = _mm_shuffle_epi8(A, sw); B = _mm_shuffle_epi8(B, sw); C = _mm_shuffle_epi8(C, sw);
    const __m128i idx = _mm_and_si128(C, _mm_set1_epi8(0x0F));
    const __m128i fromb = _mm_cmpeq_epi8(_mm_and_si128(C, _mm_set1_epi8(0x10)), _mm_set1_epi8(0x10));
    __m128i r = _mm_blendv_epi8(_mm_shuffle_epi8(A, idx), _mm_shuffle_epi8(B, idx), fromb);
    /* Special selectors: 10x -> 0x00, 110 -> 0xFF, 111 -> 0x80. */
    const __m128i m80 = _mm_cmpeq_epi8(_mm_and_si128(C, _mm_set1_epi8((char)0x80)), _mm_set1_epi8((char)0x80));
    const __m128i mC0 = _mm_cmpeq_epi8(_mm_and_si128(C, _mm_set1_epi8((char)0xC0)), _mm_set1_epi8((char)0xC0));
    const __m128i mE0 = _mm_cmpeq_epi8(_mm_and_si128(C, _mm_set1_epi8((char)0xE0)), _mm_set1_epi8((char)0xE0));
    const __m128i special = _mm_blendv_epi8(mC0, _mm_set1_epi8((char)0x80), mE0);
    r = _mm_shuffle_epi8(_mm_blendv_epi8(r, special, m80), sw);
    u128 out; memcpy(&out, &r, 16); return out;
}
/* The byte loop stays as the reference (tests/test_spu_shufb.c checks both). */
static inline u128 spu_shufb_ref(u128 a, u128 b, u128 c) {
    /* shufb is defined on SPU byte positions. Our u128 is host-native LE, so SPU
     * byte P lives at _u8[SPU_W(P)]; map every access (the concat source, the
     * control, and the result) through SPU_W so a control supplied as an immediate
     * (ila/il) or an LS-loaded constant -- already in true SPU byte order -- is
     * interpreted correctly. The cbd/chd/cwd/cdd generators below produce true
     * SPU-byte-order selectors to match. */
    uint8_t cat[32];
    for (int j=0;j<16;j++) cat[j]    = a._u8[SPU_W(j)];   /* concat SPU byte j  = a SPU byte j */
    for (int j=0;j<16;j++) cat[16+j] = b._u8[SPU_W(j)];   /* concat SPU byte 16+j = b SPU byte j */
    u128 r;
    for (int t=0;t<16;t++) {                              /* result SPU byte t */
        uint8_t s = c._u8[SPU_W(t)];                      /* control SPU byte t */
        uint8_t v;
        if      ((s & 0xE0)==0xE0) v=0x80;
        else if ((s & 0xC0)==0xC0) v=0xFF;
        else if ((s & 0xC0)==0x80) v=0x00;
        else                       v=cat[s & 0x1F];       /* concat SPU byte (s & 0x1F) */
        r._u8[SPU_W(t)] = v;
    }
    return r;
}
#else
static inline u128 spu_shufb(u128 a, u128 b, u128 c) {
    /* shufb is defined on SPU byte positions. Our u128 is host-native LE, so SPU
     * byte P lives at _u8[SPU_W(P)]; map every access (the concat source, the
     * control, and the result) through SPU_W so a control supplied as an immediate
     * (ila/il) or an LS-loaded constant -- already in true SPU byte order -- is
     * interpreted correctly. The cbd/chd/cwd/cdd generators below produce true
     * SPU-byte-order selectors to match. */
    uint8_t cat[32];
    for (int j=0;j<16;j++) cat[j]    = a._u8[SPU_W(j)];   /* concat SPU byte j  = a SPU byte j */
    for (int j=0;j<16;j++) cat[16+j] = b._u8[SPU_W(j)];   /* concat SPU byte 16+j = b SPU byte j */
    u128 r;
    for (int t=0;t<16;t++) {                              /* result SPU byte t */
        uint8_t s = c._u8[SPU_W(t)];                      /* control SPU byte t */
        uint8_t v;
        if      ((s & 0xE0)==0xE0) v=0x80;
        else if ((s & 0xC0)==0xC0) v=0xFF;
        else if ((s & 0xC0)==0x80) v=0x00;
        else                       v=cat[s & 0x1F];       /* concat SPU byte (s & 0x1F) */
        r._u8[SPU_W(t)] = v;
    }
    return r;
}
#define spu_shufb_ref spu_shufb
#endif
/* KZ3 patch 1082 (spu round 65): shufb with ra == rb (63 of the 66 shufb of ovl255's 0x5868 loop, 28 % of all lifted
 * shufb), emitted by spu_lifter.py for that case. Both halves of the 32-byte concat are a, so SPU source byte k is
 * host byte (k & 15) ^ 3 of a: one pshufb on (control & 0x0F) ^ 3 (bit 7 clear, so pshufb never zeroes) instead of
 * two pshufb and the a/b merge; the special selectors as in spu_shufb. 7 vector ops instead of 11; bit-identical to
 * spu_shufb(a, a, c) (tools/spu/test_spu_fastcg.c part 4). */
#if defined(__SSE4_1__)
SPU_HOT u128 spu_shufb1(u128 a, u128 c) {
    __m128i A, C; memcpy(&A, &a, 16); memcpy(&C, &c, 16);
    __m128i r = _mm_shuffle_epi8(A, _mm_xor_si128(_mm_and_si128(C, _mm_set1_epi8(0x0F)), _mm_set1_epi8(3)));
    const __m128i lut = _mm_setr_epi8(0,0,0,0, 0,0,0,0, 0,0,0,0, (char)0xFF,(char)0xFF,(char)0x80,(char)0x80);
    const __m128i sp = _mm_shuffle_epi8(lut, _mm_and_si128(_mm_srli_epi16(C, 4), _mm_set1_epi8(0x0F)));
    r = _mm_blendv_epi8(r, sp, C);
    u128 out; memcpy(&out, &r, 16); return out;
}
#else
static inline u128 spu_shufb1(u128 a, u128 c) { return spu_shufb(a, a, c); }
#endif
/* KZ3 patch 1108 (spu round 79): shufb1 with a loop-invariant control, its decode hoisted. The lifter
 * (spu_lifter.py, emit_source) finds functions with a loop, no calls and no ctx use besides gpr and LS, and for each
 * shufb1 control register the function never writes, emits SPU_SHUFB1_DEC(n) once at entry and spu_shufb1_h(a, spu__sdN,
 * c) at the uses (job 255's 0x5868 loop: 54 of 63 shufb1 on r11/r13/r21, none written in the function). The decode is
 * a function of the control alone: idx = (c & 0x8F) ^ 3 (the 1082 byte index, bit 7 kept so pshufb zeroes a special
 * selector's lane) and sp = the special byte per lane (0x00 for 0x80..0xBF and for every normal selector, 0xFF for
 * 0xC0..0xDF, 0x80 for 0xE0..0xFF); the result is pshufb(a, idx) | sp: 2 ops per shufb instead of 7.
 * Bit-identical to spu_shufb(a, a, c) (tools/spu/test_spu_shufh.sh). -DSPU_SHUFB_HOIST=0 = old (spu_shufb1 at
 * every use, no decode). */
#ifndef SPU_SHUFB_HOIST
#  define SPU_SHUFB_HOIST 1
#endif
#if SPU_SHUFB_HOIST && defined(__SSE4_1__)
typedef struct { __m128i idx, sp; } spu_shufb1_d;
SPU_HOT spu_shufb1_d spu_shufb1_dec(u128 c) {
    __m128i C; memcpy(&C, &c, 16);
    const __m128i lut = _mm_setr_epi8(0,0,0,0, 0,0,0,0, 0,0,0,0, (char)0xFF,(char)0xFF,(char)0x80,(char)0x80);
    spu_shufb1_d d;
    d.idx = _mm_xor_si128(_mm_and_si128(C, _mm_set1_epi8((char)0x8F)), _mm_set1_epi8(3));
    d.sp  = _mm_shuffle_epi8(lut, _mm_and_si128(_mm_srli_epi16(C, 4), _mm_set1_epi8(0x0F)));
    return d;
}
SPU_HOT u128 spu_shufb1_h(u128 a, spu_shufb1_d d, u128 c) {
    (void)c;
    __m128i A; memcpy(&A, &a, 16);
    __m128i r = _mm_or_si128(_mm_shuffle_epi8(A, d.idx), d.sp);
    u128 out; memcpy(&out, &r, 16); return out;
}
#  define SPU_SHUFB1_DEC(n) const spu_shufb1_d spu__sd##n = spu_shufb1_dec(ctx->gpr[n]);
#else
typedef int spu_shufb1_d;
#  define spu_shufb1_h(a, d, c) spu_shufb1((a), (c))
#  define SPU_SHUFB1_DEC(n)
#endif

/* ---- shift / rotate immediate (word lanes) ---- */
static inline u128 spu_shli(u128 a, int sh)  { u128 r; sh&=0x3F; for(int i=0;i<4;i++) r._u32[i]=(sh>31)?0:(a._u32[i]<<sh); return r; }
static inline u128 spu_shlhi(u128 a, int sh) { u128 r; sh&=0x1F; for(int i=0;i<8;i++) r._u16[i]=(sh>15)?0:(uint16_t)(a._u16[i]<<sh); return r; }
static inline u128 spu_roti(u128 a, int sh)  { u128 r; sh&=31; for(int i=0;i<4;i++) r._u32[i]= sh ? ((a._u32[i]<<sh)|(a._u32[i]>>(32-sh))) : a._u32[i]; return r; }
static inline u128 spu_rothi(u128 a, int sh) { u128 r; sh&=15; for(int i=0;i<8;i++) r._u16[i]=(uint16_t)((a._u16[i]<<sh)|(a._u16[i]>>(16-sh))); return r; }
static inline u128 spu_rotmi(u128 a, int i7)  { u128 r; int sh=(0-i7)&0x3F; for(int i=0;i<4;i++) r._u32[i]=(sh>31)?0:(a._u32[i]>>sh); return r; }
static inline u128 spu_rotmai(u128 a, int i7) { u128 r; int sh=(0-i7)&0x3F; for(int i=0;i<4;i++) r._s32[i]=(sh>31)?(a._s32[i]>>31):(a._s32[i]>>sh); return r; }
static inline u128 spu_rotmhi(u128 a, int i7) { u128 r; int sh=(0-i7)&0x1F; for(int i=0;i<8;i++) r._u16[i]=(sh>15)?0:(uint16_t)(a._u16[i]>>sh); return r; }
/* KZ3 patch 1038 (spu round 27): the quadword byte shifts/rotates as one pshufb. The byte loops below
 * (16 iterations through memory, ~30-50 host instructions each, GCC does not vectorise them) were a generic
 * cost of every lifted job. Result SPU byte i takes source SPU byte t = i + d (d = sh for left shifts and
 * rotates, -sh for the rotqm right shifts); a rotate wraps t mod 16, a shift yields 0 when t leaves 0..15.
 * Host byte h holds SPU byte h ^ 3 (SPU_W), so the pshufb index of host byte h is (t ^ 3), or 0x80 (zero).
 * With a constant shift the index folds to a constant. g_kz3_spu_slowcg (KZ3_SPU_FASTCG=0, read by the
 * runtime at start) keeps the old loops for A/B runs. */
#if defined(__SSE4_1__)
extern int g_kz3_spu_slowcg;
/* KZ3 patch 1133 (spu round 111): the KZ3_SPU_FASTCG=0 byte loop out of line, here instead of in each helper. With the
 * loop inline after SPU_FASTPERM the helpers' operand was address-taken, so GCC copied the register through two
 * 64-bit GPR stores into a stack slot and pshufb read it back as 16 bytes (a failed store-to-load forward; spu_rotqbyi
 * in job_011f7d00 func_5700 took 13 % of that function's K4 samples on those reloads). Same bytes as each helper's
 * loop: result SPU byte i = a SPU byte i + d (mod 16 with wrap, else 0 out of 0..15). */
SPU_XR_COLD u128 spu__byteperm_ref(u128 a, int d, int wrap) {
    u128 r;
    for (int i = 0; i < 16; i++) { int s = i + d; if (wrap) s &= 15; r._u8[SPU_W(i)] = (s < 0 || s > 15) ? 0 : a._u8[SPU_W(s)]; }
    return r;
}
SPU_HOT u128 spu__byteperm(u128 a, int d, int wrap) {
    if (__builtin_expect(g_kz3_spu_slowcg == 1, 0)) return spu__byteperm_ref(a, d, wrap);
    const __m128i iv = _mm_setr_epi8(3,2,1,0, 7,6,5,4, 11,10,9,8, 15,14,13,12);   /* SPU byte of host byte h */
    __m128i t = _mm_add_epi8(iv, _mm_set1_epi8((char)d));
    __m128i idx;
    if (wrap) idx = _mm_xor_si128(_mm_and_si128(t, _mm_set1_epi8(0x0F)), _mm_set1_epi8(3));
    else {
        /* d in -31..31, so t in -31..46: out of range is t < 0 or t > 15 */
        const __m128i out = _mm_or_si128(_mm_cmpgt_epi8(t, _mm_set1_epi8(15)), _mm_cmplt_epi8(t, _mm_setzero_si128()));
        idx = _mm_or_si128(_mm_xor_si128(t, _mm_set1_epi8(3)), out);
    }
    __m128i A; memcpy(&A, &a, 16);
    A = _mm_shuffle_epi8(A, idx);
    u128 r; memcpy(&r, &A, 16); return r;
}
#  define SPU_FASTPERM(expr) return (expr)   /* 1040: 2 = fast, no FTZ; patch 1133: KZ3_SPU_FASTCG=0 in spu__byteperm */
#else
#  define SPU_FASTPERM(expr) ((void)0)
#endif
static inline u128 spu_shlqbyi(u128 a, int sh) { u128 r=spu_zero(); sh&=0x1F; SPU_FASTPERM(sh>=16 ? r : spu__byteperm(a, sh, 0)); for(int i=0;i<16;i++){ int s=i+sh; if(s<16) r._u8[SPU_W(i)]=a._u8[SPU_W(s)]; } return r; }
static inline u128 spu_rotqbyi(u128 a, int sh) { u128 r; sh&=0x0F; SPU_FASTPERM(spu__byteperm(a, sh, 1)); for(int i=0;i<16;i++) r._u8[SPU_W(i)]=a._u8[SPU_W((i+sh)&0x0F)]; return r; }
/* Bit-level quadword shifts/rotates operate on the WHOLE 128-bit big-endian
 * value. Our _u64[0]/_u64[1] are word-SCRAMBLED (host-LE: _u64[0] = word0 |
 * word1<<32, but SPU's MS half is word0<<32 | word1), so native shifts on them
 * corrupt any bits crossing a 32-bit boundary. Assemble the logical hi/lo halves
 * with _u32[0] as most-significant, shift, then disassemble. */
static inline u128 spu_shlqbii(u128 a, int sh) { sh&=7; if(!sh) return a;
    uint64_t hi=((uint64_t)a._u32[0]<<32)|a._u32[1], lo=((uint64_t)a._u32[2]<<32)|a._u32[3];
    uint64_t nhi=(hi<<sh)|(lo>>(64-sh)), nlo=(lo<<sh);
    u128 r; r._u32[0]=(uint32_t)(nhi>>32); r._u32[1]=(uint32_t)nhi; r._u32[2]=(uint32_t)(nlo>>32); r._u32[3]=(uint32_t)nlo; return r; }
static inline u128 spu_rotqbii(u128 a, int sh) { sh&=7; if(!sh) return a;
    uint64_t hi=((uint64_t)a._u32[0]<<32)|a._u32[1], lo=((uint64_t)a._u32[2]<<32)|a._u32[3];
    uint64_t nhi=(hi<<sh)|(lo>>(64-sh)), nlo=(lo<<sh)|(hi>>(64-sh));
    u128 r; r._u32[0]=(uint32_t)(nhi>>32); r._u32[1]=(uint32_t)nhi; r._u32[2]=(uint32_t)(nlo>>32); r._u32[3]=(uint32_t)nlo; return r; }

/* ---- single-precision float (4 lanes) ---- */
/* patch 1079: forced inline, the exponent-255 recompute in spu__xr_fix (was SPU_XR_FIX2 in the body, patch 1071) */
#if defined(__SSE2__)
#  define SPU__F2(r, a, b, ps, sc) __m128 _A, _B; memcpy(&_A, &(a), 16); memcpy(&_B, &(b), 16); \
    const __m128 _R = ps(_A, _B); memcpy(&(r), &_R, 16)
#else
#  define SPU__F2(r, a, b, ps, sc) for (int i = 0; i < 4; i++) (r)._f32[i] = sc
#endif
/* KZ3 patch 1105 (spu round 78): the exponent-255 lanes of fa/fs/fm from the result alone. An infinity or NaN
 * operand gives an infinity or NaN result in every MXCSR mode (rounding, FTZ, DAZ), so the result's mask equals
 * spu__xr_mask3(a, b, r); same lanes, same recompute (tools/spu/test_spu_rmask.sh). -DSPU_XR_RMASK=0 = old. */
#ifndef SPU_XR_RMASK
#  define SPU_XR_RMASK 1
#endif
/* kz3-rmask begin */
#if SPU_XR_RMASK
#  define SPU__XRM_AR(a, b, r) spu__xr_mask(r)
#else
#  define SPU__XRM_AR(a, b, r) spu__xr_mask3(a, b, r)
#endif
/* kz3-rmask end */
SPU_HOT u128 spu_fa(u128 a, u128 b) { u128 r; SPU__F2(r, a, b, _mm_add_ps, a._f32[i] + b._f32[i]); SPU_XR_RET_Q(SPU__XRM_AR(a, b, r), r, a, b, SPU_XR_FA); }
SPU_HOT u128 spu_fs(u128 a, u128 b) { u128 r; SPU__F2(r, a, b, _mm_sub_ps, a._f32[i] - b._f32[i]); SPU_XR_RET_Q(SPU__XRM_AR(a, b, r), r, a, b, SPU_XR_FS); }

/* RI8 scale: float-to-int uses 2^(173-i8), int-to-float 2^(i8-155).
 * The canonical immediates 173 and 155 are identity conversions. */
/* patch 1079: forced inline (the lifted code passes i8 as a constant, so exp2 folds), the recompute out of line */
/* KZ3 patch 1097 (spu round 72): the four lanes in SSE4.1 double arithmetic instead of a scalar loop per lane (the
 * mixer's cfltu was 2.6 % of the audio job, spu round 71). Same operations as the loop: the float lane widened to
 * double (exact), times the power of two (exact; 2^-82..2^173 built from its exponent bits), clamped, truncated
 * towards zero; cfltu has no unsigned double->u32 conversion in SSE, so it floors (= truncates for v >= 0) and
 * converts floor(v) - 2^31 (exact: an integer below 2^32), then flips the top bit. csflt/cuflt: the integer widened
 * to double (exact; cuflt via the signed value + 2^31), times the power of two, one rounding to float. Exponent-255
 * lanes are recomputed by SPU_XR_RET as before. Same bits as the loops (tools/spu/test_spu_cg72.sh); the loops are
 * kept for builds without SSE4.1. */
static inline double spu__pow2d(int e) { uint64_t u = (uint64_t)(1023 + e) << 52; double d; memcpy(&d, &u, 8); return d; }
#if defined(__SSE4_1__)
static inline __m128d spu__cvt_lo(__m128 v) { return _mm_cvtps_pd(v); }
static inline __m128d spu__cvt_hi(__m128 v) { return _mm_cvtps_pd(_mm_movehl_ps(v, v)); }
SPU_HOT u128 spu_cflts(u128 a, int i8){ u128 r; __m128 A; memcpy(&A, &a, 16);
    const __m128d f = _mm_set1_pd(spu__pow2d(173 - i8)), hi = _mm_set1_pd(2147483647.0), lo = _mm_set1_pd(-2147483648.0);
    const __m128d l = _mm_max_pd(lo, _mm_min_pd(hi, _mm_mul_pd(spu__cvt_lo(A), f)));   /* NaN stays NaN, as the loop */
    const __m128d h = _mm_max_pd(lo, _mm_min_pd(hi, _mm_mul_pd(spu__cvt_hi(A), f)));
    const __m128i R = _mm_unpacklo_epi64(_mm_cvttpd_epi32(l), _mm_cvttpd_epi32(h)); memcpy(&r, &R, 16);
    SPU_XR_RET(spu__xr_mask(a), r, a, a, SPU_XR_CFLTS, i8); }
SPU_HOT u128 spu_cfltu(u128 a, int i8){ u128 r; __m128 A; memcpy(&A, &a, 16);
    const __m128d f = _mm_set1_pd(spu__pow2d(173 - i8)), hi = _mm_set1_pd(4294967295.0), z = _mm_setzero_pd(),
                  b31 = _mm_set1_pd(2147483648.0);
    const __m128d l = _mm_sub_pd(_mm_floor_pd(_mm_min_pd(hi, _mm_max_pd(z, _mm_mul_pd(spu__cvt_lo(A), f)))), b31);
    const __m128d h = _mm_sub_pd(_mm_floor_pd(_mm_min_pd(hi, _mm_max_pd(z, _mm_mul_pd(spu__cvt_hi(A), f)))), b31);
    const __m128i R = _mm_xor_si128(_mm_unpacklo_epi64(_mm_cvttpd_epi32(l), _mm_cvttpd_epi32(h)),
                                    _mm_set1_epi32((int)0x80000000u));
    memcpy(&r, &R, 16);
    SPU_XR_RET(spu__xr_mask(a), r, a, a, SPU_XR_CFLTU, i8); }
SPU_HOT u128 spu_csflt(u128 a, int i8){ u128 r; __m128i A; memcpy(&A, &a, 16);
    const __m128d f = _mm_set1_pd(spu__pow2d(i8 - 155));
    const __m128 R = _mm_movelh_ps(_mm_cvtpd_ps(_mm_mul_pd(_mm_cvtepi32_pd(A), f)),
                                   _mm_cvtpd_ps(_mm_mul_pd(_mm_cvtepi32_pd(_mm_unpackhi_epi64(A, A)), f)));
    memcpy(&r, &R, 16);
    SPU_XR_RET(spu__xr_mask(r), r, a, a, SPU_XR_CSFLT, i8); }
SPU_HOT u128 spu_cuflt(u128 a, int i8){ u128 r; __m128i A; memcpy(&A, &a, 16);
    const __m128d f = _mm_set1_pd(spu__pow2d(i8 - 155)), b31 = _mm_set1_pd(2147483648.0);
    A = _mm_xor_si128(A, _mm_set1_epi32((int)0x80000000u));
    const __m128d l = _mm_add_pd(_mm_cvtepi32_pd(A), b31), h = _mm_add_pd(_mm_cvtepi32_pd(_mm_unpackhi_epi64(A, A)), b31);
    const __m128 R = _mm_movelh_ps(_mm_cvtpd_ps(_mm_mul_pd(l, f)), _mm_cvtpd_ps(_mm_mul_pd(h, f)));
    memcpy(&r, &R, 16);
    SPU_XR_RET(spu__xr_mask(r), r, a, a, SPU_XR_CUFLT, i8); }
#else
SPU_HOT u128 spu_cflts(u128 a, int i8){ u128 r; double f=spu__pow2d(173-i8);
    for(int i=0;i<4;i++){ double v=(double)a._f32[i]*f; if(v>2147483647.0)v=2147483647.0; if(v<-2147483648.0)v=-2147483648.0; r._s32[i]=(int32_t)v; }
    SPU_XR_RET(spu__xr_mask(a), r, a, a, SPU_XR_CFLTS, i8); }
SPU_HOT u128 spu_cfltu(u128 a, int i8){ u128 r; double f=spu__pow2d(173-i8);
    for(int i=0;i<4;i++){ double v=(double)a._f32[i]*f; if(v<0)v=0; if(v>4294967295.0)v=4294967295.0; r._u32[i]=(uint32_t)v; }
    SPU_XR_RET(spu__xr_mask(a), r, a, a, SPU_XR_CFLTU, i8); }
SPU_HOT u128 spu_csflt(u128 a, int i8){ u128 r; double f=spu__pow2d(i8-155);
    for(int i=0;i<4;i++) r._f32[i]=(float)((double)a._s32[i]*f);
    SPU_XR_RET(spu__xr_mask(r), r, a, a, SPU_XR_CSFLT, i8); }
SPU_HOT u128 spu_cuflt(u128 a, int i8){ u128 r; double f=spu__pow2d(i8-155);
    for(int i=0;i<4;i++) r._f32[i]=(float)((double)a._u32[i]*f);
    SPU_XR_RET(spu__xr_mask(r), r, a, a, SPU_XR_CUFLT, i8); }
#endif
SPU_HOT u128 spu_fm(u128 a, u128 b) { u128 r; SPU__F2(r, a, b, _mm_mul_ps, a._f32[i] * b._f32[i]); SPU_XR_RET_Q(SPU__XRM_AR(a, b, r), r, a, b, SPU_XR_FM); }   /* patch 1079 */
/* KZ3 patch 1035: fused multiply-add without the libm call. Without -mfma, fmaf is MinGW's software
 * routine (with frexp/ldexp inside; ~3 % of the level's SPURS samples in spu round 21). The product of two
 * floats is exact in double, so s = a*b + c has one double rounding; rounding s to float then equals the
 * correctly rounded fused result unless s sits exactly on a float rounding midpoint (low 29 bits
 * 0x10000000) or outside the normal float range (zero, subnormal, overflow, inf, NaN): those rare cases
 * still call fmaf, so the result is bit-identical to the old fmaf path.
 * ASSUMPTION: the host rounding mode is round-to-nearest without DAZ (nothing in the runtime changes MXCSR). */
SPU_HOT float spu__fmaf(float a, float b, float c) {
#if defined(__FMA__)
    return __builtin_fmaf(a, b, c);
#else
    const double s = (double)a * (double)b + (double)c;
    uint64_t u; memcpy(&u, &s, sizeof u);
    const uint32_t e = (uint32_t)(u >> 52) & 0x7FFu;
    if (__builtin_expect((u & 0x1FFFFFFFull) != 0x10000000ull && e - (1023u - 126u) < 254u, 1))
        return (float)s;
    return fmaf(a, b, c);
#endif
}
/* KZ3 patch 1038 (spu round 27): the four lanes at once in SSE4.1 double arithmetic, same rule as
 * spu__fmaf (one double rounding of the exact product sum, then to float), plus an exact-zero sum taken
 * inline: a double sum of two doubles is 0 only when it is exactly 0, and the sign rule is the same as the
 * fused one. The level profile (spu-27a) had 19 % of the audio job's (ovl260) host samples inside MinGW's
 * fmaf: the mixer's silent buffers made every sum an exact zero, which the scalar rule sent to fmaf.
 * A lane outside the rule (float subnormal/overflow range, NaN/inf, a rounding midpoint) runs all four
 * lanes through spu__fmaf as before. KZ3_SPU_FASTCG=0 keeps the old per-lane path. */
#if defined(__SSE4_1__)   /* patch 1097: with -mfma too (hardware fast path in spu__fma4) */
#if defined(__FMA__)
#include <immintrin.h>
#endif
/* KZ3 patch 1040 (spu round 28): SPU single-precision flush-to-zero for fma/fms/fnms results.
 * g_kz3_spu_slowcg == 0 (KZ3_SPU_FASTCG >= 1040, the default; 2 = the 1038 fast paths without FTZ, 1 = the old
 * paths; one variable, so each op still loads one flag): a result that would be a float subnormal is +-0 with the
 * sign of the IEEE result. ASSUMPTION (not confirmed from ISA text available in this repo; re-notes-spu.md
 * "Known deviations" records the SPU single-precision unit as flushing denormals): this matches the SPU, so the
 * change only moves results that were IEEE-subnormal on the host towards the hardware's. Why: a decaying IIR tail
 * (silence through a filter or reverb) stays at a non-zero subnormal fixed point under IEEE rounding (e.g.
 * y = 0.99 * y keeps 2^-149 forever), and each such lane sent the whole vector to libm fmaf (spu round 27:
 * 2,608 samples left in fmaf). Inputs are not flushed (DAZ); a subnormal input only changes a non-tiny result
 * in its last bit at most. One |s| value (2^-126 - 2^-150, where the double sum's own rounding could decide
 * between FLT_MIN and a subnormal) still takes the exact path.
 * g_kz3_fma_stats (KZ3_SPU_FMASTATS=1, or set by a test): count the fallback lanes by reason
 * (kz3_spu_fma_note, out of line in spu_drain.c; prints a line every 2^18 fallback vectors). */
extern int g_kz3_fma_stats;
void kz3_spu_fma_note(const double s[4], int ftz);
/* patch 1079: only the patch-1038 fast path stays inline; the FTZ retry, the stats and the per-lane reference path
 * (with the 1071 recompute) are the same code, moved into two cold functions. */
SPU_XR_COLD u128 spu__fma4_ref(u128 a, u128 b, u128 c, int negb, int negc, int cgm) {
    u128 r;
    for (int i = 0; i < 4; i++)
        r._f32[i] = spu__fmaf(a._f32[i], negb ? -b._f32[i] : b._f32[i], negc ? -c._f32[i] : c._f32[i]);
    /* patch 1071: the fast path above never takes an exponent-255 operand (it reads as Inf/NaN in double) */
    SPU_XR_FIXM(spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(c) | spu__xr_mask(r), r, a, b,
                spu__fma_lane(x, y, c._u32[_i], negb ? 0x80000000u : 0u, negc ? 0x80000000u : 0u));
    if (cgm == 0)
        for (int i = 0; i < 4; i++)
            if (r._f32[i] != 0.0f && __builtin_fabsf(r._f32[i]) < 0x1p-126f) r._u32[i] &= 0x80000000u;
    return r;
}
/* patch 1082: the cold paths take the operands as __m128 (see SPU_XR_RET): with u128 arguments the inline fast path
 * loaded each operand as two general registers and rebuilt it with pinsrq (9 instructions for 3 loads). */
SPU_XR_COLD u128 spu__fma4_refv(__m128 av, __m128 bv, __m128 cv, int negb, int negc, int cgm) {
    u128 a, b, c; memcpy(&a, &av, 16); memcpy(&b, &bv, 16); memcpy(&c, &cv, 16);
    return spu__fma4_ref(a, b, c, negb, negc, cgm);
}
SPU_XR_COLD u128 spu__fma4_slow(__m128 av, __m128 bv, __m128 cv, int negb, int negc, int cgm, __m128d sl, __m128d sh,
                                __m128d okl, __m128d okh) {
    /* patch 1082: |sl|, |sh| recomputed here (seven vector arguments fit the xmm argument registers) */
    const __m128d absm = _mm_castsi128_pd(_mm_set1_epi64x(0x7FFFFFFFFFFFFFFFll));
    const __m128d al = _mm_and_pd(sl, absm), ah = _mm_and_pd(sh, absm);
    const __m128d lo = _mm_set1_pd(0x1p-126);
    const int ftz = cgm == 0;
    /* KZ3 patch 1097 (spu round 72): a rounding midpoint is only a problem when the double sum was itself rounded.
     * When p + c is exact in double (TwoSum error 0; the product p = a*b of two floats is always exact), s IS the
     * fused value and its one rounding to float is the correctly rounded fma, the same value fmaf returns. Products
     * of short mantissas (PCM samples times gains) land on midpoints often: the audio mixer sent them all to the
     * per-lane reference path (spu__fma4_ref 2.4 % of the job, spu round 71). Normal-range lanes only, as before. */
    {
        __m128 A = av, B = bv, C = cv;
        const __m128 sgn = _mm_castsi128_ps(_mm_set1_epi32((int)0x80000000u));
        if (negb) B = _mm_xor_ps(B, sgn);
        if (negc) C = _mm_xor_ps(C, sgn);
        const __m128d pl = _mm_mul_pd(_mm_cvtps_pd(A), _mm_cvtps_pd(B)), cl = _mm_cvtps_pd(C);
        const __m128d ph = _mm_mul_pd(_mm_cvtps_pd(_mm_movehl_ps(A, A)), _mm_cvtps_pd(_mm_movehl_ps(B, B))),
                      ch = _mm_cvtps_pd(_mm_movehl_ps(C, C));
        const __m128d bl = _mm_sub_pd(sl, pl), bh = _mm_sub_pd(sh, ph);
        const __m128d el = _mm_add_pd(_mm_sub_pd(pl, _mm_sub_pd(sl, bl)), _mm_sub_pd(cl, bl));
        const __m128d eh = _mm_add_pd(_mm_sub_pd(ph, _mm_sub_pd(sh, bh)), _mm_sub_pd(ch, bh));
        const __m128d hi = _mm_set1_pd(0x1p128), z = _mm_setzero_pd();
        okl = _mm_or_pd(okl, _mm_and_pd(_mm_cmpeq_pd(el, z), _mm_and_pd(_mm_cmpge_pd(al, lo), _mm_cmplt_pd(al, hi))));
        okh = _mm_or_pd(okh, _mm_and_pd(_mm_cmpeq_pd(eh, z), _mm_and_pd(_mm_cmpge_pd(ah, lo), _mm_cmplt_pd(ah, hi))));
    }
    if (ftz) {   /* off the common path: tiny sums are fine too, their result is flushed */
        const __m128d edge = _mm_set1_pd(0x1p-126 - 0x1p-150);
        okl = _mm_or_pd(okl, _mm_andnot_pd(_mm_cmpeq_pd(al, edge), _mm_cmplt_pd(al, lo)));
        okh = _mm_or_pd(okh, _mm_andnot_pd(_mm_cmpeq_pd(ah, edge), _mm_cmplt_pd(ah, lo)));
    }
    if ((_mm_movemask_pd(okl) & _mm_movemask_pd(okh)) == 3) {
        __m128 r4 = _mm_movelh_ps(_mm_cvtpd_ps(sl), _mm_cvtpd_ps(sh));
        if (ftz) {
            const __m128 fsgn = _mm_castsi128_ps(_mm_set1_epi32((int)0x80000000u));   /* |r| < FLT_MIN -> +-0 */
            const __m128 tiny = _mm_cmplt_ps(_mm_andnot_ps(fsgn, r4), _mm_set1_ps(0x1p-126f));
            r4 = _mm_blendv_ps(r4, _mm_and_ps(r4, fsgn), tiny);
        }
        u128 r; memcpy(&r, &r4, 16); return r;
    }
    if (__builtin_expect(g_kz3_fma_stats, 0)) {
        double sv[4]; _mm_storeu_pd(sv, sl); _mm_storeu_pd(sv + 2, sh);
        kz3_spu_fma_note(sv, ftz);
    }
    if (__builtin_expect(g_kz3_xr_stats, 0)) {   /* patch 1088 */
        u128 a, b, c; memcpy(&a, &av, 16); memcpy(&b, &bv, 16); memcpy(&c, &cv, 16);
        const unsigned xm = spu__xr_mask3(a, b, c);
        if (xm) kz3_spu_xr_note(SPU_XR_FMA | negb << 4 | negc << 5, xm, a._u32, b._u32, c._u32, 0, __builtin_return_address(0));
    }
    return spu__fma4_refv(av, bv, cv, negb, negc, cgm);
}
SPU_HOT u128 spu__fma4(u128 a, u128 b, u128 c, int negb, int negc) {
    const int cgm = g_kz3_spu_slowcg;
#if defined(__FMA__)
    /* KZ3 patch 1097 (spu round 72): with -mfma (KZ3_SPU_ISA) one fused multiply-add per vector. Its result r is the
     * correctly rounded fused value, which is what the double path below returns for every lane it takes inline or
     * through fmaf. The lanes that path treats specially are all caught by r's exponent: exponent 255 (an inf/NaN
     * operand, i.e. a patch-1071 exponent-255 lane, or an overflow), exponent 0 with a non-zero mantissa (the FTZ
     * flush) and exponent 1 (just above the flush edge, where the double sum's own rounding decides). Any such lane
     * sends the vector through the double path unchanged, so the results are the same bits (FTZ mode, the
     * default; the other modes take the double path). A zero r is its own FTZ result (sign included). */
    if (__builtin_expect(cgm == 0, 1)) {
        __m128 A, B, C; memcpy(&A, &a, 16); memcpy(&B, &b, 16); memcpy(&C, &c, 16);
        const __m128 sgn = _mm_castsi128_ps(_mm_set1_epi32((int)0x80000000u));
        if (negb) B = _mm_xor_ps(B, sgn);
        if (negc) C = _mm_xor_ps(C, sgn);
        const __m128 r4 = _mm_fmadd_ps(A, B, C);
        const __m128i ab = _mm_and_si128(_mm_castps_si128(r4), _mm_set1_epi32(0x7FFFFFFF));
#ifndef SPU_FMA_ODD4
#  define SPU_FMA_ODD4 1
#endif
#if SPU_FMA_ODD4   /* KZ3 patch 1106: |r| + 0x7F000000 > -0x01800001 (signed) = not normal; ptest with |r| drops zeros */
        /* kz3-fmaodd begin */
        const __m128i nn = _mm_cmpgt_epi32(_mm_add_epi32(ab, _mm_set1_epi32(0x7F000000)), _mm_set1_epi32(-0x01800001));
        if (__builtin_expect(_mm_testz_si128(nn, ab), 1)) { u128 r; memcpy(&r, &r4, 16); return r; }
        /* kz3-fmaodd end */
#else
        const __m128i odd = _mm_or_si128(
            _mm_andnot_si128(_mm_cmpeq_epi32(ab, _mm_setzero_si128()), _mm_cmplt_epi32(ab, _mm_set1_epi32(0x01000000))),
            _mm_cmpgt_epi32(ab, _mm_set1_epi32(0x7F7FFFFF)));
        if (__builtin_expect(_mm_testz_si128(odd, odd), 1)) { u128 r; memcpy(&r, &r4, 16); return r; }
#endif
    }
#endif
    __m128 A0, B0, C0; memcpy(&A0, &a, 16); memcpy(&B0, &b, 16); memcpy(&C0, &c, 16);
    if (__builtin_expect(cgm != 1, 1)) {
        __m128 A = A0, B = B0, C = C0;
        const __m128 sgn = _mm_castsi128_ps(_mm_set1_epi32((int)0x80000000u));
        if (negb) B = _mm_xor_ps(B, sgn);
        if (negc) C = _mm_xor_ps(C, sgn);
        const __m128d sl = _mm_add_pd(_mm_mul_pd(_mm_cvtps_pd(A), _mm_cvtps_pd(B)), _mm_cvtps_pd(C));
        const __m128d sh = _mm_add_pd(_mm_mul_pd(_mm_cvtps_pd(_mm_movehl_ps(A, A)), _mm_cvtps_pd(_mm_movehl_ps(B, B))),
                                      _mm_cvtps_pd(_mm_movehl_ps(C, C)));
        const __m128d absm = _mm_castsi128_pd(_mm_set1_epi64x(0x7FFFFFFFFFFFFFFFll));
        const __m128d lo = _mm_set1_pd(0x1p-126), hi = _mm_set1_pd(0x1p128), z = _mm_setzero_pd();
        const __m128i m29 = _mm_set1_epi64x(0x1FFFFFFFll), mid = _mm_set1_epi64x(0x10000000ll);
        const __m128d al = _mm_and_pd(sl, absm), ah = _mm_and_pd(sh, absm);
        __m128d okl = _mm_or_pd(_mm_andnot_pd(_mm_castsi128_pd(_mm_cmpeq_epi64(_mm_and_si128(_mm_castpd_si128(sl), m29), mid)),
                                                    _mm_and_pd(_mm_cmpge_pd(al, lo), _mm_cmplt_pd(al, hi))), _mm_cmpeq_pd(sl, z));
        __m128d okh = _mm_or_pd(_mm_andnot_pd(_mm_castsi128_pd(_mm_cmpeq_epi64(_mm_and_si128(_mm_castpd_si128(sh), m29), mid)),
                                              _mm_and_pd(_mm_cmpge_pd(ah, lo), _mm_cmplt_pd(ah, hi))), _mm_cmpeq_pd(sh, z));
        if (__builtin_expect((_mm_movemask_pd(okl) & _mm_movemask_pd(okh)) == 3, 1)) {   /* as patch 1038 */
            const __m128 r4 = _mm_movelh_ps(_mm_cvtpd_ps(sl), _mm_cvtpd_ps(sh));
            u128 r; memcpy(&r, &r4, 16); return r;
        }
        return spu__fma4_slow(A0, B0, C0, negb, negc, cgm, sl, sh, okl, okh);
    }
    return spu__fma4_refv(A0, B0, C0, negb, negc, cgm);
}
SPU_HOT u128 spu_fma(u128 a, u128 b, u128 c)  { return spu__fma4(a, b, c, 0, 0); }
SPU_HOT u128 spu_fms(u128 a, u128 b, u128 c)  { return spu__fma4(a, b, c, 0, 1); }
SPU_HOT u128 spu_fnms(u128 a, u128 b, u128 c) { return spu__fma4(a, b, c, 1, 0); }
#else
SPU_HOT u128 spu_fma(u128 a, u128 b, u128 c)  { u128 r; for(int i=0;i<4;i++) r._f32[i]=spu__fmaf(a._f32[i], b._f32[i], c._f32[i]); SPU_XR_FIXM(spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(c) | spu__xr_mask(r), r, a, b, spu__fma_lane(x, y, c._u32[_i], 0, 0)); return r; }
SPU_HOT u128 spu_fms(u128 a, u128 b, u128 c)  { u128 r; for(int i=0;i<4;i++) r._f32[i]=spu__fmaf(a._f32[i], b._f32[i], -c._f32[i]); SPU_XR_FIXM(spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(c) | spu__xr_mask(r), r, a, b, spu__fma_lane(x, y, c._u32[_i], 0, 0x80000000u)); return r; }
SPU_HOT u128 spu_fnms(u128 a, u128 b, u128 c) { u128 r; for(int i=0;i<4;i++) r._f32[i]=spu__fmaf(a._f32[i], -b._f32[i], c._f32[i]); SPU_XR_FIXM(spu__xr_mask(a) | spu__xr_mask(b) | spu__xr_mask(c) | spu__xr_mask(r), r, a, b, spu__fma_lane(x, y, c._u32[_i], 0x80000000u, 0)); return r; }
#endif
/* patch 1079: forced inline; an exponent-255 operand lane is recomputed in spu__xr_fix (a twice = no result term) */
#if defined(__SSE2__)
#  define SPU__FC(r, a, b, ps, abs, sc) __m128 _A, _B; memcpy(&_A, &(a), 16); memcpy(&_B, &(b), 16); \
    if (abs) { const __m128 _s = _mm_castsi128_ps(_mm_set1_epi32((int)0x80000000u)); _A = _mm_andnot_ps(_s, _A); _B = _mm_andnot_ps(_s, _B); } \
    const __m128 _R = ps(_A, _B); memcpy(&(r), &_R, 16)
#else
#  define SPU__FC(r, a, b, ps, abs, sc) for (int i = 0; i < 4; i++) (r)._u32[i] = (sc) ? 0xFFFFFFFFu : 0
#endif
SPU_HOT u128 spu_fceq(u128 a, u128 b) { u128 r; SPU__FC(r, a, b, _mm_cmpeq_ps, 0, a._f32[i] == b._f32[i]); SPU_XR_RET(spu__xr_mask3(a, b, a), r, a, b, SPU_XR_FCEQ, 0); }
SPU_HOT u128 spu_fcgt(u128 a, u128 b) { u128 r; SPU__FC(r, a, b, _mm_cmpgt_ps, 0, a._f32[i] > b._f32[i]); SPU_XR_RET(spu__xr_mask3(a, b, a), r, a, b, SPU_XR_FCGT, 0); }

/* ---- SPU double-precision (2 doubles/reg; dword i = words 2i(high),2i+1(low)).
 * Reassemble via _u32 -- our u128 is host-LE, so a naive _f64[i] would SWAP the
 * two words. Semantics from RPCS3 SPUInterpreter (DFASM / DFMA / FESD / FRDS). ---- */
static inline double spu__dget(u128 r, int i) {
    uint64_t u = ((uint64_t)r._u32[i*2] << 32) | r._u32[i*2+1];
    double d; memcpy(&d, &u, sizeof d); return d;
}
static inline void spu__dset(u128* r, int i, double d) {
    uint64_t u; memcpy(&u, &d, sizeof u);
    r->_u32[i*2] = (uint32_t)(u >> 32); r->_u32[i*2+1] = (uint32_t)u;
}
static inline u128 spu_dfa(u128 a, u128 b) { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, spu__dget(a,i)+spu__dget(b,i)); return r; }
static inline u128 spu_dfs(u128 a, u128 b) { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, spu__dget(a,i)-spu__dget(b,i)); return r; }
static inline u128 spu_dfm(u128 a, u128 b) { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, spu__dget(a,i)*spu__dget(b,i)); return r; }
/* double FMA family: c = rt (accumulator, 3-register). */
static inline u128 spu_dfma(u128 a, u128 b, u128 t)  { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, spu__dget(a,i)*spu__dget(b,i)+spu__dget(t,i)); return r; }
static inline u128 spu_dfms(u128 a, u128 b, u128 t)  { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, spu__dget(a,i)*spu__dget(b,i)-spu__dget(t,i)); return r; }
static inline u128 spu_dfnms(u128 a, u128 b, u128 t) { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, spu__dget(t,i)-spu__dget(a,i)*spu__dget(b,i)); return r; }
static inline u128 spu_dfnma(u128 a, u128 b, u128 t) { u128 r; for(int i=0;i<2;i++) spu__dset(&r,i, -(spu__dget(a,i)*spu__dget(b,i)+spu__dget(t,i))); return r; }
/* double compares -> per-lane 64-bit mask (RPCS3 stubs these; sane impl here). */
static inline u128 spu_dfceq(u128 a, u128 b)  { u128 r; for(int i=0;i<2;i++){ uint64_t m=(spu__dget(a,i)==spu__dget(b,i))?~0ull:0ull; r._u32[i*2]=(uint32_t)(m>>32); r._u32[i*2+1]=(uint32_t)m; } return r; }
static inline u128 spu_dfcmeq(u128 a, u128 b) { u128 r; for(int i=0;i<2;i++){ double x=spu__dget(a,i),y=spu__dget(b,i); if(x<0)x=-x; if(y<0)y=-y; uint64_t m=(x==y)?~0ull:0ull; r._u32[i*2]=(uint32_t)(m>>32); r._u32[i*2+1]=(uint32_t)m; } return r; }
/* Singles occupy preferred words 0 and 2 when converting doubleword lanes. */
static inline u128 spu_fesd(u128 a) { u128 r; memset(&r,0,sizeof r); for(int i=0;i<2;i++) spu__dset(&r,i,(double)a._f32[i*2]); return r; }
static inline u128 spu_frds(u128 a) { u128 r; memset(&r,0,sizeof r); for(int i=0;i<2;i++) r._f32[i*2]=(float)spu__dget(a,i); return r; }
/* mpyhhu: high-16 x high-16 of each word, unsigned, full 32-bit product. */
#if defined(__SSE4_1__)
static inline u128 spu_mpyhhu(u128 a, u128 b){ return spu__iv(_mm_mullo_epi32(_mm_srli_epi32(spu__vi(a), 16), _mm_srli_epi32(spu__vi(b), 16))); }
#else
static inline u128 spu_mpyhhu(u128 a, u128 b){ u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)a._u16[2*i+1]*(uint32_t)b._u16[2*i+1]; return r; }
#endif
/* cgx: extended carry-generate, carry-in = low bit of old rt (RPCS3 CGX). */
static inline u128 spu_cgx(u128 a, u128 b, u128 t){ u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)(((uint64_t)(t._u32[i]&1u)+a._u32[i]+b._u32[i])>>32); return r; }

/* ---- remaining SPU ISA ops (RPCS3 SPUInterpreter: EQV/ABSDB/AVGB/MPYHHA/
 * MPYHHAU/DFCGT/DFCMGT/XORBI/DFTSV). Completes the lifter's opcode coverage. ---- */
static inline u128 spu_eqv(u128 a, u128 b)   { u128 r; for(int i=0;i<4;i++) r._u32[i]=~(a._u32[i]^b._u32[i]); return r; }
static inline u128 spu_xorbi(u128 a, int32_t imm){ u128 r; for(int i=0;i<16;i++) r._u8[i]=(uint8_t)(a._u8[i]^(uint8_t)imm); return r; }
/* KZ3 patch 1162 (after project-vekta patch 1002): SSE bodies for absdb/avgb (SSE2 ops, under the same __SSE4_1__ guard as spu__vi). Byte-wise, so the lane order inside the
 * u128 does not matter; SPU_SCALAR_HELPERS keeps the scalar loops (the reference the host test compares against). */
#if defined(__SSE4_1__) && !defined(SPU_SCALAR_HELPERS)
static inline u128 spu_absdb(u128 a, u128 b)  { const __m128i x = spu__vi(a), y = spu__vi(b); return spu__iv(_mm_or_si128(_mm_subs_epu8(x, y), _mm_subs_epu8(y, x))); }
static inline u128 spu_avgb(u128 a, u128 b)   { return spu__iv(_mm_avg_epu8(spu__vi(a), spu__vi(b))); }   /* (x + y + 1) >> 1, as the SPU */
#else
static inline u128 spu_absdb(u128 a, u128 b)  { u128 r; for(int i=0;i<16;i++){ uint8_t x=a._u8[i],y=b._u8[i]; r._u8[i]=(uint8_t)(x>y?x-y:y-x); } return r; }
static inline u128 spu_avgb(u128 a, u128 b)   { u128 r; for(int i=0;i<16;i++) r._u8[i]=(uint8_t)(((uint32_t)a._u8[i]+(uint32_t)b._u8[i]+1u)>>1); return r; }
#endif
/* mpyhha/mpyhhau: high-16 x high-16, ACCUMULATE into rt (3-register). */
#if defined(__SSE4_1__)
static inline u128 spu_mpyhha(u128 a, u128 b, u128 t)  { return spu__iv(_mm_add_epi32(spu__vi(t), _mm_madd_epi16(_mm_andnot_si128(_mm_set1_epi32(0xFFFF), spu__vi(a)), spu__vi(b)))); }
#else
static inline u128 spu_mpyhha(u128 a, u128 b, u128 t)  { u128 r; for(int i=0;i<4;i++) r._s32[i]=t._s32[i]+(int32_t)a._s16[2*i+1]*(int32_t)b._s16[2*i+1]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_mpyhhau(u128 a, u128 b, u128 t) { return spu__iv(_mm_add_epi32(spu__vi(t), _mm_mullo_epi32(_mm_srli_epi32(spu__vi(a), 16), _mm_srli_epi32(spu__vi(b), 16)))); }
#else
static inline u128 spu_mpyhhau(u128 a, u128 b, u128 t) { u128 r; for(int i=0;i<4;i++) r._u32[i]=t._u32[i]+(uint32_t)a._u16[2*i+1]*(uint32_t)b._u16[2*i+1]; return r; }
#endif
/* double compare greater (RPCS3 stubs these; sane impl) -> per-lane mask. */
static inline u128 spu_dfcgt(u128 a, u128 b)  { u128 r; for(int i=0;i<2;i++){ uint64_t m=(spu__dget(a,i)>spu__dget(b,i))?~0ull:0ull; r._u32[i*2]=(uint32_t)(m>>32); r._u32[i*2+1]=(uint32_t)m; } return r; }
static inline u128 spu_dfcmgt(u128 a, u128 b) { u128 r; for(int i=0;i<2;i++){ double x=spu__dget(a,i),y=spu__dget(b,i); if(x<0)x=-x; if(y<0)y=-y; uint64_t m=(x>y)?~0ull:0ull; r._u32[i*2]=(uint32_t)(m>>32); r._u32[i*2+1]=(uint32_t)m; } return r; }
/* dftsv: double test special value -- RPCS3 stubs (fatal); 0 = no special. */
static inline u128 spu_dftsv(u128 a, int32_t imm){ (void)a; (void)imm; u128 r; memset(&r,0,sizeof r); return r; }

/* ---- Phase 2: register-variable shifts/rotates ---- */
#if defined(__SSE4_1__)
#if defined(__AVX2__)
#include <immintrin.h>
#endif
/* KZ3 patch 1131 (spu round 110): shl/rot/rotm/rotma with a per-lane count, without the per-lane store and vector reload
 * (see spu_fi). x86 shifts by a count >= the lane width give 0 (logical) or the sign (arithmetic), which is the SPU
 * result for counts 32..63, so no compare is needed: AVX2 shifts each lane by its own count, SSE4.1 shifts the vector
 * by each lane's count and blends. Same values as the loops (spu__*_ref, tools/spu/test_r110_vec.sh). */
static inline __m128i spu__vsh32(__m128i a, __m128i s, int op) {   /* op 0 sll, 1 srl, 2 sra; s per lane 0..63 */
#if defined(__AVX2__)
    return op == 0 ? _mm_sllv_epi32(a, s) : op == 1 ? _mm_srlv_epi32(a, s) : _mm_srav_epi32(a, s);
#else
    const __m128i c0 = _mm_cvtsi32_si128(_mm_cvtsi128_si32(s)), c1 = _mm_cvtsi32_si128(_mm_extract_epi32(s, 1));
    const __m128i c2 = _mm_cvtsi32_si128(_mm_extract_epi32(s, 2)), c3 = _mm_cvtsi32_si128(_mm_extract_epi32(s, 3));
    __m128i r0, r1, r2, r3;
    if (op == 0) { r0 = _mm_sll_epi32(a, c0); r1 = _mm_sll_epi32(a, c1); r2 = _mm_sll_epi32(a, c2); r3 = _mm_sll_epi32(a, c3); }
    else if (op == 1) { r0 = _mm_srl_epi32(a, c0); r1 = _mm_srl_epi32(a, c1); r2 = _mm_srl_epi32(a, c2); r3 = _mm_srl_epi32(a, c3); }
    else { r0 = _mm_sra_epi32(a, c0); r1 = _mm_sra_epi32(a, c1); r2 = _mm_sra_epi32(a, c2); r3 = _mm_sra_epi32(a, c3); }
    return _mm_blend_epi16(_mm_blend_epi16(r0, r1, 0x0C), _mm_blend_epi16(r2, r3, 0xC0), 0xF0);
#endif
}
#define SPU__VSH_FN(name, body) static inline u128 name(u128 a, u128 b) { __m128i A, B, R; memcpy(&A, &a, 16); \
    memcpy(&B, &b, 16); body; u128 r; memcpy(&r, &R, 16); return r; }
#endif
static inline u128 spu__shl_ref(u128 a, u128 b)   { u128 r; for(int i=0;i<4;i++){ uint32_t sh=b._u32[i]&0x3F; r._u32[i]=(sh>31)?0:(a._u32[i]<<sh); } return r; }
static inline u128 spu_shlh(u128 a, u128 b)  { u128 r; for(int i=0;i<8;i++){ uint32_t sh=b._u16[i]&0x1F; r._u16[i]=(sh>15)?0:(uint16_t)(a._u16[i]<<sh); } return r; }
static inline u128 spu__rot_ref(u128 a, u128 b)   { u128 r; for(int i=0;i<4;i++){ uint32_t sh=b._u32[i]&31; r._u32[i]= sh ? ((a._u32[i]<<sh)|(a._u32[i]>>(32-sh))) : a._u32[i]; } return r; }
static inline u128 spu_roth(u128 a, u128 b)  { u128 r; for(int i=0;i<8;i++){ uint32_t sh=b._u16[i]&15; r._u16[i]= sh ? (uint16_t)((a._u16[i]<<sh)|(a._u16[i]>>(16-sh))) : a._u16[i]; } return r; }
static inline u128 spu_shlqbi(u128 a, u128 b){ int sh=b._u32[0]&7; if(!sh) return a;
    uint64_t hi=((uint64_t)a._u32[0]<<32)|a._u32[1], lo=((uint64_t)a._u32[2]<<32)|a._u32[3];
    uint64_t nhi=(hi<<sh)|(lo>>(64-sh)), nlo=(lo<<sh);
    u128 r; r._u32[0]=(uint32_t)(nhi>>32); r._u32[1]=(uint32_t)nhi; r._u32[2]=(uint32_t)(nlo>>32); r._u32[3]=(uint32_t)nlo; return r; }
static inline u128 spu_rotqbi(u128 a, u128 b){ int sh=b._u32[0]&7; if(!sh) return a;
    uint64_t hi=((uint64_t)a._u32[0]<<32)|a._u32[1], lo=((uint64_t)a._u32[2]<<32)|a._u32[3];
    uint64_t nhi=(hi<<sh)|(lo>>(64-sh)), nlo=(lo<<sh)|(hi>>(64-sh));
    u128 r; r._u32[0]=(uint32_t)(nhi>>32); r._u32[1]=(uint32_t)nhi; r._u32[2]=(uint32_t)(nlo>>32); r._u32[3]=(uint32_t)nlo; return r; }
static inline u128 spu_shlqby(u128 a, u128 b){ int sh=b._u32[0]&0x1F; u128 r=spu_zero(); if(sh>=16) return r; SPU_FASTPERM(spu__byteperm(a, sh, 0)); for(int i=0;i<16;i++){ int s=i+sh; if(s<16) r._u8[SPU_W(i)]=a._u8[SPU_W(s)]; } return r; }
static inline u128 spu_rotqby(u128 a, u128 b){ int sh=b._u32[0]&0x0F; u128 r; SPU_FASTPERM(spu__byteperm(a, sh, 1)); for(int i=0;i<16;i++) r._u8[SPU_W(i)]=a._u8[SPU_W((i+sh)&0x0F)]; return r; }
static inline u128 spu_shlqbybi(u128 a, u128 b){ int sh=(b._u32[0]>>3)&0x1F; u128 r=spu_zero(); if(sh>=16) return r; SPU_FASTPERM(spu__byteperm(a, sh, 0)); for(int i=0;i<16;i++){ int s=i+sh; if(s<16) r._u8[SPU_W(i)]=a._u8[SPU_W(s)]; } return r; }
static inline u128 spu_rotqbybi(u128 a, u128 b){ int sh=(b._u32[0]>>3)&0x0F; u128 r; SPU_FASTPERM(spu__byteperm(a, sh, 1)); for(int i=0;i<16;i++) r._u8[SPU_W(i)]=a._u8[SPU_W((i+sh)&0x0F)]; return r; }

/* ---- Phase 2: rotmahi ---- */
static inline u128 spu_rotmahi(u128 a, int i7) { u128 r; int sh=(0-i7)&0x1F; for(int i=0;i<8;i++) r._s16[i]=(sh>15)?(a._s16[i]>>15):(a._s16[i]>>sh); return r; }

/* ---- Phase 2: byte/half immediate compares ---- */
static inline u128 spu_ceqbi(u128 a, int32_t imm)  { u128 r; uint8_t v=(uint8_t)imm; for(int i=0;i<16;i++) r._u8[i]=(a._u8[i]==v)?0xFFu:0; return r; }
static inline u128 spu_ceqhi(u128 a, int32_t imm)  { u128 r; int16_t v=(int16_t)imm; for(int i=0;i<8;i++) r._u16[i]=(a._s16[i]==v)?0xFFFFu:0; return r; }
static inline u128 spu_clgtbi(u128 a, int32_t imm) { u128 r; uint8_t v=(uint8_t)imm; for(int i=0;i<16;i++) r._u8[i]=(a._u8[i]>v)?0xFFu:0; return r; }
static inline u128 spu_clgthi(u128 a, int32_t imm) { u128 r; uint16_t v=(uint16_t)imm; for(int i=0;i<8;i++) r._u16[i]=(a._u16[i]>v)?0xFFFFu:0; return r; }
static inline u128 spu_cgthi(u128 a, int32_t imm)  { u128 r; int16_t v=(int16_t)imm; for(int i=0;i<8;i++) r._u16[i]=(a._s16[i]>v)?0xFFFFu:0; return r; }
static inline u128 spu_cgtbi(u128 a, int32_t imm)  { u128 r; int8_t v=(int8_t)imm; for(int i=0;i<16;i++) r._u8[i]=(a._s8[i]>v)?0xFFu:0; return r; }

/* ---- Phase 2: misc one-offs ---- */
static inline u128 spu_fscrrd(u128 a) { (void)a; return spu_zero(); }
#if defined(__SSE4_1__)
static inline u128 spu_gb(u128 a) {   /* patch 1132: movemask; SPU word i (host word i) -> bit 3-i */
    const __m128i x = _mm_shuffle_epi32(_mm_slli_epi32(spu__vi(a), 31), _MM_SHUFFLE(0, 1, 2, 3));
    return spu__iv(_mm_cvtsi32_si128(_mm_movemask_ps(_mm_castsi128_ps(x))));
}
#else
static inline u128 spu_gb(u128 a) {
    uint32_t v = ((a._u32[0]&1)<<3)|((a._u32[1]&1)<<2)|((a._u32[2]&1)<<1)|(a._u32[3]&1);
    u128 r = spu_zero(); r._u32[0]=v; return r;
}
#endif
#if defined(__SSE4_1__)
static inline u128 spu_gbh(u128 a) {   /* patch 1132: SPU halfword H = host _u16[H^1] -> bit 7-H */
    const __m128i p = _mm_packs_epi16(_mm_slli_epi16(spu__vi(a), 15), _mm_setzero_si128());
    const __m128i x = _mm_shuffle_epi8(p, _mm_setr_epi8(6,7,4,5, 2,3,0,1, -128,-128,-128,-128, -128,-128,-128,-128));
    return spu__iv(_mm_cvtsi32_si128(_mm_movemask_epi8(x)));
}
#else
static inline u128 spu_gbh(u128 a) {
    /* gather LSB of each SPU halfword H into bit (7-H). SPU halfword H maps to
     * our _u16[H^1] (the within-word halfword swap of the value layout). */
    uint32_t v=0; for(int i=0;i<8;i++) v |= ((uint32_t)(a._u16[i^1]&1) << (7-i));
    u128 r = spu_zero(); r._u32[0]=v; return r;
}
#endif
/* gather LSB of each SPU byte i into bit (15-i); exact inverse of spu_fsmb.
 * SPU byte i lives at our _u8[SPU_W(i)] (byte-reversed within each word). */
#if defined(__SSE4_1__)
static inline u128 spu_gbb(u128 a) {   /* patch 1132: SPU byte i = host byte SPU_W(i) -> bit 15-i */
    const __m128i x = _mm_shuffle_epi8(_mm_slli_epi16(spu__vi(a), 7), _mm_setr_epi8(12,13,14,15, 8,9,10,11, 4,5,6,7, 0,1,2,3));
    return spu__iv(_mm_cvtsi32_si128(_mm_movemask_epi8(x)));
}
#else
static inline u128 spu_gbb(u128 a) {
    uint32_t v=0; for(int i=0;i<16;i++) v |= ((uint32_t)(a._u8[SPU_W(i)]&1) << (15-i));
    u128 r = spu_zero(); r._u32[0]=v; return r;
}
#endif
static inline u128 spu_cg(u128 a, u128 b)   { u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)(((uint64_t)a._u32[i]+(uint64_t)b._u32[i])>>32); return r; }
/* sumb: sum the 4 bytes of each word. Per CBEA, RT halfword 2i (the HIGH half of
 * word i) = sum of RB's 4 bytes of word i; halfword 2i+1 (LOW half) = sum of RA's
 * 4 bytes of word i. Computed on word VALUES so byte order is irrelevant. */
static inline u128 spu_sumb(u128 a, u128 b) {
    u128 r;
    for(int i=0;i<4;i++) {
        uint32_t wa=a._u32[i], wb=b._u32[i];
        uint32_t sa=((wa>>24)&0xFF)+((wa>>16)&0xFF)+((wa>>8)&0xFF)+(wa&0xFF);
        uint32_t sb=((wb>>24)&0xFF)+((wb>>16)&0xFF)+((wb>>8)&0xFF)+(wb&0xFF);
        r._u32[i]=(sb<<16)|sa;
    }
    return r;
}
/* Borrow generate: carry-out of (b + ~a + 1) == (b >= a unsigned ? 1 : 0).
 * The subtract-side sibling of cg; pairs with sf/sfx for extended subtraction. */
static inline u128 spu_bg(u128 a, u128 b)   { u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)(((uint64_t)b._u32[i]+(uint64_t)(~a._u32[i])+1u)>>32); return r; }
static inline u128 spu_addx(u128 a, u128 b, u128 t) { u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]+b._u32[i]+(t._u32[i]&1); return r; }
/* LE host: high half of word i = _s16[2i+1], low half = _s16[2i]. */
#if defined(__SSE4_1__)
static inline u128 spu_mpyh(u128 a, u128 b) { return spu__iv(_mm_slli_epi32(_mm_madd_epi16(spu__vi(a), _mm_slli_epi32(spu__vi(b), 16)), 16)); }   /* a.hi*b.lo (a.lo*0) */
#else
static inline u128 spu_mpyh(u128 a, u128 b) { u128 r; for(int i=0;i<4;i++) r._s32[i]=((int32_t)a._s16[2*i+1] * (int32_t)b._s16[2*i]) << 16; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_mpyhh(u128 a, u128 b){ return spu__iv(_mm_madd_epi16(_mm_andnot_si128(_mm_set1_epi32(0xFFFF), spu__vi(a)), spu__vi(b))); }
#else
static inline u128 spu_mpyhh(u128 a, u128 b){ u128 r; for(int i=0;i<4;i++) r._s32[i]=(int32_t)a._s16[2*i+1] * (int32_t)b._s16[2*i+1]; return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_mpys(u128 a, u128 b) { return spu__iv(_mm_srai_epi32(_mm_madd_epi16(_mm_and_si128(spu__vi(a), _mm_set1_epi32(0xFFFF)), spu__vi(b)), 16)); }   /* |p| <= 2^30: p>>16 fits int16 */
#else
static inline u128 spu_mpys(u128 a, u128 b) { u128 r; for(int i=0;i<4;i++){ int32_t p=(int32_t)a._s16[2*i]*(int32_t)b._s16[2*i]; r._s32[i]=(int16_t)(p>>16); } return r; }
#endif
#if defined(__SSE4_1__)
static inline u128 spu_mpyui(u128 a, int32_t imm) { return spu__iv(_mm_mullo_epi32(_mm_and_si128(spu__vi(a), _mm_set1_epi32(0xFFFF)), _mm_set1_epi32((int)(uint16_t)imm))); }
#else
static inline u128 spu_mpyui(u128 a, int32_t imm) { u128 r; for(int i=0;i<4;i++) r._u32[i]=(uint32_t)a._u16[2*i]*(uint32_t)(uint16_t)imm; return r; }
#endif
SPU_HOT u128 spu_fcmeq(u128 a, u128 b) { u128 r; SPU__FC(r, a, b, _mm_cmpeq_ps, 1, fabsf(a._f32[i]) == fabsf(b._f32[i])); SPU_XR_RET(spu__xr_mask3(a, b, a), r, a, b, SPU_XR_FCMEQ, 0); }   /* patch 1079 */
SPU_HOT u128 spu_fcmgt(u128 a, u128 b) { u128 r; SPU__FC(r, a, b, _mm_cmpgt_ps, 1, fabsf(a._f32[i]) > fabsf(b._f32[i])); SPU_XR_RET(spu__xr_mask3(a, b, a), r, a, b, SPU_XR_FCMGT, 0); }   /* patch 1079 */
static const uint32_t spu_frest_fraction_lut[32] = {
    0x7FFBE0, 0x7F87A6, 0x70EF72, 0x708B40, 0x638B12, 0x633AEA, 0x5792C4, 0x574AA0,
    0x4CCA7E, 0x4C9262, 0x430A44, 0x42D62A, 0x3A2E12, 0x39FDFA, 0x3215E4, 0x31F1D2,
    0x2AA9BE, 0x2A85AC, 0x23D59A, 0x23BD8E, 0x1D8576, 0x1D8576, 0x17AD5A, 0x17AD5A,
    0x124543, 0x124543, 0x0D392D, 0x0D392D, 0x08851A, 0x08851A, 0x041D07, 0x041D07
};

static const uint32_t spu_frsqest_fraction_lut[64] = {
    0x350160, 0x34E954, 0x2F993D, 0x2F993D, 0x2AA523, 0x2AA523, 0x26190D, 0x26190D,
    0x21E4F9, 0x21E4F9, 0x1E00E9, 0x1E00E9, 0x1A5CD9, 0x1A5CD9, 0x16F8CB, 0x16F8CB,
    0x13CCC0, 0x13CCC0, 0x10CCB3, 0x10CCB3, 0x0E00AA, 0x0E00AA, 0x0B58A1, 0x0B58A1,
    0x08D498, 0x08D498, 0x067491, 0x067491, 0x043089, 0x043089, 0x020C83, 0x020C83,
    0x7FFDF4, 0x7FD1DE, 0x7859C8, 0x783DBA, 0x71559C, 0x71559C, 0x6AE57C, 0x6AE57C,
    0x64F561, 0x64F561, 0x5F7149, 0x5F7149, 0x5A4D33, 0x5A4D33, 0x55811F, 0x55811F,
    0x51050F, 0x51050F, 0x4CC8FE, 0x4CC8FE, 0x48D0F0, 0x48D0F0, 0x4510E4, 0x4510E4,
    0x4180D7, 0x4180D7, 0x3E24CC, 0x3E24CC, 0x3AF4C3, 0x3AF4C3, 0x37E8BA, 0x37E8BA
};

static inline u128 spu__frsqest_ref(u128 a) {   /* KZ3 patch 1131: was spu_frsqest */
    u128 r;
    for (int i = 0; i < 4; i++) {
        uint32_t bits = a._u32[i];
        uint32_t exp  = (bits >> 23) & 0xFFu;
        uint32_t frac_idx = (bits >> 18) & 0x3Fu;
        uint32_t rexp = (exp == 0u) ? 0xFFu : (190u - (exp + 1u) / 2u);
        uint32_t fraction = spu_frsqest_fraction_lut[frac_idx];
        uint32_t out = (rexp << 23) | (fraction & 0x7FFFFFu);
        memcpy(&r._f32[i], &out, sizeof out);
    }
    return r;
}
/* frest: reciprocal estimate (refined by the following spu_fi Newton step).
 * Full-precision 1/x is exact after fi and >= HW-estimate accuracy. */
static inline u128 spu__frest_ref(u128 a) {   /* KZ3 patch 1131: was spu_frest */
    u128 r;
    for (int i = 0; i < 4; i++) {
        uint32_t bits = a._u32[i];
        uint32_t sign = bits & 0x80000000u;
        uint32_t exp  = (bits >> 23) & 0xFFu;
        uint32_t frac_idx = (bits >> 18) & 0x1Fu;
        uint32_t out;
        if (exp == 0u) {
            /* zero or denormal operand: ISA p.215 "1/0 is defined to give the
             * maximum SPU single-precision extended-range fp number", sign of
             * the (zero) input preserved. Same bucket for true denormals
             * (their biased exponent field is also 0). */
            out = sign | 0x7FFFFFFFu;
        } else {
            /* result biased exponent = 253 - input biased exponent (253 =
             * 2*127-1, i.e. reciprocal negates the unbiased exponent),
             * clamped to 0 on underflow (ISA p.215 "Big: if |x|>=2^126,
             * 1/x underflows to zero"). Verified bit-exact against RPCS3's
             * raw 256-entry spu_frest_exponent_lut for all 256 inputs. */
            uint32_t rexp = (exp >= 253u) ? 0u : (253u - exp);
            uint32_t fraction = spu_frest_fraction_lut[frac_idx];
            out = sign | (rexp << 23) | (fraction & 0x7FFFFFu);
        }
        memcpy(&r._f32[i], &out, sizeof out);
    }
    return r;
}

/* KZ3 patch 1131 (spu round 110): frest/frsqest without the per-lane store and vector reload (see spu_fi): exponent
 * arithmetic on four lanes, the table entries fetched by index into a vector (no memory round trip of the result).
 * Same values as the loops (spu__frest_ref / spu__frsqest_ref, tools/spu/test_r110_vec.sh: all 2^32 inputs). */
#if defined(__SSE4_1__)
SPU_HOT u128 spu_frsqest(u128 a) {
    __m128i A; memcpy(&A, &a, 16);
    const __m128i e = _mm_and_si128(_mm_srli_epi32(A, 23), _mm_set1_epi32(0xFF));
    __m128i re = _mm_sub_epi32(_mm_set1_epi32(190), _mm_srli_epi32(_mm_add_epi32(e, _mm_set1_epi32(1)), 1));
    re = _mm_blendv_epi8(re, _mm_set1_epi32(0xFF), _mm_cmpeq_epi32(e, _mm_setzero_si128()));
    const __m128i fr = _mm_setr_epi32((int)spu_frsqest_fraction_lut[((uint32_t)_mm_cvtsi128_si32(A) >> 18) & 0x3F],
                                      (int)spu_frsqest_fraction_lut[((uint32_t)_mm_extract_epi32(A, 1) >> 18) & 0x3F],
                                      (int)spu_frsqest_fraction_lut[((uint32_t)_mm_extract_epi32(A, 2) >> 18) & 0x3F],
                                      (int)spu_frsqest_fraction_lut[((uint32_t)_mm_extract_epi32(A, 3) >> 18) & 0x3F]);
    const __m128i R = _mm_or_si128(_mm_slli_epi32(re, 23), _mm_and_si128(fr, _mm_set1_epi32(0x7FFFFF)));
    u128 r; memcpy(&r, &R, 16); return r;
}
SPU_HOT u128 spu_frest(u128 a) {
    __m128i A; memcpy(&A, &a, 16);
    const __m128i sg = _mm_and_si128(A, _mm_set1_epi32((int)0x80000000u));
    const __m128i e = _mm_and_si128(_mm_srli_epi32(A, 23), _mm_set1_epi32(0xFF));
    const __m128i re = _mm_max_epi32(_mm_sub_epi32(_mm_set1_epi32(253), e), _mm_setzero_si128());   /* e >= 253 -> 0 */
    const __m128i fr = _mm_setr_epi32((int)spu_frest_fraction_lut[((uint32_t)_mm_cvtsi128_si32(A) >> 18) & 0x1F],
                                      (int)spu_frest_fraction_lut[((uint32_t)_mm_extract_epi32(A, 1) >> 18) & 0x1F],
                                      (int)spu_frest_fraction_lut[((uint32_t)_mm_extract_epi32(A, 2) >> 18) & 0x1F],
                                      (int)spu_frest_fraction_lut[((uint32_t)_mm_extract_epi32(A, 3) >> 18) & 0x1F]);
    __m128i R = _mm_or_si128(sg, _mm_or_si128(_mm_slli_epi32(re, 23), _mm_and_si128(fr, _mm_set1_epi32(0x7FFFFF))));
    R = _mm_blendv_epi8(R, _mm_or_si128(sg, _mm_set1_epi32(0x7FFFFFFF)), _mm_cmpeq_epi32(e, _mm_setzero_si128()));
    u128 r; memcpy(&r, &R, 16); return r;
}
#else
static inline u128 spu_frsqest(u128 a) { return spu__frsqest_ref(a); }
static inline u128 spu_frest(u128 a) { return spu__frest_ref(a); }
#endif

/* ---- Phase 3: sign extension ----
 * LE host: low sub-lane = _u8[2i] / _s16[2i] / _s32[2i] (the byte/half/word
 * at the *lower* storage address). Same caveat as the mpy family. */
static inline u128 spu_xsbh(u128 a) { u128 r; for(int i=0;i<8;i++) r._s16[i] = (int8_t)a._u8[2*i]; return r; }
static inline u128 spu_xshw(u128 a) { u128 r; for(int i=0;i<4;i++) r._s32[i] = (int16_t)a._s16[2*i]; return r; }
/* xswd: rt.doubleword[d] = sign_extend_64(ra.word[2d+1]) -- the ODD word of
 * each doubleword, because that is the low half in big-endian order.
 *
 * This read the EVEN words (2d) and wrote the result through _s64, which is a
 * host little-endian lane: writing it puts the value in _u32[2d] (SPU word 2d,
 * the HIGH half) and the sign fill in _u32[2d+1]. Both halves were therefore
 * wrong, and the common case -- a small positive value -- came out as ZERO.
 *
 * You Don't Know Jack's FMOD mixer hit exactly that: a compiler-generated
 * 64-bit multiply helper received `1 * 0` instead of `1 * 16`, so the mixer's
 * block count was zero and it stopped on its own assert. Unlike its siblings
 * xsbh/xshw, whose source and destination swaps cancel, nothing cancels here.
 * Write the two words explicitly. */
static inline u128 spu_xswd(u128 a) {
    u128 r;
    for (int d = 0; d < 2; d++) {
        int32_t v = (int32_t)a._u32[2*d + 1];
        r._u32[2*d]     = (uint32_t)(v >> 31);   /* sign fill (high word) */
        r._u32[2*d + 1] = (uint32_t)v;           /* value      (low word) */
    }
    return r;
}

/* ---- Phase 3: OR across ---- */
static inline u128 spu_orx(u128 a) {
    u128 r = spu_zero();
    r._u32[0] = a._u32[0] | a._u32[1] | a._u32[2] | a._u32[3];
    return r;
}

/* ---- Phase 3: form-select mask from bits ---- */
#if defined(__SSE4_1__)
static inline u128 spu_fsm(u128 a) {   /* patch 1132: host word i <- bit 3-i */
    const __m128i m = _mm_setr_epi32(8, 4, 2, 1);
    return spu__iv(_mm_cmpeq_epi32(_mm_and_si128(_mm_set1_epi32((int)(a._u32[0] & 0xF)), m), m));
}
#else
static inline u128 spu_fsm(u128 a) {
    u128 r; uint32_t v = a._u32[0] & 0xF;
    for(int i=0;i<4;i++) r._u32[i] = ((v>>(3-i))&1) ? 0xFFFFFFFFu : 0;
    return r;
}
#endif
/* fsmh: per-halfword mask from 8 bits. SPU halfword H <- bit (7-H); store at
 * our _u16[H^1] (within-word halfword swap of the value layout). Per-halfword
 * both bytes are identical so byte order within a halfword is irrelevant, but
 * the halfword ORDER within each word must be swapped. */
#if defined(__SSE4_1__)
static inline u128 spu_fsmh(u128 a) {   /* patch 1132: host _u16[j] <- bit 7-(j^1) */
    const __m128i m = _mm_setr_epi16(64, 128, 16, 32, 4, 8, 1, 2);
    return spu__iv(_mm_cmpeq_epi16(_mm_and_si128(_mm_set1_epi16((short)(a._u32[0] & 0xFF)), m), m));
}
#else
static inline u128 spu_fsmh(u128 a) {
    u128 r; uint32_t v = a._u32[0] & 0xFF;
    for(int i=0;i<8;i++) r._u16[i^1] = ((v>>(7-i))&1) ? 0xFFFFu : 0;
    return r;
}
#endif
/* fsmb/fsmbi: per-byte mask from 16 bits. SPU byte position P <- bit (15-P);
 * store at our _u8[SPU_W(P)] (byte-reversed within each word). A bit set at SPU
 * byte P must land at our _u8[SPU_W(P)] so that downstream word arithmetic (e.g.
 * andbi(fsmbi(0x101),-128) building a +0x80 EA offset in the low byte of words
 * 1,3) places the value in the correct byte lane. Raw _u8[P] would put 0x80 in
 * the high byte (bit 31) instead -> wrong DMA EA. */
/* KZ3 patch 1097 (spu round 72): the 16-bit mask expands one nibble per SPU word (host _u32[k] is SPU word k's
 * value, SPU byte 4k its top byte), so each word is a 16-entry table entry; with the lifter's constant immediate the
 * whole vector folds to a constant (the byte loop above was not unrolled by GCC -O2: 3.4 % of the audio job's
 * samples in spu round 71). Same bytes as the loop (tools/spu/test_spu_cg72.sh checks all 65536 masks). */
static const uint32_t spu__fsmb_nib[16] = {
    0x00000000u, 0x000000FFu, 0x0000FF00u, 0x0000FFFFu, 0x00FF0000u, 0x00FF00FFu, 0x00FFFF00u, 0x00FFFFFFu,
    0xFF000000u, 0xFF0000FFu, 0xFF00FF00u, 0xFF00FFFFu, 0xFFFF0000u, 0xFFFF00FFu, 0xFFFFFF00u, 0xFFFFFFFFu};
static inline u128 spu__fsmb16(uint32_t v) {
    u128 r;
    r._u32[0] = spu__fsmb_nib[(v >> 12) & 0xF]; r._u32[1] = spu__fsmb_nib[(v >> 8) & 0xF];
    r._u32[2] = spu__fsmb_nib[(v >> 4) & 0xF];  r._u32[3] = spu__fsmb_nib[v & 0xF];
    return r;
}
static inline u128 spu_fsmb(u128 a) { return spu__fsmb16(a._u32[0] & 0xFFFF); }
static inline u128 spu_fsmbi(int32_t imm) { return spu__fsmb16((uint32_t)imm & 0xFFFF); }

/* ---- Phase 3: constant generators (insertion shuffle patterns) ---- */
/* Generate-controls (cbd/chd/cwd/cdd) — insertion selectors for the (now
 * SPU-byte-correct) shufb. Each builds a control in TRUE SPU byte order: the
 * base selects b's SPU byte t at result SPU byte t (selector 0x10+t), and the
 * insert positions select a's preferred scalar bytes -- SPU byte 3 for a byte
 * (selector 0x03), SPU bytes 2,3 for a halfword (0x02,0x03), SPU bytes 0..3 for
 * a word, 0..7 for a doubleword. Every store is mapped through SPU_W to land at
 * the right host index. Verified to compose correctly with the fixed shufb for
 * both cbd-generated and immediate/LS-constant controls. */
/* KZ3 patch 1097 (spu round 72): the controls as tables (16 cbd, 8 chd, 4 cwd, 2 cdd entries) instead of a 16-byte
 * loop per call: spu_cwd_pos was 4.5 % of the audio job's samples (spu rounds 70-71). Word j of the base control is
 * SPU bytes 4j..4j+3 = selectors 0x10+4j..0x13+4j; the insert replaces SPU byte p (cbd: 0x03), halfword p (chd:
 * 0x0203), word p (cwd: 0x00010203) or doubleword p (cdd: 0x00010203 0x04050607). Same bytes as the old loops
 * (tools/spu/test_spu_cg72.sh, every position). */
#define SPU__CGW(j) ((uint32_t)(0x10u + 4u * (j)) << 24 | (uint32_t)(0x11u + 4u * (j)) << 16 | \
                     (uint32_t)(0x12u + 4u * (j)) << 8 | (uint32_t)(0x13u + 4u * (j)))
/* word j of a control with SPU byte p (in word j) replaced by v */
#define SPU__CGB(j, p, v) (((p) >> 2) != (j) ? SPU__CGW(j) : \
    ((SPU__CGW(j) & ~(0xFFu << (8 * (3 - ((p) & 3))))) | ((uint32_t)(v) << (8 * (3 - ((p) & 3))))))
#define SPU__CBD(p) {{SPU__CGB(0, p, 3), SPU__CGB(1, p, 3), SPU__CGB(2, p, 3), SPU__CGB(3, p, 3)}}
#define SPU__CGH(j, p) (((p) >> 2) != (j) ? SPU__CGW(j) : \
    ((p) & 2 ? ((SPU__CGW(j) & 0xFFFF0000u) | 0x0203u) : ((SPU__CGW(j) & 0x0000FFFFu) | 0x02030000u)))
#define SPU__CHD(p) {{SPU__CGH(0, p), SPU__CGH(1, p), SPU__CGH(2, p), SPU__CGH(3, p)}}
#define SPU__CWD(w) {{(w) == 0 ? 0x00010203u : SPU__CGW(0), (w) == 1 ? 0x00010203u : SPU__CGW(1), \
                      (w) == 2 ? 0x00010203u : SPU__CGW(2), (w) == 3 ? 0x00010203u : SPU__CGW(3)}}
typedef struct { uint32_t w[4]; } spu__cgtab;
static const spu__cgtab spu__cbd_tab[16] __attribute__((aligned(16))) = {
    SPU__CBD(0), SPU__CBD(1), SPU__CBD(2), SPU__CBD(3), SPU__CBD(4), SPU__CBD(5), SPU__CBD(6), SPU__CBD(7),
    SPU__CBD(8), SPU__CBD(9), SPU__CBD(10), SPU__CBD(11), SPU__CBD(12), SPU__CBD(13), SPU__CBD(14), SPU__CBD(15)};
static const spu__cgtab spu__chd_tab[8] __attribute__((aligned(16))) = {
    SPU__CHD(0), SPU__CHD(2), SPU__CHD(4), SPU__CHD(6), SPU__CHD(8), SPU__CHD(10), SPU__CHD(12), SPU__CHD(14)};
static const spu__cgtab spu__cwd_tab[4] __attribute__((aligned(16))) = {SPU__CWD(0), SPU__CWD(1), SPU__CWD(2), SPU__CWD(3)};
static const spu__cgtab spu__cdd_tab[2] __attribute__((aligned(16))) = {
    {{0x00010203u, 0x04050607u, SPU__CGW(2), SPU__CGW(3)}}, {{SPU__CGW(0), SPU__CGW(1), 0x00010203u, 0x04050607u}}};
static inline u128 spu__cgload(const spu__cgtab* t) { u128 r; memcpy(&r, t, 16); return r; }
static inline u128 spu_cbd_pos(int pos) { return spu__cgload(&spu__cbd_tab[pos & 0xF]); }
static inline u128 spu_chd_pos(int pos) { return spu__cgload(&spu__chd_tab[(pos & 0xF) >> 1]); }
static inline u128 spu_cwd_pos(int pos) { return spu__cgload(&spu__cwd_tab[(pos & 0xF) >> 2]); }
static inline u128 spu_cdd_pos(int pos) { return spu__cgload(&spu__cdd_tab[(pos & 0xF) >> 3]); }
static inline u128 spu_cbd(u128 a, int i7){ return spu_cbd_pos((int)a._u32[0]+i7); }
static inline u128 spu_chd(u128 a, int i7){ return spu_chd_pos((int)a._u32[0]+i7); }
static inline u128 spu_cwd(u128 a, int i7){ return spu_cwd_pos((int)a._u32[0]+i7); }
static inline u128 spu_cdd(u128 a, int i7){ return spu_cdd_pos((int)a._u32[0]+i7); }
static inline u128 spu_cbx(u128 a, u128 b){ return spu_cbd_pos((int)(a._u32[0]+b._u32[0])); }
static inline u128 spu_chx(u128 a, u128 b){ return spu_chd_pos((int)(a._u32[0]+b._u32[0])); }
static inline u128 spu_cwx(u128 a, u128 b){ return spu_cwd_pos((int)(a._u32[0]+b._u32[0])); }
static inline u128 spu_cdx(u128 a, u128 b){ return spu_cdd_pos((int)(a._u32[0]+b._u32[0])); }

/* ---- Phase 3: rotate-and-mask family ---- */
static inline u128 spu__rotm_ref(u128 a, u128 b)   { u128 r; for(int i=0;i<4;i++){ uint32_t sh=(0-b._u32[i])&0x3F; r._u32[i]=(sh>31)?0:(a._u32[i]>>sh); } return r; }
static inline u128 spu__rotma_ref(u128 a, u128 b)  { u128 r; for(int i=0;i<4;i++){ uint32_t sh=(0-b._u32[i])&0x3F; r._s32[i]=(sh>31)?(a._s32[i]>>31):(a._s32[i]>>sh); } return r; }
#if defined(__SSE4_1__)   /* KZ3 patch 1131 */
SPU__VSH_FN(spu_shl, R = spu__vsh32(A, _mm_and_si128(B, _mm_set1_epi32(0x3F)), 0))
SPU__VSH_FN(spu_rot, const __m128i s = _mm_and_si128(B, _mm_set1_epi32(31));
            R = _mm_or_si128(spu__vsh32(A, s, 0), spu__vsh32(A, _mm_sub_epi32(_mm_set1_epi32(32), s), 1)))
SPU__VSH_FN(spu_rotm, R = spu__vsh32(A, _mm_and_si128(_mm_sub_epi32(_mm_setzero_si128(), B), _mm_set1_epi32(0x3F)), 1))
SPU__VSH_FN(spu_rotma, R = spu__vsh32(A, _mm_and_si128(_mm_sub_epi32(_mm_setzero_si128(), B), _mm_set1_epi32(0x3F)), 2))
#else
static inline u128 spu_shl(u128 a, u128 b) { return spu__shl_ref(a, b); }
static inline u128 spu_rot(u128 a, u128 b) { return spu__rot_ref(a, b); }
static inline u128 spu_rotm(u128 a, u128 b) { return spu__rotm_ref(a, b); }
static inline u128 spu_rotma(u128 a, u128 b) { return spu__rotma_ref(a, b); }
#endif
static inline u128 spu_rothm(u128 a, u128 b)  { u128 r; for(int i=0;i<8;i++){ uint32_t sh=(0-b._u16[i])&0x1F; r._u16[i]=(sh>15)?0:(uint16_t)(a._u16[i]>>sh); } return r; }
static inline u128 spu_rothma(u128 a, u128 b) { u128 r; for(int i=0;i<8;i++){ uint32_t sh=(0-b._u16[i])&0x1F; r._s16[i]=(sh>15)?(a._s16[i]>>15):(a._s16[i]>>sh); } return r; }
static inline u128 spu_rothmi(u128 a, int i7) { u128 r; int sh=(0-i7)&0x1F; for(int i=0;i<8;i++) r._u16[i]=(sh>15)?0:(uint16_t)(a._u16[i]>>sh); return r; }
static inline u128 spu_rotqmbi(u128 a, u128 b)   { int sh=(0-(int)b._u32[0])&7; if(!sh) return a;
    uint64_t hi=((uint64_t)a._u32[0]<<32)|a._u32[1], lo=((uint64_t)a._u32[2]<<32)|a._u32[3];
    uint64_t nlo=(lo>>sh)|(hi<<(64-sh)), nhi=(hi>>sh);
    u128 r; r._u32[0]=(uint32_t)(nhi>>32); r._u32[1]=(uint32_t)nhi; r._u32[2]=(uint32_t)(nlo>>32); r._u32[3]=(uint32_t)nlo; return r; }
static inline u128 spu_rotqmby(u128 a, u128 b)   { int sh=(0-(int)b._u32[0])&0x1F; u128 r=spu_zero(); if(sh>=16) return r; SPU_FASTPERM(spu__byteperm(a, -sh, 0)); for(int i=0;i<16;i++){ int s=i-sh; if(s>=0) r._u8[SPU_W(i)]=a._u8[SPU_W(s)]; } return r; }
static inline u128 spu_rotqmbybi(u128 a, u128 b) { int sh=(0-((int)b._u32[0]>>3))&0x1F; u128 r=spu_zero(); if(sh>=16) return r; SPU_FASTPERM(spu__byteperm(a, -sh, 0)); for(int i=0;i<16;i++){ int s=i-sh; if(s>=0) r._u8[SPU_W(i)]=a._u8[SPU_W(s)]; } return r; }
static inline u128 spu_rotqmbii(u128 a, int i7)  { int sh=(0-i7)&7; if(!sh) return a;
    uint64_t hi=((uint64_t)a._u32[0]<<32)|a._u32[1], lo=((uint64_t)a._u32[2]<<32)|a._u32[3];
    uint64_t nlo=(lo>>sh)|(hi<<(64-sh)), nhi=(hi>>sh);
    u128 r; r._u32[0]=(uint32_t)(nhi>>32); r._u32[1]=(uint32_t)nhi; r._u32[2]=(uint32_t)(nlo>>32); r._u32[3]=(uint32_t)nlo; return r; }
static inline u128 spu_rotqmbyi(u128 a, int i7)  { int sh=(0-i7)&0x1F; u128 r=spu_zero(); if(sh>=16) return r; SPU_FASTPERM(spu__byteperm(a, -sh, 0)); for(int i=0;i<16;i++){ int s=i-sh; if(s>=0) r._u8[SPU_W(i)]=a._u8[SPU_W(s)]; } return r; }

/* ---- Phase 3: halfword/byte immediate logic ---- */
static inline u128 spu_andhi(u128 a, int32_t imm) { u128 r; uint16_t v=(uint16_t)imm; for(int i=0;i<8;i++) r._u16[i]=a._u16[i]&v; return r; }
static inline u128 spu_andbi(u128 a, int32_t imm) { u128 r; uint8_t  v=(uint8_t)imm;  for(int i=0;i<16;i++) r._u8[i]=a._u8[i]&v;   return r; }
static inline u128 spu_orhi(u128 a, int32_t imm)  { u128 r; uint16_t v=(uint16_t)imm; for(int i=0;i<8;i++) r._u16[i]=a._u16[i]|v; return r; }
static inline u128 spu_orbi(u128 a, int32_t imm)  { u128 r; uint8_t  v=(uint8_t)imm;  for(int i=0;i<16;i++) r._u8[i]=a._u8[i]|v;   return r; }
static inline u128 spu_xorhi(u128 a, int32_t imm) { u128 r; uint16_t v=(uint16_t)imm; for(int i=0;i<8;i++) r._u16[i]=a._u16[i]^v; return r; }

/* ---- Phase 3: borrow-generate extended ---- */
static inline u128 spu_bgx(u128 a, u128 b, u128 t) {
    u128 r;
    for(int i=0;i<4;i++) {
        uint64_t s = (uint64_t)b._u32[i] + (uint64_t)(~a._u32[i]) + (uint64_t)(t._u32[i]&1);
        r._u32[i] = (uint32_t)(s >> 32);
    }
    return r;
}

/* ---- Phase 3: mfspr stub ---- */
static inline u128 spu_mfspr(u128 a) { (void)a; return spu_zero(); }

/* ---- immediate loaders ---- */
static inline u128 spu_il(int32_t imm)   { return spu_splat_u32((uint32_t)imm); }
static inline u128 spu_ila(uint32_t i18) { return spu_splat_u32(i18 & 0x3FFFF); }
static inline u128 spu_ilh(uint16_t imm) { return spu_splat_u16(imm); }
static inline u128 spu_ilhu(uint16_t imm){ return spu_splat_u32((uint32_t)imm << 16); }
static inline u128 spu_iohl(u128 a, uint16_t imm){ u128 r; for(int i=0;i<4;i++) r._u32[i]=a._u32[i]|(uint32_t)imm; return r; }

#ifdef __cplusplus
}
#endif

#endif /* SPU_HELPERS_H */
