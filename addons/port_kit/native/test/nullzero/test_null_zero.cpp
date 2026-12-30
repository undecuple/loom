// NULL_ZERO placeholder bodies (spurs/pk_null_zero.*) on a synthetic guest memory: declared outputs are zeroed and
// completion is signalled once; refusals leave memory and completion untouched; the harness's own checks catch a
// write outside the declared ranges and a missing completion. Prints "PASS name" / "FAIL name" per check and
// "NULLZERO checks=N fails=M"; exit 0 only when every check passes. -DPK_NZ_PLANT plants a wrong expectation.
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "pk_null_zero.h"

static int g_checks = 0, g_fails = 0;
#define CHECK(name, cond)                                                                                              \
    do {                                                                                                               \
        g_checks++;                                                                                                    \
        if (cond) std::printf("PASS %s\n", name);                                                                      \
        else { g_fails++; std::printf("FAIL %s\n", name); }                                                            \
    } while (0)

// ---------------------------------------------------------------------------------------------- the guest
constexpr uint64_t kBase = 0x100000, kSize = 0x10000;
constexpr uint64_t kOut1 = kBase + 0x1000, kOut2 = kBase + 0x4000, kCounter = kBase + 0x8000, kFlag = kBase + 0x8100;

struct Guest {
    std::vector<uint8_t> mem = std::vector<uint8_t>(kSize, 0xAA);
    std::vector<pk_sg_range> allowed;  // where a put may land (the declared outputs)
    int outside_puts = 0, puts = 0, flag_sets = 0, cas = 0;
    uint16_t flag_bits = 0;
    std::string log;
    pk_job_io io{};

    Guest() {
        io.user = this;
        io.get = [](void* u, void* dst, uint64_t ea, uint32_t n) {
            auto* g = (Guest*)u;
            if (ea < kBase || ea + n > kBase + kSize) return 1;
            std::memcpy(dst, &g->mem[ea - kBase], n);
            return 0;
        };
        io.put = [](void* u, uint64_t ea, const void* src, uint32_t n) {
            auto* g = (Guest*)u;
            g->puts++;
            bool inside = false;
            for (auto& r : g->allowed) inside |= ea >= r.ea && ea + n <= r.ea + r.size;
            if (!inside) { g->outside_puts++; return 1; }  // the recording io refuses any put outside them
            if (ea < kBase || ea + n > kBase + kSize) return 1;
            std::memcpy(&g->mem[ea - kBase], src, n);
            return 0;
        };
        io.atomic_cas_be32 = [](void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old) {
            auto* g = (Guest*)u;
            g->cas++;
            if (ea < kBase || ea + 4 > kBase + kSize) return 1;
            uint8_t* w = &g->mem[ea - kBase];
            uint32_t cur = (uint32_t)w[0] << 24 | (uint32_t)w[1] << 16 | (uint32_t)w[2] << 8 | w[3];
            *old = cur;
            if (cur == expect) { w[0] = (uint8_t)(desired >> 24); w[1] = (uint8_t)(desired >> 16); w[2] = (uint8_t)(desired >> 8); w[3] = (uint8_t)desired; }
            return 0;
        };
        io.event_flag_set = [](void* u, uint64_t ea, uint16_t bits) {
            auto* g = (Guest*)u;
            if (ea != kFlag) return 1;
            g->flag_sets++;
            g->flag_bits |= bits;
            return 0;
        };
        io.log = [](void* u, const char* msg) { ((Guest*)u)->log += std::string(msg) + "\n"; };
        set32(kCounter, 3);
    }
    void set32(uint64_t ea, uint32_t v) {
        uint8_t* w = &mem[ea - kBase];
        w[0] = (uint8_t)(v >> 24); w[1] = (uint8_t)(v >> 16); w[2] = (uint8_t)(v >> 8); w[3] = (uint8_t)v;
    }
    uint32_t get32(uint64_t ea) const {
        const uint8_t* w = &mem[ea - kBase];
        return (uint32_t)w[0] << 24 | (uint32_t)w[1] << 16 | (uint32_t)w[2] << 8 | w[3];
    }
    bool all(uint64_t ea, uint64_t n, uint8_t v) const {
        for (uint64_t i = 0; i < n; i++) if (mem[ea - kBase + i] != v) return false;
        return true;
    }
    // The harness's completion check: the counter went down by exactly one and the flag was set exactly once.
    bool completed_once(uint32_t counter_before) const {
        return get32(kCounter) == counter_before - 1 && flag_sets == 1 && flag_bits == 0x0004;
    }
};

// ---------------------------------------------------------------------------------------------- the title side
// Parameter block (big-endian): out1 ea, out1 size, out2 ea, out2 size, counter ea, flag ea, flag bits, mode.
struct Params { uint8_t b[32]; };
static void be32(uint8_t* p, uint32_t v) { p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
static uint32_t rd32(const uint8_t* p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }

enum Mode : uint32_t { NORMAL = 0, REFUSE = 1, READ_ONLY = 2, TOO_MANY = 3, WRAP = 4, MANY = 5, OVER_LIMIT = 6 };

constexpr size_t kMany = 201;  // outputs of the MANY mode: 8 bytes every 32, more than one call's first room

static Params params(uint32_t size1, uint32_t size2, Mode mode = NORMAL, uint32_t out1 = (uint32_t)kOut1) {
    Params p{};
    be32(p.b + 0, out1); be32(p.b + 4, size1); be32(p.b + 8, (uint32_t)kOut2); be32(p.b + 12, size2);
    be32(p.b + 16, (uint32_t)kCounter); be32(p.b + 20, (uint32_t)kFlag); be32(p.b + 24, 0x0004); be32(p.b + 28, mode);
    return p;
}

static int outputs(const pk_job_args* a, pk_sg_range* out, size_t max) {
    const uint8_t* p = a->params;
    Mode mode = (Mode)rd32(p + 28);
    if (mode == REFUSE) return -1;
    if (mode == TOO_MANY) {
        for (size_t i = 0; i < max; i++) out[i] = {kOut1 + i, 1, PK_SG_WRITE};
        return (int)max;
    }
    if (mode == MANY) {
        for (size_t i = 0; i < kMany && i < max; i++) out[i] = {kOut1 + 32 * i, 8, PK_SG_WRITE};
        return (int)kMany;
    }
    if (mode == OVER_LIMIT) return (int)PK_SG_RANGES_LIMIT + 1;
    if (max < 2) return -1;
    out[0] = {rd32(p + 0), rd32(p + 4), PK_SG_WRITE | PK_SG_READ};
    out[1] = {rd32(p + 8), rd32(p + 12), mode == READ_ONLY ? PK_SG_READ : PK_SG_WRITE};
    if (mode == WRAP) out[1] = {0xFFFFFFFFFFFFFF00ull, 0x200, PK_SG_WRITE};
    return 2;
}

static int complete(const pk_job_args* a, const pk_job_io* io) {
    int st = pk_job_counter_dec(io, rd32(a->params + 16));
    if (st) return st;
    return pk_job_event_set(io, rd32(a->params + 20), (uint16_t)rd32(a->params + 24));
}
static int complete_nothing(const pk_job_args*, const pk_job_io*) { return PK_JOB_OK; }  // a completion never done
static int complete_stray(const pk_job_args* a, const pk_job_io* io) {                    // writes outside its outputs
    static const uint8_t one = 1;
    if (io->put(io->user, kBase + 0x9000, &one, 1)) return PK_JOB_EIO;
    return complete(a, io);
}

constexpr uint32_t kKey = 0x200000C8u;  // tag 0x20 (free for tests), local id 200
PK_NULL_ZERO_JOB(k_job, kKey, "Test.Audio", "job_200", 32, outputs, complete);
static const pk_null_zero_desc k_no_completion = {"Test.NoCompletion", outputs, nullptr};
static const pk_null_zero_desc k_no_outputs = {"Test.NoOutputs", nullptr, complete};
static const pk_null_zero_desc k_nothing = {"Test.Nothing", outputs, complete_nothing};
static const pk_null_zero_desc k_stray = {"Test.Stray", outputs, complete_stray};

static int run(const pk_null_zero_desc* nz, Guest& g, const Params& p, uint32_t key = kKey) {
    pk_job_args a{};
    a.key = key;
    a.params = p.b;
    a.params_size = sizeof p.b;
    g.allowed.clear();
    pk_sg_range r[PK_SG_MAX_RANGES + 1];
    int n = nz && nz->outputs_fn ? nz->outputs_fn(&a, r, PK_SG_MAX_RANGES + 1) : 0;
    for (int i = 0; i < n && i <= (int)PK_SG_MAX_RANGES; i++) g.allowed.push_back(r[i]);
    return pk_nz_run(nz, &a, &g.io);
}

int main() {
    {   // the normal case, through the registry and the macro-defined body
        pk_jobs_reset_for_tests();
        Guest g;
        CHECK("register", pk_nz_register(&k_job, &k_job_nz) == PK_JOBS_REG_OK);
        pk_jobs_freeze();
        const pk_job_desc* left[4];
        CHECK("listed as NULL_ZERO", pk_jobs_list_flags(PK_JOB_F_NULL_ZERO, left, 4) == 1 && left[0] == &k_job);
        CHECK("not listed as STOPGAP or NULL", pk_jobs_count_flags(PK_JOB_F_STOPGAP | PK_JOB_F_NULL) == 0);
        CHECK("counted as a placeholder for the M3 check", pk_jobs_count_flags(PK_JOB_F_PLACEHOLDERS) == 1);
        Params p = params(0x300, 0x40);
        g.allowed = {{kOut1, 0x300, PK_SG_WRITE}, {kOut2, 0x40, PK_SG_WRITE}};
        pk_job_args a{};
        a.key = kKey;
        a.params = p.b;
        a.params_size = sizeof p.b;
        CHECK("runs OK", pk_jobs_run(kKey, &a, &g.io) == PK_JOB_OK);
        CHECK("outputs zeroed", g.all(kOut1, 0x300, 0) && g.all(kOut2, 0x40, 0));
        CHECK("bytes around the outputs untouched", g.all(kOut1 - 0x10, 0x10, 0xAA) && g.all(kOut1 + 0x300, 0x10, 0xAA) &&
                                                     g.all(kOut2 + 0x40, 0x10, 0xAA));
        CHECK("completion signalled once", g.completed_once(3));
        CHECK("no put outside the outputs", g.outside_puts == 0);
#ifdef PK_NZ_PLANT
        CHECK("planted: a wrong expectation", g.get32(kCounter) == 3);
#endif
    }
    {   // a range bigger than one chunk
        Guest g;
        CHECK("large range OK", run(&k_job_nz, g, params(10000, 1)) == PK_JOB_OK);
        CHECK("large range zeroed in chunks", g.all(kOut1, 10000, 0) && g.puts == 3 + 1 && g.all(kOut1 + 10000, 4, 0xAA));
    }
    {   // must fail: a range without WRITE; nothing written, no completion
        Guest g;
        CHECK("range without WRITE refused", run(&k_job_nz, g, params(0x100, 0x40, READ_ONLY)) == PK_JOB_EINVAL);
        CHECK("  nothing written", g.puts == 0 && g.all(kOut1, 0x100, 0xAA));
        CHECK("  no completion", g.get32(kCounter) == 3 && g.flag_sets == 0);
        CHECK("  report names the key tt:llllll", g.log.find("Test.Audio (key 20:0000c8): output range 1") != std::string::npos &&
                                                  g.log.find("no WRITE right") != std::string::npos);
    }
    {   // must fail: the outputs callback returns -1
        Guest g;
        CHECK("refused parameter block", run(&k_job_nz, g, params(0x100, 0x40, REFUSE)) == PK_JOB_EINVAL);
        CHECK("  nothing written, no completion", g.puts == 0 && g.get32(kCounter) == 3 && g.flag_sets == 0);
        CHECK("  report", g.log.find("refused the parameter block") != std::string::npos);
    }
    {   // too many ranges, a wrapping range
        Guest g;
        CHECK("a callback that fills any room refused", run(&k_job_nz, g, params(1, 1, TOO_MANY)) == PK_JOB_EINVAL &&
              g.puts == 0 && g.log.find("named 33 ranges, then 34 when offered more room") != std::string::npos);
        Guest o;
        pk_job_args a{};
        const Params over = params(1, 1, OVER_LIMIT);
        a.key = kKey, a.params = over.b, a.params_size = sizeof over.b;
        CHECK("more ranges than a local store has words refused", pk_nz_run(&k_job_nz, &a, &o.io) == PK_JOB_EINVAL &&
              o.puts == 0 && o.log.find("named 65537 ranges, over the 65536 words") != std::string::npos);
        Guest h;
        CHECK("wrapping range refused", run(&k_job_nz, h, params(1, 1, WRAP)) == PK_JOB_EINVAL && h.puts == 0);
    }
    {   // 201 outputs: every one zeroed, the bytes between them kept
        Guest g;
        const Params p = params(1, 1, MANY);
        for (size_t i = 0; i < kMany; i++) g.allowed.push_back({kOut1 + 32 * i, 8, PK_SG_WRITE});
        pk_job_args a{};
        a.key = kKey, a.params = p.b, a.params_size = sizeof p.b;
        bool all = pk_nz_run(&k_job_nz, &a, &g.io) == PK_JOB_OK && g.puts == (int)kMany && g.outside_puts == 0;
        for (size_t i = 0; i < kMany; i++) all = all && g.all(kOut1 + 32 * i, 8, 0) && g.all(kOut1 + 32 * i + 8, 24, 0xAA);
        CHECK("201 outputs zeroed", all && g.completed_once(3));
    }
    {   // must fail: a missing completion, at registration and at run time
        pk_jobs_reset_for_tests();
        static const pk_job_desc d = {PK_JOB_ABI_VERSION, kKey + 1, "Test.NoCompletion", nullptr, k_job_body, 32, 0, 0,
                                      PK_JOB_F_NULL_ZERO};
        static const pk_job_desc plain = {PK_JOB_ABI_VERSION, kKey + 2, "Test.Plain", nullptr, k_job_body, 32, 0, 0, 0};
        CHECK("register refuses a NULL complete_fn", pk_nz_register(&d, &k_no_completion) == PK_JOBS_REG_BAD);
        CHECK("register refuses a NULL outputs_fn", pk_nz_register(&d, &k_no_outputs) == PK_JOBS_REG_BAD);
        CHECK("register refuses a job without the flag", pk_nz_register(&plain, &k_job_nz) == PK_JOBS_REG_BAD);
        CHECK("  nothing registered", pk_jobs_count() == 0);
        Guest g;
        CHECK("run refuses a NULL complete_fn", run(&k_no_completion, g, params(0x10, 0x10)) == PK_JOB_EINVAL &&
                                                g.puts == 0 && g.log.find("no completion declared") != std::string::npos);
        Guest h;
        CHECK("a completion that signals nothing runs", run(&k_nothing, h, params(0x10, 0x10)) == PK_JOB_OK);
        CHECK("  and the harness catches the missing completion", !h.completed_once(3));
    }
    {   // must fail: a write outside the declared ranges (the recording io refuses it)
        Guest g;
        CHECK("stray write refused", run(&k_stray, g, params(0x10, 0x10)) == PK_JOB_EIO);
        CHECK("  recorded as outside", g.outside_puts == 1 && g.all(0x9000 + kBase, 1, 0xAA));
        CHECK("  reported", g.log.find("Test.Stray (key 20:0000c8): completion failed") != std::string::npos);
    }
    {   // the completion's own errors come through: a counter already at zero, a put that fails
        Guest g;
        g.set32(kCounter, 0);
        CHECK("counter at zero is EPROTO", run(&k_job_nz, g, params(0x10, 0x10)) == PK_JOB_EPROTO &&
                                           g.get32(kCounter) == 0 && g.flag_sets == 0);
        Guest h;
        CHECK("an output outside guest memory is EIO", run(&k_job_nz, h, params(0x10, 0x10, NORMAL, 0x10)) == PK_JOB_EIO &&
                                                         h.get32(kCounter) == 3);
    }
    std::printf("NULLZERO checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
