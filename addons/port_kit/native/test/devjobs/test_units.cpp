/* Host unit tests for the native job framework: the registry and completion helpers, the big-endian helpers, SPU
 * float edge cases, the recorded guest memory (MemIo), the PKJREC01 record file and the gate's comparator.
 * From kz3-godot tests/devjobs/test_units.cpp (1d0f082) under MIT, without KZ3's inflater and Edge zlib
 * cases, plus the MemIo and record-file cases and the SPU estimate (frsqest, frest, fi) cases. Build with
 * -DPK_UNITS_PLANT for the planted failing check. */
#include "../../devjobs/pk_gate.h"
#include "../../devjobs/pk_memio.h"
#include "../../spu_rt/pk_be.h"
#include "../../spu_rt/pk_spu_float.h"
#include "../../spurs/pk_job_registry.h"
#include "estimate_sweeps.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <unistd.h>
#include <cstring>
#include <vector>

static int g_ok, g_n;
#define CHECK(name, cond)                                                                                              \
    do {                                                                                                               \
        g_n++;                                                                                                         \
        if (cond) {                                                                                                    \
            g_ok++;                                                                                                    \
            std::printf("ok %s\n", name);                                                                              \
        } else                                                                                                         \
            std::printf("FAIL %s (%s:%d)\n", name, __FILE__, __LINE__);                                               \
    } while (0)

static int body_ok(const pk_job_args*, const pk_job_io*) { return PK_JOB_OK; }
static int body_echo_key(const pk_job_args* a, const pk_job_io*) { return (int)a->key == 7 ? PK_JOB_OK : PK_JOB_EINVAL; }

static void test_registry()
{
    pk_jobs_reset_for_tests();
    static pk_job_desc a{PK_JOB_ABI_VERSION, 7, "A", nullptr, body_echo_key, 0, 0, 0, PK_JOB_F_NATIVE};
    static pk_job_desc b{PK_JOB_ABI_VERSION, 3, "B", nullptr, body_ok, 4, 16, 0, PK_JOB_F_STOPGAP};
    static pk_job_desc dup{PK_JOB_ABI_VERSION, 7, "dup", nullptr, body_ok, 0, 0, 0, 0};
    static pk_job_desc badabi{PK_JOB_ABI_VERSION + 1, 9, "x", nullptr, body_ok, 0, 0, 0, 0};
    static pk_job_desc nobody{PK_JOB_ABI_VERSION, 10, "y", nullptr, nullptr, 0, 0, 0, 0};
    CHECK("registry.add", pk_jobs_register(&a) == PK_JOBS_REG_OK && pk_jobs_register(&b) == PK_JOBS_REG_OK);
    CHECK("registry.dup", pk_jobs_register(&dup) == PK_JOBS_REG_DUP);
    CHECK("registry.abi", pk_jobs_register(&badabi) == PK_JOBS_REG_ABI);
    CHECK("registry.bad", pk_jobs_register(&nobody) == PK_JOBS_REG_BAD && pk_jobs_register(nullptr) == PK_JOBS_REG_BAD);
    CHECK("registry.order", pk_jobs_count() == 2 && pk_jobs_at(0)->key == 3 && pk_jobs_at(1)->key == 7);
    CHECK("registry.stopgap_count", pk_jobs_count_flags(PK_JOB_F_STOPGAP) == 1);
    pk_jobs_freeze();
    static pk_job_desc late{PK_JOB_ABI_VERSION, 11, "late", nullptr, body_ok, 0, 0, 0, 0};
    CHECK("registry.frozen", pk_jobs_register(&late) == PK_JOBS_REG_FROZEN && pk_jobs_find(11) == nullptr);
    CHECK("registry.find", pk_jobs_find(7) == &a && pk_jobs_find(3) == &b && pk_jobs_find(4) == nullptr);
    pkdev::MemIo mem;
    pk_job_args args{};
    args.key = 5;
    CHECK("registry.missing_is_enojob", pk_jobs_run(5, &args, mem.io()) == PK_JOB_ENOJOB && !mem.log().empty());
    args.key = 7;
    CHECK("registry.run", pk_jobs_run(7, &args, mem.io()) == PK_JOB_OK);
    args.key = 3; /* b wants 4 param bytes and 16 scratch bytes */
    uint8_t p4[4] = {0};
    CHECK("registry.params_checked", pk_jobs_run(3, &args, mem.io()) == PK_JOB_EINVAL);
    args.params = p4;
    args.params_size = 4;
    uint8_t s8[8];
    args.scratch = s8;
    args.scratch_size = 8;
    CHECK("registry.scratch_checked", pk_jobs_run(3, &args, mem.io()) == PK_JOB_EINVAL);
    uint8_t s16[16];
    args.scratch = s16;
    args.scratch_size = 16;
    CHECK("registry.args_ok", pk_jobs_run(3, &args, mem.io()) == PK_JOB_OK);
    pk_jobs_reset_for_tests();
}

static void test_manifest()
{
    pk_jobs_reset_for_tests();
    char small[8];
    const size_t empty = pk_jobs_manifest_json(small, sizeof small);
    CHECK("manifest.empty_truncated", empty > sizeof small && std::strlen(small) == sizeof small - 1);
    static pk_job_desc n{PK_JOB_ABI_VERSION, 0x020000C9u, "Snd.\"Mixer\"\\1", "job_201", body_ok, 16, 0, 0,
                         PK_JOB_F_NATIVE | PK_JOB_F_TASK};
    static pk_job_desc z{PK_JOB_ABI_VERSION, 0x0200001Eu, "Bink", nullptr, body_ok, 0, 32, 8, PK_JOB_F_NULL_ZERO | 0x100u};
    pk_jobs_register(&n);
    pk_jobs_register(&z);
    pk_jobs_freeze();
    const size_t len = pk_jobs_manifest_json(nullptr, 0);
    std::vector<char> buf(len + 1);
    CHECK("manifest.length", pk_jobs_manifest_json(buf.data(), buf.size()) == len && std::strlen(buf.data()) == len);
    const std::string j(buf.data());
    CHECK("manifest.schema", j.find("\"schema\": \"loom.job-manifest/1\"") != std::string::npos &&
                                 j.find("\"frozen\": true") != std::string::npos);
    CHECK("manifest.key_order", j.find("\"02:00001e\"") < j.find("\"02:0000c9\""));
    CHECK("manifest.escaped", j.find("\"Snd.\\\"Mixer\\\"\\\\1\"") != std::string::npos);
    CHECK("manifest.flags", j.find("\"flags\": [\"native\", \"task\"]") != std::string::npos &&
                                j.find("\"flags\": [\"null_zero\"]") != std::string::npos &&
                                j.find("\"unknown_flag_bits\": 256") != std::string::npos);
    CHECK("manifest.image_null", j.find("\"image\": null") != std::string::npos);
    const char* tmpdir = std::getenv("TMPDIR");
    std::string p = std::string(tmpdir && *tmpdir ? tmpdir : "/tmp") + "/pk-manifest-test.json";
    CHECK("manifest.write", pk_jobs_write_manifest(p.c_str()) == 0);
    FILE* f = std::fopen(p.c_str(), "rb");
    std::string back;
    if (f) {
        char b[4096];
        size_t r;
        while ((r = std::fread(b, 1, sizeof b, f)) > 0) back.append(b, r);
        std::fclose(f);
    }
    CHECK("manifest.write_same", back == j);
    std::remove(p.c_str());
    CHECK("manifest.write_refuses", pk_jobs_write_manifest("/nonexistent-folder/x.json") == -1 &&
                                        pk_jobs_write_manifest(nullptr) == -1);
    pk_jobs_reset_for_tests();
}

static void test_be()
{
    uint8_t b[8];
    pk_put_be32(b, 0x11223344u);
    pk_put_be16(b + 4, 0xA1B2u);
    CHECK("be.roundtrip", b[0] == 0x11 && b[3] == 0x44 && pk_be32(b) == 0x11223344u && pk_be16(b + 4) == 0xA1B2u);
    pk_put_be64(b, 0x0102030405060708ull);
    CHECK("be.64", pk_be64(b) == 0x0102030405060708ull && b[7] == 8);
}

static void test_float()
{
    CHECK("float.fpenv", pk_spu_fpenv_ok());
    /* ordinary lanes are the host's IEEE results (round to nearest) */
    CHECK("float.fa_ieee", pk_spu_fa(0x3F800000u, 0x33800000u) == pk_spu_b(1.0f + 0x1p-24f));
    /* exponent-255 words are ordinary SPU numbers: 2^128 + 1 truncates to 2^128, not Inf */
    CHECK("float.fa_x255", pk_spu_fa(0x7F800000u, 0x3F800000u) == 0x7F800000u && pk_spu_fa(0x7F800000u, 0x3F800000u) == pk_spu_fa_exact(0x7F800000u, 0x3F800000u));
    /* overflow saturates at Smax */
    CHECK("float.fm_sat", pk_spu_fm(0x7F7FFFFFu, 0x40800000u) == 0x7FFFFFFFu);
    /* 0 * an exponent-255 word = 0 (the SPU has no NaN) */
    CHECK("float.fm_zero_x255", pk_spu_fm(0, 0x7FC00000u) == 0);
    /* fma: a subnormal result flushes to a signed zero */
    const uint32_t tiny = pk_spu_fma(0x00800000u, 0x3F000000u, 0); /* 2^-126 * 0.5 = 2^-127: subnormal */
    CHECK("float.fma_ftz", tiny == 0);
    CHECK("float.fma_ftz_sign", pk_spu_fma(0x80800000u, 0x3F000000u, 0) == 0x80000000u);
    /* fma is single-rounded: (1 + 2^-12)^2 - 1 = 2^-11 + 2^-24 exactly; the separate multiply rounds the 2^-24 away */
    const uint32_t x = 0x3F800800u;
    CHECK("float.fma_fused", pk_spu_fms(x, x, 0x3F800000u) == pk_spu_b(fmaf(pk_spu_f(x), pk_spu_f(x), -1.0f)) &&
                                 pk_spu_fms(x, x, 0x3F800000u) != pk_spu_fs(pk_spu_fm(x, x), 0x3F800000u));
    CHECK("float.cfltu", pk_spu_cfltu(pk_spu_b(1.75f), 173) == 1 && pk_spu_cfltu(pk_spu_b(-3.0f), 173) == 0 &&
                             pk_spu_cfltu(pk_spu_b(0.25f), 161) == 1024 && pk_spu_cfltu(pk_spu_b(1e30f), 173) == 0xFFFFFFFFu);
    CHECK("float.cflts", pk_spu_cflts(pk_spu_b(-1.75f), 173) == (uint32_t)-1 && pk_spu_cflts(pk_spu_b(-1e30f), 173) == 0x80000000u);
    CHECK("float.cuflt", pk_spu_cuflt(3, 155) == pk_spu_b(3.0f) && pk_spu_cuflt(0x8000, 140) == pk_spu_b(1.0f));
    CHECK("float.csflt", pk_spu_csflt((uint32_t)-32768, 140) == pk_spu_b(-1.0f));
    CHECK("float.fcmeq", pk_spu_fcmeq(0x80000000u, 0) == 0xFFFFFFFFu && pk_spu_fcmeq(pk_spu_b(-2.0f), pk_spu_b(2.0f)) == 0xFFFFFFFFu &&
                             pk_spu_fcmeq(0x7F800000u, 0x7F800000u) == 0xFFFFFFFFu && pk_spu_fcmeq(0x7F800001u, 0x7F800000u) == 0);
    CHECK("float.fcgt_x255", pk_spu_fcgt(0x7F800000u, 0x7F7FFFFFu) == 0xFFFFFFFFu && pk_spu_fcgt(0xFF800000u, 0) == 0);
}

/* ---- SPU estimates: frsqest and fi ---- */
static const uint32_t* g_est_table = pk_spu__frsqest_frac; /* the table the sweeps use (perturbed by the plants) */
static uint32_t est_frsqest(uint32_t x) { return pk_spu__frsqest_t(x, g_est_table); }
static uint32_t est_fi(uint32_t a, uint32_t b) { return pk_spu_fi(a, b); }
static uint32_t est_fi_exact(uint32_t a, uint32_t b) { return pk_spu_fi_exact(a, b); }

/* x * Y^2 < 1, exactly (x and Y positive normal floats) */
static bool est_below(uint32_t x, uint32_t y)
{
    const unsigned __int128 mx = (x & 0x7FFFFFu) | 0x800000u, my = (y & 0x7FFFFFu) | 0x800000u;
    const int e = ((int)((x >> 23) & 0xFFu) - 150) + 2 * ((int)((y >> 23) & 0xFFu) - 150); /* x*Y^2 = mx*my^2 * 2^e */
    const unsigned __int128 prod = mx * my * my;                                            /* < 2^72 */
    if (e >= 0) return false;
    return -e >= 127 || prod < ((unsigned __int128)1 << -e);
}
/* The ISA's sequence (frsqest, fi, then one Newton-Raphson step) for x; it states the result is within 1 ulp of
 * Y = 1/sqrt(x), defined as the float with x*Y^2 < 1 and x*INC(Y)^2 >= 1 ("0 and +-1 are all possible"). */
static uint32_t est_isa_sequence(uint32_t x)
{
    const uint32_t y0 = est_frsqest(x), ax = x & 0x7FFFFFFFu, y1 = pk_spu_fi(ax, y0);
    uint32_t t1 = pk_spu_fm(ax, y1);
    const uint32_t t2 = pk_spu_fm(y1, 0x3F000000u);
    t1 = pk_spu_fnms(t1, y1, 0x3F800000u);
    return pk_spu_fma(t1, t2, y1);
}
static bool est_within_1ulp(uint32_t x)
{
    uint32_t y = pk_spu_b((float)(1.0L / sqrtl((long double)pk_spu_f(x))));
    while (!est_below(x, y)) y--;
    while (est_below(x, y + 1)) y++;
    const uint32_t y2 = est_isa_sequence(x);
    return y2 + 1 >= y && y2 <= y + 1;
}
/* counts the inputs where the ISA's accuracy statement fails: every input in [0.5, 2) (all 2^24 table and
 * interpolation positions) and 64 inputs from each other normal binade */
static unsigned est_accuracy_failures()
{
    unsigned bad = 0;
    for (uint32_t x = 0x3F000000u; x < 0x40000000u; x++) bad += !est_within_1ulp(x);
    uint64_t s = 0x0123456789ABCDEFull;
    for (uint32_t e = 1; e < 255; e++)
        for (int i = 0; i < 64; i++) bad += !est_within_1ulp(e << 23 | (pk_est_rng(&s) & 0x7FFFFFu));
    return bad;
}
/* the ISA's zero cases for the same sequence: fraction <= 0x000ff53c gives 0x7fffffff, a larger one >= 0x7fc00000 */
static unsigned est_zero_failures()
{
    unsigned bad = 0;
    for (uint32_t f = 0; f < 0x800000u; f++) {
        const uint32_t y2 = est_isa_sequence(f);
        bad += f <= 0x000FF53Cu ? y2 != 0x7FFFFFFFu : y2 < 0x7FC00000u;
    }
    return bad;
}

static void test_estimates()
{
    CHECK("estimate.frsqest_one", pk_spu_frsqest(0x3F800000u) >> 23 == 126u); /* 1.0: exponent (380-127)>>1 */
    CHECK("estimate.frsqest_zero_denormal", pk_spu_frsqest(0) >> 23 == 255u && pk_spu_frsqest(0x00012345u) >> 23 == 255u);
    CHECK("estimate.frsqest_e255", pk_spu_frsqest(0x7FC00000u) >> 23 == 62u);
    bool abs_ok = true;
    for (uint32_t x = 1; x < 0x80000000u; x += 0x10003u) abs_ok &= pk_spu_frsqest(x) == pk_spu_frsqest(x | 0x80000000u);
    CHECK("estimate.frsqest_abs", abs_ok);
    CHECK("estimate.fi_base_only", pk_spu_fi(0, 0x3FAB2C00u | 0x3FFu) == 0x3FAB2C00u); /* Y = 0 gives the base */
    CHECK("estimate.fi_zero_base_sign", pk_spu_fi(0x40000u, 0x80000200u) >> 31 == 1u && pk_spu_fi(0x40000u, 0x00000200u) >> 31 == 1u);
    CHECK("estimate.fi_e255_exact", pk_spu_fi(0x12345u, 0x7FD5A9FFu) == pk_spu_fi_exact(0x12345u, 0x7FD5A9FFu));
    /* exponent 255 is an ordinary binade: the base comes back unchanged, and a large step drops one binade to 254 */
    CHECK("estimate.fi_e255_extended", pk_spu_fi_exact(0, 0x7FFFFC00u) == 0x7FFFFC00u && pk_spu_fi_exact(0x7FFFFu, 0xFF8003FFu) >> 23 == 0x1FEu);
    /* the reference's own results: hashes over fixed sweeps, measured by estimates_oracle.sh */
    CHECK("estimate.golden_frsqest", pk_est_hash_frsqest(est_frsqest) == PK_EST_GOLDEN_FRSQEST);
    CHECK("estimate.golden_pairs", pk_est_hash_pairs(est_frsqest, est_fi) == PK_EST_GOLDEN_PAIRS);
    CHECK("estimate.golden_fi", pk_est_hash_fi(est_fi) == PK_EST_GOLDEN_FI);
    /* the ISA's own statements about the frsqest, fi, Newton-Raphson sequence */
    const unsigned acc = est_accuracy_failures(), zero = est_zero_failures();
    std::printf("  estimate: ISA accuracy failures %u, zero-case failures %u\n", acc, zero);
    CHECK("estimate.isa_accuracy", acc == 0);
    CHECK("estimate.isa_zero_cases", zero == 0);
    /* plants: a wrong table entry (lowest step bit, lowest base bit) must change both golden hashes; a large error in
     * one entry must break the ISA's accuracy statement; the exact fi must not pass for the reference's fi */
    static const int entries[3] = {0, 21, 63};
    static const uint32_t bits[2] = {1u, 1u << 10};
    bool caught = true;
    for (int e : entries)
        for (uint32_t bit : bits) {
            uint32_t t[64];
            std::memcpy(t, pk_spu__frsqest_frac, sizeof t);
            t[e] ^= bit;
            g_est_table = t;
            caught &= pk_est_hash_frsqest(est_frsqest) != PK_EST_GOLDEN_FRSQEST && pk_est_hash_pairs(est_frsqest, est_fi) != PK_EST_GOLDEN_PAIRS;
            g_est_table = pk_spu__frsqest_frac;
        }
    CHECK("estimate.plant_table_bits_caught", caught);
    {
        uint32_t t[64];
        std::memcpy(t, pk_spu__frsqest_frac, sizeof t);
        t[40] ^= 1u << 20;
        g_est_table = t;
        unsigned planted = 0;
        for (uint32_t x = 0x3F000000u; x < 0x40000000u; x += 7) planted += !est_within_1ulp(x);
        g_est_table = pk_spu__frsqest_frac;
        CHECK("estimate.plant_accuracy_caught", planted > 0);
    }
    CHECK("estimate.plant_exact_fi_caught", pk_est_hash_fi(est_fi_exact) != PK_EST_GOLDEN_FI);
}

/* ---- SPU estimates: frest ---- */
static const uint32_t* g_frest_table = pk_spu__frest_frac; /* the table the sweeps use (perturbed by the plants) */
static uint32_t est_frest(uint32_t x) { return pk_spu__frest_t(x, g_frest_table); }
/* wrong exponent rules, each of which the recorded hashes must reject */
static uint32_t est_frest_254(uint32_t x) /* 254 - e instead of 253 - e */
{
    const uint32_t r = pk_spu_frest(x), e = (x >> 23) & 0xFFu;
    return e && e < 254u ? r + (1u << 23) : r;
}
static uint32_t est_frest_wrap(uint32_t x) /* no clamp at 0: 253 - e wraps for e >= 254 */
{
    const uint32_t e = (x >> 23) & 0xFFu;
    return e ? (x & 0x80000000u) | ((253u - e) & 0xFFu) << 23 | pk_spu__frest_frac[(x >> 18) & 31u] : pk_spu_frest(x);
}
static uint32_t est_frest_unsigned(uint32_t x) { return pk_spu_frest(x) & 0x7FFFFFFFu; } /* the sign dropped */
static uint32_t est_frest_e0(uint32_t x) /* e = 0 through the ordinary rule */
{
    return (x & 0x7F800000u) ? pk_spu_frest(x) : (x & 0x80000000u) | 253u << 23 | pk_spu__frest_frac[(x >> 18) & 31u];
}
/* how far fi(x, frest(x)) is from 1/x (relative), and whether one Newton-Raphson step lands within 1 ulp of 1/x
 * rounded to nearest; x a positive normal float with exponent below 253 (a normal reciprocal) */
static double est_frest_rel_err(uint32_t x)
{
    const double r = 1.0 / (double)pk_spu_f(x);
    return std::fabs((double)pk_spu_f(pk_spu_fi(x, est_frest(x))) - r) / r;
}
static bool est_frest_nr_1ulp(uint32_t x)
{
    const uint32_t y0 = pk_spu_fi(x, est_frest(x));
    const uint32_t y1 = pk_spu_fma(pk_spu_fnms(x, y0, 0x3F800000u), y0, y0);
    const uint32_t want = pk_spu_b((float)(1.0 / (double)pk_spu_f(x)));
    return y1 + 1 >= want && y1 <= want + 1;
}
/* counts sampled inputs where fi(x, frest(x)) is further than 2^-12 from 1/x or the Newton-Raphson step is more than
 * 1 ulp off: every 16th input in [1, 2) (every table entry, 2^19 positions) and 64 from each other binade below 253 */
static unsigned est_frest_accuracy_failures()
{
    unsigned bad = 0;
    for (uint32_t x = 0x3F800000u; x < 0x40000000u; x += 16) bad += est_frest_rel_err(x) >= 0x1p-12 || !est_frest_nr_1ulp(x);
    uint64_t s = 0xFEDCBA9876543210ull;
    for (uint32_t e = 1; e < 253; e++)
        for (int i = 0; i < 64; i++) {
            const uint32_t x = e << 23 | (pk_est_rng(&s) & 0x7FFFFFu);
            bad += est_frest_rel_err(x) >= 0x1p-12 || !est_frest_nr_1ulp(x);
        }
    return bad;
}

static void test_frest()
{
    /* known values: 1.0 and -1.0 (entry 0, exponent 253 - 127), 2.0 (exponent 125), the exponent clamp (e >= 253 gives
     * exponent 0, fraction kept) and the e = 0 case (zero or denormal: sign | 0x7FFFFFFF) */
    CHECK("frest.one", pk_spu_frest(0x3F800000u) == (126u << 23 | pk_spu__frest_frac[0]));
    CHECK("frest.minus_one_sign", pk_spu_frest(0xBF800000u) == (0x80000000u | 126u << 23 | pk_spu__frest_frac[0]));
    CHECK("frest.two", pk_spu_frest(0x40000000u) >> 23 == 125u);
    CHECK("frest.index_bits_18_22", pk_spu_frest(0x3FFC0000u) == (126u << 23 | pk_spu__frest_frac[31]) &&
                                        pk_spu_frest(0x3F83FFFFu) == pk_spu_frest(0x3F800000u) &&
                                        (pk_spu_frest(0x40740000u) & 0x7FFFFFu) == pk_spu__frest_frac[29]);
    CHECK("frest.exp_e1", pk_spu_frest(0x00800000u) >> 23 == 252u);
    CHECK("frest.exp_e252", pk_spu_frest(0x7E000000u) >> 23 == 1u);
    CHECK("frest.exp_clamp", pk_spu_frest(0x7E800000u) == pk_spu__frest_frac[0] && pk_spu_frest(0x7F000000u) >> 23 == 0u &&
                                 pk_spu_frest(0xFF800000u) == (0x80000000u | pk_spu__frest_frac[0]) &&
                                 pk_spu_frest(0x7FFFFFFFu) == pk_spu__frest_frac[31]);
    CHECK("frest.e0", pk_spu_frest(0) == 0x7FFFFFFFu && pk_spu_frest(0x80000000u) == 0xFFFFFFFFu &&
                          pk_spu_frest(0x00012345u) == 0x7FFFFFFFu && pk_spu_frest(0x807FFFFFu) == 0xFFFFFFFFu);
    bool sign_ok = true;
    for (uint32_t x = 1; x < 0x80000000u; x += 0x10003u)
        sign_ok &= pk_spu_frest(x | 0x80000000u) == (pk_spu_frest(x) | 0x80000000u) && pk_spu_frest(x) >> 31 == 0;
    CHECK("frest.sign_kept", sign_ok);
    pk_q q = {{0x3F800000u, 0xC0000000u, 0, 0x7F7FFFFFu}};
    const pk_q qr = pk_q_frest(q);
    bool lanes = true;
    for (int i = 0; i < 4; i++) lanes &= qr.w[i] == pk_spu_frest(q.w[i]);
    CHECK("frest.quad", lanes);
    /* the reference's own results: hashes over fixed sweeps, measured by estimates_oracle.sh */
    CHECK("frest.golden_frest", pk_est_hash_frest(est_frest) == PK_EST_GOLDEN_FREST);
    CHECK("frest.golden_pairs", pk_est_hash_frest_pairs(est_frest, est_fi) == PK_EST_GOLDEN_FREST_PAIRS);
    /* accuracy on sampled inputs: an independent check of the measured table */
    const unsigned acc = est_frest_accuracy_failures();
    std::printf("  frest: accuracy failures %u\n", acc);
    CHECK("frest.accuracy", acc == 0);
    /* plants: a flipped step or base bit in entries 0, 15 and 31 must change both hashes; a large error in one entry
     * must break the accuracy check; each wrong exponent or sign rule must change the frest hash */
    static const int entries[3] = {0, 15, 31};
    static const uint32_t bits[2] = {1u, 1u << 10};
    bool caught = true;
    for (int e : entries)
        for (uint32_t bit : bits) {
            uint32_t t[32];
            std::memcpy(t, pk_spu__frest_frac, sizeof t);
            t[e] ^= bit;
            g_frest_table = t;
            caught &= pk_est_hash_frest(est_frest) != PK_EST_GOLDEN_FREST &&
                      pk_est_hash_frest_pairs(est_frest, est_fi) != PK_EST_GOLDEN_FREST_PAIRS;
            g_frest_table = pk_spu__frest_frac;
        }
    CHECK("frest.plant_table_bits_caught", caught);
    {
        uint32_t t[32];
        std::memcpy(t, pk_spu__frest_frac, sizeof t);
        t[20] ^= 1u << 20;
        g_frest_table = t;
        const unsigned planted = est_frest_accuracy_failures();
        g_frest_table = pk_spu__frest_frac;
        CHECK("frest.plant_accuracy_caught", planted > 0);
    }
    CHECK("frest.plant_exponent_254_caught", pk_est_hash_frest(est_frest_254) != PK_EST_GOLDEN_FREST);
    CHECK("frest.plant_no_clamp_caught", pk_est_hash_frest(est_frest_wrap) != PK_EST_GOLDEN_FREST);
    CHECK("frest.plant_sign_dropped_caught", pk_est_hash_frest(est_frest_unsigned) != PK_EST_GOLDEN_FREST);
    CHECK("frest.plant_e0_caught", pk_est_hash_frest(est_frest_e0) != PK_EST_GOLDEN_FREST);
}

static void test_memio()
{
    pkdev::MemIo mem;
    const uint8_t init[8] = {0, 0, 0, 2, 0xAA, 0xBB, 0xCC, 0xDD};
    mem.add_readable(0x100, init, sizeof init);
    const pk_job_io* io = mem.io();
    uint8_t got[4] = {0};
    CHECK("memio.get", io->get(io->user, got, 0x104, 4) == 0 && pk_be32(got) == 0xAABBCCDDu);
    CHECK("memio.miss", io->get(io->user, got, 0x106, 4) != 0 && mem.misses() == 1 && mem.first_miss() == 0x108);
    const uint8_t w[2] = {1, 2};
    io->put(io->user, 0x200, w, 2);
    io->put(io->user, 0x202, w, 2);
    io->put(io->user, 0x300, w, 1);
    const auto segs = mem.write_segments();
    CHECK("memio.coalesce", segs.size() == 2 && segs[0].first == 0x200 && segs[0].second.size() == 4 && segs[1].first == 0x300);
    CHECK("memio.read_own_write", io->get(io->user, got, 0x200, 4) == 0 && got[2] == 1 && got[3] == 2);
    CHECK("memio.counter_dec", pk_job_counter_dec(io, 0x100) == PK_JOB_OK && mem.writes().at(0x103) == 1);
    CHECK("memio.counter_dec_again", pk_job_counter_dec(io, 0x100) == PK_JOB_OK && mem.writes().at(0x103) == 0);
    CHECK("memio.counter_at_zero", pk_job_counter_dec(io, 0x100) == PK_JOB_EPROTO && mem.writes().at(0x103) == 0);
    CHECK("memio.counter_none", pk_job_counter_dec(io, 0) == PK_JOB_OK);
    uint32_t old = 0;
    CHECK("memio.cas_fail", io->atomic_cas_be32(io->user, 0x104, 1, 2, &old) == 0 && old == 0xAABBCCDDu && !mem.writes().count(0x104));
    CHECK("memio.events", pk_job_event_set(io, 0x500, 3) == PK_JOB_OK && pk_job_event_set(io, 0, 1) == PK_JOB_OK &&
                              mem.events().size() == 1 && mem.events()[0].first == 0x500 && mem.events()[0].second == 3);
    pk_job_logf(io, "line %d", 7);
    CHECK("memio.log", !mem.log().empty() && mem.log().back() == "line 7");
}

static void test_jrec()
{
    const char* tmp = std::getenv("TMPDIR");
    std::string tmpl = std::string(tmp && *tmp ? tmp : "/tmp") + "/pkjrec-test-XXXXXX";
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back(0);
    char* path = buf.data();
    const int fd = mkstemp(path);
    if (fd >= 0) close(fd);
    pkdev::Record r;
    r.unit = "job:9";
    const uint8_t a[3] = {1, 2, 3};
    r.add("in.params", a, 3);
    r.add("in.mem", a, 2, 0x1234567890ull);
    r.add("meta.trivial", "1", 1);
    std::string err;
    CHECK("jrec.write", fd >= 0 && pkdev::write_record(path, r, &err));
    pkdev::Record back;
    CHECK("jrec.read", pkdev::read_record(path, back, &err) && back.unit == "job:9" && back.blobs.size() == 3 &&
                           back.find("in.mem")->ea == 0x1234567890ull && back.meta("trivial") == "1" &&
                           back.find("in.params")->data == std::vector<uint8_t>(a, a + 3));
    FILE* f = std::fopen(path, "ab");
    if (f) {
        std::fputc(0, f);
        std::fclose(f);
    }
    CHECK("jrec.trailing", !pkdev::read_record(path, back, &err));
    f = std::fopen(path, "wb");
    if (f) {
        std::fputs("NOTAREC!", f);
        std::fclose(f);
    }
    CHECK("jrec.magic", !pkdev::read_record(path, back, &err));
    std::remove(path);
}


static void test_compare()
{
    pkdev::Record rec;
    const uint8_t w[3] = {1, 2, 3};
    rec.add("out.mem", w, 3, 0x100);
    rec.add("out.r3", w, 3);
    pkdev::Actual a;
    a.add("out.mem", w, 3, 0x100);
    a.add("out.r3", w, 3);
    CHECK("compare.equal", pkdev::compare(rec, a).empty());
    pkdev::Actual extra = a;
    extra.add("out.mem", w, 1, 0x200);
    CHECK("compare.extra_write", !pkdev::compare(rec, extra).empty());
    pkdev::Actual missing;
    missing.add("out.mem", w, 2, 0x100);
    missing.add("out.r3", w, 3);
    CHECK("compare.missing_write", !pkdev::compare(rec, missing).empty());
    pkdev::Actual bad = a;
    bad.outs[1].data[2] ^= 0x40;
    CHECK("compare.value", !pkdev::compare(rec, bad).empty());
    pkdev::Actual more = a;
    more.add("out.other", w, 1);
    CHECK("compare.extra_output", !pkdev::compare(rec, more).empty());
}

int main()
{
    test_registry();
    test_manifest();
    test_be();
    test_float();
    test_estimates();
    test_frest();
    test_memio();
    test_jrec();
    test_compare();
#ifdef PK_UNITS_PLANT /* planted fault for the "every check must fail on a planted fault" rule: one impossible check */
    CHECK("planted", false);
#endif
    if (g_ok == g_n) {
        std::printf("UNITS PASS %d\n", g_n);
        return 0;
    }
    std::printf("UNITS FAIL %d/%d\n", g_n - g_ok, g_n);
    return 1;
}
