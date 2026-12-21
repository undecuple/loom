/* addons/port_kit/native/test/devjobs/estimates_oracle.c, built by estimates_oracle.sh against a reference runtime: a
 * ps3recomp tree with a patch series applied, Loom's carried SPU lifter tree in the flake's check or a port's patched
 * tree. It calls that runtime's spu_frsqest, spu_frest
 * and spu_fi as black boxes and compares Loom's pk_spu_frsqest, pk_spu_frest and pk_spu_fi with them. It prints counts and hashes only, never
 * the reference's values. */
#include "runtime/spu/spu_helpers.h"
#include "spu_rt/pk_spu_float.h"
#include "test/devjobs/estimate_sweeps.h"
#include <stdio.h>

int g_kz3_spu_xr = 1; /* the patched runtime's default (the name is the reference's): exponent-255 lanes exact */

static uint32_t ref_frsqest(uint32_t x)
{
    u128 a;
    for (int i = 0; i < 4; i++) a._u32[i] = x;
    return spu_frsqest(a)._u32[0];
}
static uint32_t ref_frest(uint32_t x)
{
    u128 a;
    for (int i = 0; i < 4; i++) a._u32[i] = x;
    return spu_frest(a)._u32[0];
}
static uint32_t ref_fi(uint32_t x, uint32_t y)
{
    u128 a, b;
    for (int i = 0; i < 4; i++) {
        a._u32[i] = x;
        b._u32[i] = y;
    }
    return spu_fi(a, b)._u32[0];
}
static uint32_t loom_frsqest(uint32_t x) { return pk_spu_frsqest(x); }
static uint32_t loom_frest(uint32_t x) { return pk_spu_frest(x); }
static uint32_t loom_fi(uint32_t a, uint32_t b) { return pk_spu_fi(a, b); }

static int fails;
static void report(const char* what, unsigned long long bad, unsigned long long n)
{
    printf("%s %s: %llu of %llu differ\n", bad ? "FAIL" : "ok", what, bad, n);
    if (bad) fails++;
}
int main(void)
{
    unsigned long long bad = 0, n = 0;
    for (uint32_t i = 0; i < 64; i++, n++) bad += (ref_frsqest(0x3F000000u | i << 18) & 0x7FFFFFu) != pk_spu__frsqest_frac[i];
    report("frsqest table entries", bad, n);
    bad = n = 0;
    uint32_t x = 0;
    do {
        n++;
        bad += ref_frsqest(x) != pk_spu_frsqest(x);
    } while (++x != 0);
    report("frsqest, every input", bad, n);
    bad = n = 0;
    do {
        const uint32_t r = ref_frsqest(x);
        n++;
        bad += ref_fi(x & 0x7FFFFFFFu, r) != pk_spu_fi(x & 0x7FFFFFFFu, r);
    } while (++x != 0);
    report("fi(|x|, frsqest(x)), every x", bad, n);
    bad = n = 0;
    for (uint32_t i = 0; i < 32; i++, n++) bad += (ref_frest(0x3F800000u | i << 18) & 0x7FFFFFu) != pk_spu__frest_frac[i];
    report("frest table entries", bad, n);
    bad = n = 0;
    do {
        n++;
        bad += ref_frest(x) != pk_spu_frest(x);
    } while (++x != 0);
    report("frest, every input", bad, n);
    bad = n = 0;
    do {
        const uint32_t r = ref_frest(x);
        n++;
        bad += ref_fi(x, r) != pk_spu_fi(x, r);
    } while (++x != 0);
    report("fi(x, frest(x)), every x", bad, n);
    static const uint32_t forced[3][2] = {{0xFFFFFFFFu, 0}, {0x807FFFFFu, 0}, {0x807FFFFFu, 0x7F800000u}};
    static const char* names[3] = {"fi, random operands", "fi, rb exponent 0", "fi, rb exponent 255"};
    uint64_t s = 0x9E3779B97F4A7C15ull;
    for (int k = 0; k < 3; k++) {
        bad = n = 0;
        for (unsigned long long i = 0; i < (k ? 1ull << 26 : 1ull << 28); i++, n++) {
            const uint32_t a = pk_est_rng(&s), b = (pk_est_rng(&s) & forced[k][0]) | forced[k][1];
            bad += ref_fi(a, b) != pk_spu_fi(a, b);
        }
        report(names[k], bad, n);
    }
    const uint64_t h[5] = {pk_est_hash_frsqest(ref_frsqest), pk_est_hash_pairs(ref_frsqest, ref_fi), pk_est_hash_fi(ref_fi),
                           pk_est_hash_frest(ref_frest), pk_est_hash_frest_pairs(ref_frest, ref_fi)};
    const uint64_t g[5] = {PK_EST_GOLDEN_FRSQEST, PK_EST_GOLDEN_PAIRS, PK_EST_GOLDEN_FI, PK_EST_GOLDEN_FREST,
                           PK_EST_GOLDEN_FREST_PAIRS};
    const uint64_t l[5] = {pk_est_hash_frsqest(loom_frsqest), pk_est_hash_pairs(loom_frsqest, loom_fi), pk_est_hash_fi(loom_fi),
                           pk_est_hash_frest(loom_frest), pk_est_hash_frest_pairs(loom_frest, loom_fi)};
    static const char* sweep[5] = {"frsqest", "pairs", "fi", "frest", "frest pairs"};
    for (int k = 0; k < 5; k++) {
        printf("%s sweep %s: reference 0x%016llX, recorded 0x%016llX, Loom 0x%016llX\n", h[k] == g[k] && h[k] == l[k] ? "ok" : "FAIL",
               sweep[k], (unsigned long long)h[k], (unsigned long long)g[k], (unsigned long long)l[k]);
        if (h[k] != g[k] || h[k] != l[k]) fails++;
    }
    printf(fails ? "ESTIMATES ORACLE FAIL %d\n" : "ESTIMATES ORACLE PASS\n", fails);
    return fails ? 1 : 0;
}
