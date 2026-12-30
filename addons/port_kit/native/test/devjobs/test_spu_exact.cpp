// The public hardware-exact SPU float functions of spu_rt/pk_spu_float.h (the *_exact family) against two oracles:
// the internal exact lanes they must equal (pk_spu__cfl_lane, pk_spu__sf_pack, pk_spu__sf_key, pk_spu__sf_mag), and
// values derived by hand from the SPU ISA's rules (truncation, saturation, exponent 255 an ordinary binade, denormal
// inputs as zero). Also checks that the defaults are unchanged where they must agree, and differ where they should.
// Synthetic values only. Prints "PASS name" / "FAIL name" per check and "SPU EXACT checks=N fails=M"; exit 0 only when
// every check passes.
#include <math.h>
#include <stdint.h>
#include <stdio.h>

#include "pk_spu_float.h"

static int g_checks = 0, g_fails = 0;
static void check(const char* name, int ok)
{
    g_checks++;
    if (ok)
        printf("PASS %s\n", name);
    else {
        g_fails++;
        printf("FAIL %s\n", name);
    }
}

static uint64_t g_rng = 0x9E3779B97F4A7C15ull;
static uint32_t rnd(void)
{
    g_rng ^= g_rng << 13;
    g_rng ^= g_rng >> 7;
    g_rng ^= g_rng << 17;
    return (uint32_t)(g_rng >> 16);
}
// Random words with every exponent class well represented: zero, denormal, normal, exponent 255.
static uint32_t rnd_float(void)
{
    const uint32_t r = rnd(), sign = r & 0x80000000u, frac = rnd() & 0x7FFFFFu;
    switch (r & 7u) {
    case 0: return sign;                                  // +-0
    case 1: return sign | frac;                           // denormal (or 0)
    case 2: return sign | 0x7F800000u | frac;             // exponent 255
    case 3: return sign | 0x7F000000u | frac;             // exponent 254
    case 4: return sign | 0x00800000u | frac;             // exponent 1
    default: return r;                                    // anything
    }
}

// The SPU value of a word as a double: exponent 0 is zero, exponent 255 an ordinary binade (no Inf or NaN).
static double spu_value(uint32_t x)
{
    const uint32_t e = (x >> 23) & 0xFFu;
    if (!e) return 0.0;
    const double v = ldexp((double)((x & 0x7FFFFFu) | 0x800000u), (int)e - 150);
    return (x & 0x80000000u) ? -v : v;
}
static uint32_t mask(int c) { return c ? 0xFFFFFFFFu : 0u; }

// An integer -> float conversion written from the ISA's rule: a * 2^(i8-155), truncated to 24 significant bits,
// saturating at the largest magnitude, and 0 below exponent 1.
static uint32_t ref_ixflt(uint32_t sign, uint32_t mag, int i8)
{
    if (!mag) return 0;
    int top = 31;
    while (!(mag >> top)) top--;
    const int biased = top + (i8 - 155) + 127;
    if (biased > 255) return sign | 0x7FFFFFFFu;
    if (biased < 1) return 0;
    const uint32_t m = top >= 23 ? mag >> (top - 23) : mag << (23 - top);
    return sign | (uint32_t)biased << 23 | (m & 0x7FFFFFu);
}

static void conversions(void)
{
    // cflts / cfltu: scale 2^(173-i8), truncate toward zero, saturate; exponent 255 ordinary; denormals are 0.
    check("exact.cflts_edges",
          pk_spu_cflts_exact(0x3FE00000u, 173) == 1 && pk_spu_cflts_exact(0xBFE00000u, 173) == 0xFFFFFFFFu &&
              pk_spu_cflts_exact(0x3F800000u, 165) == 256 && pk_spu_cflts_exact(0x4EFFFFFFu, 173) == 0x7FFFFF80u &&
              pk_spu_cflts_exact(0x4F000000u, 173) == 0x7FFFFFFFu && pk_spu_cflts_exact(0xCF000000u, 173) == 0x80000000u &&
              pk_spu_cflts_exact(0xCF000001u, 173) == 0x80000000u && pk_spu_cflts_exact(0x7F800000u, 173) == 0x7FFFFFFFu &&
              pk_spu_cflts_exact(0x7FC00000u, 173) == 0x7FFFFFFFu && pk_spu_cflts_exact(0xFF800000u, 173) == 0x80000000u &&
              pk_spu_cflts_exact(0x7F7FFFFFu, 0) == 0x7FFFFFFFu && pk_spu_cflts_exact(0x00000001u, 0) == 0 &&
              pk_spu_cflts_exact(0x807FFFFFu, 0) == 0 && pk_spu_cflts_exact(0x80000000u, 173) == 0 &&
              pk_spu_cflts_exact(0x3F7FFFFFu, 173) == 0 && pk_spu_cflts_exact(0x00800000u, 255) == 0);
    check("exact.cfltu_edges",
          pk_spu_cfltu_exact(0x3FE00000u, 173) == 1 && pk_spu_cfltu_exact(0xBFE00000u, 173) == 0 &&
              pk_spu_cfltu_exact(0x4F7FFFFFu, 173) == 0xFFFFFF00u && pk_spu_cfltu_exact(0x4F800000u, 173) == 0xFFFFFFFFu &&
              pk_spu_cfltu_exact(0x7F800000u, 173) == 0xFFFFFFFFu && pk_spu_cfltu_exact(0xFF800000u, 173) == 0 &&
              pk_spu_cfltu_exact(0x7FC00000u, 0) == 0xFFFFFFFFu && pk_spu_cfltu_exact(0x007FFFFFu, 0) == 0 &&
              pk_spu_cfltu_exact(0x80000001u, 0) == 0 && pk_spu_cfltu_exact(0x3F800000u, 142) == 0x80000000u);
    // csflt / cuflt: a * 2^(i8-155), truncated (round toward zero), 0 below the normal range, saturating.
    check("exact.cuflt_edges",
          pk_spu_cuflt_exact(0, 155) == 0 && pk_spu_cuflt_exact(3, 155) == 0x40400000u &&
              pk_spu_cuflt_exact(0x8000u, 140) == 0x3F800000u && pk_spu_cuflt_exact(0xFFFFFFFFu, 155) == 0x4F7FFFFFu &&
              pk_spu_cuflt_exact(0x01FFFFFFu, 155) == 0x4BFFFFFFu && pk_spu_cuflt_exact(1, 28) == 0 &&
              pk_spu_cuflt_exact(1, 29) == 0x00800000u && pk_spu_cuflt_exact(0xFFFFFFFFu, 255) == 0x7FFFFFFFu &&
              pk_spu_cuflt_exact(1, 255) == 0x71800000u && pk_spu_cuflt_exact(0xFFFFFFFFu, 0) == 0x01FFFFFFu);
    check("exact.csflt_edges",
          pk_spu_csflt_exact(0, 155) == 0 && pk_spu_csflt_exact(1, 155) == 0x3F800000u &&
              pk_spu_csflt_exact(0xFFFFFFFFu, 155) == 0xBF800000u && pk_spu_csflt_exact(0x7FFFFFFFu, 155) == 0x4EFFFFFFu &&
              pk_spu_csflt_exact(0x80000000u, 155) == 0xCF000000u && pk_spu_csflt_exact(0x80000001u, 155) == 0xCEFFFFFFu &&
              pk_spu_csflt_exact((uint32_t)-32768, 140) == 0xBF800000u && pk_spu_csflt_exact(0xFE000001u, 155) == 0xCBFFFFFFu &&
              pk_spu_csflt_exact(0xFFFFFFFFu, 28) == 0 && pk_spu_csflt_exact(0x80000000u, 255) == 0xFFFFFFFFu &&
              pk_spu_csflt_exact(0xFFFFFFFFu, 255) == 0xF1800000u);
    // Every scale: the public functions equal the internal lanes, and the ISA-rule model.
    int lane_ok = 1, model_ok = 1;
    for (int i8 = 0; i8 < 256; i8++)
        for (int k = 0; k < 2048; k++) {
            const uint32_t f = rnd_float(), n = k < 64 ? (1u << (k & 31)) - (uint32_t)(k >> 5) : rnd();
            const uint32_t sign = n & 0x80000000u, mag = sign ? 0u - n : n;
            lane_ok &= pk_spu_cflts_exact(f, i8) == pk_spu__cfl_lane(f, 173 - i8, 0);
            lane_ok &= pk_spu_cfltu_exact(f, i8) == pk_spu__cfl_lane(f, 173 - i8, 1);
            lane_ok &= pk_spu_cuflt_exact(n, i8) == (n ? pk_spu__sf_pack(0, n, i8 - 155) : 0u);
            lane_ok &= pk_spu_csflt_exact(n, i8) == (n ? pk_spu__sf_pack(sign, mag, i8 - 155) : 0u);
            model_ok &= pk_spu_cuflt_exact(n, i8) == ref_ixflt(0, n, i8);
            model_ok &= pk_spu_csflt_exact(n, i8) == ref_ixflt(sign, mag, i8);
            // cflts/cfltu against the SPU value: truncation and saturation in double.
            const double v = spu_value(f) * ldexp(1.0, 173 - i8);
            const double ts = v >= 2147483647.0 ? 2147483647.0 : v <= -2147483648.0 ? -2147483648.0 : trunc(v);
            const double tu = v >= 4294967295.0 ? 4294967295.0 : v <= 0.0 ? 0.0 : trunc(v);
            model_ok &= pk_spu_cflts_exact(f, i8) == (uint32_t)(int32_t)ts;
            model_ok &= pk_spu_cfltu_exact(f, i8) == (uint32_t)tu;
        }
    check("exact.conversions_equal_lanes_every_scale", lane_ok);
    check("exact.conversions_match_isa_model_every_scale", model_ok);
    // Only the low 8 bits of i8 count, as in the internal lanes.
    check("exact.scale_low_byte", pk_spu_csflt_exact(0x7FFFFFFFu, 155 + 256) == pk_spu_csflt_exact(0x7FFFFFFFu, 155) &&
                                      pk_spu_cflts_exact(0x3F800000u, 165 - 256) == 256);
    check("exact.quad_conversions", [] {
        const pk_q a = {{1u, 0xFFFFFFFFu, 0x7FFFFFFFu, 0x80000000u}}, f = {{0x3FE00000u, 0xBFE00000u, 0x7F800000u, 1u}};
        const pk_q s = pk_q_csflt_exact(a, 155), u = pk_q_cuflt_exact(a, 155), t = pk_q_cflts_exact(f, 173),
                   v = pk_q_cfltu_exact(f, 173);
        int ok = 1;
        for (int i = 0; i < 4; i++)
            ok &= s.w[i] == pk_spu_csflt_exact(a.w[i], 155) && u.w[i] == pk_spu_cuflt_exact(a.w[i], 155) &&
                  t.w[i] == pk_spu_cflts_exact(f.w[i], 173) && v.w[i] == pk_spu_cfltu_exact(f.w[i], 173);
        return ok;
    }());
    // The defaults are not these: csflt and cuflt round to nearest. On random words at scale 155 they differ on about
    // half of all inputs (those with more than 24 significant bits whose dropped bits are at least half a unit).
    int du = 0, ds = 0, same_normal = 1;
    const int n_sweep = 1 << 16;
    for (int k = 0; k < n_sweep; k++) {
        const uint32_t n = rnd();
        du += pk_spu_cuflt(n, 155) != pk_spu_cuflt_exact(n, 155);
        ds += pk_spu_csflt(n, 155) != pk_spu_csflt_exact(n, 155);
        // cflts and cfltu: on normal inputs below exponent 255 the defaults already give the exact value.
        const uint32_t f = (rnd() & 0x80FFFFFFu) | (1u + rnd() % 254u) << 23;
        const int i8 = (int)(rnd() & 0xFFu);
        same_normal &= pk_spu_cflts(f, i8) == pk_spu_cflts_exact(f, i8) && pk_spu_cfltu(f, i8) == pk_spu_cfltu_exact(f, i8);
    }
    printf("     defaults differ: cuflt %d/%d, csflt %d/%d at scale 155\n", du, n_sweep, ds, n_sweep);
    check("exact.cuflt_default_differs_half", du > n_sweep * 45 / 100 && du < n_sweep * 55 / 100);
    check("exact.csflt_default_differs_half", ds > n_sweep * 45 / 100 && ds < n_sweep * 55 / 100);
    check("exact.cflt_default_agrees_on_normal", same_normal);
    check("exact.cflt_default_scales_denormal", pk_spu_cflts(0x00000001u, 0) == 0x01000000u &&
                                                    pk_spu_cflts_exact(0x00000001u, 0) == 0);
}

static void compares(void)
{
    const uint32_t ONE = 0xFFFFFFFFu;
    // Denormals compare as zero, +0 equals -0, exponent 255 is ordinary (no Inf or NaN rules).
    check("exact.fceq_denormal", pk_spu_fceq_exact(0x00000001u, 0) == ONE && pk_spu_fceq_exact(0x807FFFFFu, 0x00000001u) == ONE &&
                                     pk_spu_fceq_exact(0x80000000u, 0) == ONE && pk_spu_fceq_exact(0x00800000u, 0) == 0);
    check("exact.fcgt_denormal", pk_spu_fcgt_exact(0x00000001u, 0) == 0 && pk_spu_fcgt_exact(0x00000001u, 0x80000001u) == 0 &&
                                     pk_spu_fcgt_exact(0x00800000u, 0x007FFFFFu) == ONE &&
                                     pk_spu_fcgt_exact(0x80000001u, 0x80800000u) == ONE);
    check("exact.fcmeq_denormal", pk_spu_fcmeq_exact(0x80000001u, 0x00400000u) == ONE &&
                                      pk_spu_fcmeq_exact(0xC0000000u, 0x40000000u) == ONE && pk_spu_fcmeq_exact(0x00800000u, 0) == 0);
    check("exact.fcmgt_denormal", pk_spu_fcmgt_exact(0x807FFFFFu, 0) == 0 && pk_spu_fcmgt_exact(0xC0000000u, 0x3F800000u) == ONE &&
                                      pk_spu_fcmgt_exact(0x80800000u, 0x007FFFFFu) == ONE);
    check("exact.compare_x255", pk_spu_fcgt_exact(0x7F800000u, 0x7F7FFFFFu) == ONE && pk_spu_fceq_exact(0x7FC00000u, 0x7FC00000u) == ONE &&
                                    pk_spu_fcgt_exact(0x7FFFFFFFu, 0x7FC00000u) == ONE && pk_spu_fcgt_exact(0xFF800000u, 0xFF7FFFFFu) == 0 &&
                                    pk_spu_fcgt_exact(0xFF7FFFFFu, 0xFF800000u) == ONE && pk_spu_fcmgt_exact(0xFF800000u, 0x7F7FFFFFu) == ONE &&
                                    pk_spu_fcmeq_exact(0xFFC00000u, 0x7FC00000u) == ONE);
    // The defaults order a denormal as nonzero; these don't.
    check("exact.compare_default_differs_on_denormal", pk_spu_fcgt(0x00000001u, 0) == ONE && pk_spu_fcgt_exact(0x00000001u, 0) == 0);
    // Sweep: the public compares equal the internal keys, and the SPU value model.
    int lane_ok = 1, model_ok = 1, same_normal = 1;
    for (int k = 0; k < (1 << 20); k++) {
        const uint32_t a = rnd_float(), b = (k & 3) ? rnd_float() : (a ^ (rnd() & 0x80000001u));
        lane_ok &= pk_spu_fceq_exact(a, b) == mask(pk_spu__sf_key(a) == pk_spu__sf_key(b));
        lane_ok &= pk_spu_fcgt_exact(a, b) == mask(pk_spu__sf_key(a) > pk_spu__sf_key(b));
        lane_ok &= pk_spu_fcmeq_exact(a, b) == mask(pk_spu__sf_mag(a) == pk_spu__sf_mag(b));
        lane_ok &= pk_spu_fcmgt_exact(a, b) == mask(pk_spu__sf_mag(a) > pk_spu__sf_mag(b));
        const double va = spu_value(a), vb = spu_value(b);
        model_ok &= pk_spu_fceq_exact(a, b) == mask(va == vb) && pk_spu_fcgt_exact(a, b) == mask(va > vb);
        model_ok &= pk_spu_fcmeq_exact(a, b) == mask(fabs(va) == fabs(vb)) && pk_spu_fcmgt_exact(a, b) == mask(fabs(va) > fabs(vb));
        // Both operands normal or zero (no denormal): the defaults already agree.
        const uint32_t ea = (a >> 23) & 0xFFu, eb = (b >> 23) & 0xFFu;
        if ((ea || !(a & 0x7FFFFFu)) && (eb || !(b & 0x7FFFFFu)))
            same_normal &= pk_spu_fceq(a, b) == pk_spu_fceq_exact(a, b) && pk_spu_fcgt(a, b) == pk_spu_fcgt_exact(a, b) &&
                           pk_spu_fcmeq(a, b) == pk_spu_fcmeq_exact(a, b) && pk_spu_fcmgt(a, b) == pk_spu_fcmgt_exact(a, b);
    }
    check("exact.compares_equal_lanes", lane_ok);
    check("exact.compares_match_isa_model", model_ok);
    check("exact.compare_default_agrees_without_denormals", same_normal);
    check("exact.quad_compares", [] {
        const pk_q a = {{0x00000001u, 0x7F800000u, 0xC0000000u, 0x80000000u}}, b = {{0, 0x7F7FFFFFu, 0x40000000u, 0x00000001u}};
        const pk_q e = pk_q_fceq_exact(a, b), g = pk_q_fcgt_exact(a, b), me = pk_q_fcmeq_exact(a, b), mg = pk_q_fcmgt_exact(a, b);
        int ok = 1;
        for (int i = 0; i < 4; i++)
            ok &= e.w[i] == pk_spu_fceq_exact(a.w[i], b.w[i]) && g.w[i] == pk_spu_fcgt_exact(a.w[i], b.w[i]) &&
                  me.w[i] == pk_spu_fcmeq_exact(a.w[i], b.w[i]) && mg.w[i] == pk_spu_fcmgt_exact(a.w[i], b.w[i]);
        return ok && e.w[0] == 0xFFFFFFFFu && g.w[1] == 0xFFFFFFFFu && me.w[2] == 0xFFFFFFFFu && e.w[3] == 0xFFFFFFFFu;
    }());
}

static void quads(void)
{
    int ok = 1;
    for (int k = 0; k < 4096; k++) {
        pk_q a, b, c;
        for (int i = 0; i < 4; i++) a.w[i] = rnd_float(), b.w[i] = rnd_float(), c.w[i] = rnd_float();
        const uint32_t negp = (rnd() & 1u) << 31, negc = (rnd() & 1u) << 31;
        const pk_q s = pk_q_fa_exact(a, b), m = pk_q_fm_exact(a, b), f = pk_q_fma_exact(a, b, c, negp, negc);
        for (int i = 0; i < 4; i++)
            ok &= s.w[i] == pk_spu_fa_exact(a.w[i], b.w[i]) && m.w[i] == pk_spu_fm_exact(a.w[i], b.w[i]) &&
                  f.w[i] == pk_spu_fma_exact(a.w[i], b.w[i], c.w[i], negp, negc);
    }
    check("exact.quad_arithmetic", ok);
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    conversions();
    compares();
    quads();
    printf("SPU EXACT checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
