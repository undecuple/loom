/* Host tests for allow-lists of any length in the SPU stopgap adapter (spurs/pk_stopgap.cpp, spurs/pk_sg_ranges.hpp),
 * on synthetic bodies and synthetic guest memory. No game code or data.
 *   - a job over 201 instances (402 ranges, named out of order), hand-wrapped and lifted-style, alone and under a
 *     static list; one missing range of the 402 refused with its address, and what was written by then;
 *   - overlapping, nested and touching ranges, a gap, rights that change where two ranges touch, zero ranges;
 *   - the limit on the list; callbacks written for the 32-range room, asked exactly as before.
 * The runner also builds this file with each planted adapter fault and names the checks that must fail there. */
#include "../../devjobs/pk_memio.h"
#include "../../spurs/pk_stopgap.h"
#include "../../spurs/pk_stopgap_lifted.hpp"

#include <cstdio>
#include <cstring>
#include <string>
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

static const uint32_t N = 201, NONE = ~0u;
static const uint64_t IN = 0x100000, IN_STEP = 0x400, OUT = 0x400000, OUT_STEP = 0x100;
static const uint32_t IN_SIZE = 0x80, OUT_SIZE = 0x20;

static uint8_t in_byte(uint32_t i, uint32_t k) { return (uint8_t)(i * 7 + k * 3 + 1); }
static uint8_t out_byte(uint32_t i, uint32_t k) { return (uint8_t)(in_byte(i, k) ^ in_byte(i, k + OUT_SIZE) ^ 0x5A); }

static bool logged(const pkdev::MemIo& m, const std::string& needle)
{
    for (const auto& l : m.log())
        if (l.find(needle) != std::string::npos) return true;
    return false;
}

/* ------------------------------------------------------------------ the range callback under test ------------------ */
static std::vector<pk_sg_range> g_list;  /* what the job has */
static std::vector<size_t> g_rooms;      /* the room each call was offered */
static int whole_list(const pk_job_args*, pk_sg_range* out, size_t max)
{
    g_rooms.push_back(max);
    for (size_t i = 0; i < g_list.size() && i < max; i++) out[i] = g_list[i];
    return (int)g_list.size();
}
/* Written for the 32-range room: a longer list is refused by the callback itself. */
static int old_style(const pk_job_args* a, pk_sg_range* out, size_t max)
{
    const int n = whole_list(a, out, max);
    return n > (int)max ? -1 : n;
}
/* Names one more than the room, whatever the room. */
static int never_enough(const pk_job_args*, pk_sg_range*, size_t max)
{
    g_rooms.push_back(max);
    return (int)max + 1;
}

/* Two ranges per instance, named out of order (73 and N have no common factor); one range may be left out. */
static void instance_ranges(uint32_t no_read = NONE, uint32_t no_write = NONE)
{
    g_list.clear();
    for (uint32_t k = 0; k < N; k++) {
        const uint32_t i = k * 73 % N;
        if (i != no_write) g_list.push_back({OUT + i * OUT_STEP, OUT_SIZE, PK_SG_WRITE});
        if (i != no_read) g_list.push_back({IN + i * IN_STEP, IN_SIZE, PK_SG_READ});
    }
}

/* ------------------------------------------------------------------ bodies ----------------------------------------- */
/* Read every instance, then write every result. */
static void combine(uint8_t* ls)
{
    for (uint32_t i = 0; i < N; i++)
        for (uint32_t k = 0; k < OUT_SIZE; k++)
            ls[0x10000 + i * OUT_SIZE + k] = (uint8_t)(ls[0x1000 + i * IN_SIZE + k] ^ ls[0x1000 + i * IN_SIZE + OUT_SIZE + k] ^ 0x5A);
}
static int hand_instances(pk_stopgap* sg)
{
    for (uint32_t i = 0; i < N; i++)
        if (pk_sg_get(sg, 0x1000 + i * IN_SIZE, IN + i * IN_STEP, IN_SIZE)) return pk_sg_end(sg);
    combine(sg->ls);
    for (uint32_t i = 0; i < N; i++)
        if (pk_sg_put(sg, 0x10000 + i * OUT_SIZE, OUT + i * OUT_STEP, OUT_SIZE)) return pk_sg_end(sg);
    return PK_JOB_OK;
}

struct fake_spu_context {
    uint8_t ls[256 * 1024];
};
static void dma(uint32_t cmd, uint32_t lsa, uint64_t ea, uint32_t size)
{
    pk_stopgap* sg = pk_sg_current();
    pk_sg_wrch(sg, PK_MFC_LSA, lsa);
    pk_sg_wrch(sg, PK_MFC_EAH, (uint32_t)(ea >> 32));
    pk_sg_wrch(sg, PK_MFC_EAL, (uint32_t)ea);
    pk_sg_wrch(sg, PK_MFC_Size, size);
    pk_sg_wrch(sg, PK_MFC_Cmd, cmd);
}
static void lifted_instances(fake_spu_context* c)
{
    for (uint32_t i = 0; i < N; i++) dma(PK_MFC_GET, 0x1000 + i * IN_SIZE, IN + i * IN_STEP, IN_SIZE);
    combine(c->ls);
    for (uint32_t i = 0; i < N; i++) dma(PK_MFC_PUT, 0x10000 + i * OUT_SIZE, OUT + i * OUT_STEP, OUT_SIZE);
}

/* One copy, set by the test. */
static bool g_put;
static uint64_t g_ea;
static uint32_t g_size;
static int g_body_runs;
static int one_copy(pk_stopgap* sg)
{
    g_body_runs++;
    if (!g_size) return PK_JOB_OK;
    return (g_put ? pk_sg_put(sg, 0x1000, g_ea, g_size) : pk_sg_get(sg, 0x1000, g_ea, g_size)) ? pk_sg_end(sg) : PK_JOB_OK;
}

/* ------------------------------------------------------------------ helpers ---------------------------------------- */
static void fill(pkdev::MemIo& m)
{
    std::vector<uint8_t> b(IN_SIZE);
    for (uint32_t i = 0; i < N; i++) {
        for (uint32_t k = 0; k < IN_SIZE; k++) b[k] = in_byte(i, k);
        m.add_readable(IN + i * IN_STEP, b.data(), b.size());
    }
}
static bool results(const pkdev::MemIo& m, uint32_t count)
{
    if (m.writes().size() != (size_t)count * OUT_SIZE) return false;
    for (uint32_t i = 0; i < count; i++)
        for (uint32_t k = 0; k < OUT_SIZE; k++) {
            auto it = m.writes().find(OUT + i * OUT_STEP + k);
            if (it == m.writes().end() || it->second != out_byte(i, k)) return false;
        }
    return true;
}
static int run(pkdev::MemIo& m, const pk_sg_desc& d, bool lifted, pk_sg_body_fn body = hand_instances)
{
    pk_job_args a{};
    a.key = 9;
    g_rooms.clear();
    g_body_runs = 0;
    pk_sg_result r{};
    return lifted ? pk_sg_run_lifted<fake_spu_context>(&d, &a, m.io(), lifted_instances, nullptr, &r)
                  : pk_sg_run(&d, &a, m.io(), body, &r);
}
static const pk_sg_desc k_dynamic{"Test.Ranges", 0, 0x100, nullptr, 0, whole_list};

static bool copies(bool put, uint64_t ea, uint32_t size) /* one copy under g_list: allowed? */
{
    pkdev::MemIo m;
    std::vector<uint8_t> b(0x1000, 0x11);
    m.add_readable(IN, b.data(), b.size());
    g_put = put, g_ea = ea, g_size = size;
    const int st = run(m, k_dynamic, false, one_copy);
    if (st == PK_JOB_OK) return !put || m.writes().size() == size;
    if (st != PK_JOB_EIO || !m.writes().empty() || !logged(m, "outside allow-list")) std::printf("FAIL unexpected status %d\n", st), g_n++;
    return false;
}

/* ------------------------------------------------------------------ tests ------------------------------------------ */
static void test_instances(bool lifted)
{
    const std::string kind = lifted ? "lifted." : "hand.";
    {
        pkdev::MemIo m;
        fill(m);
        instance_ranges();
        const int st = run(m, k_dynamic, lifted);
        CHECK((kind + "201_instances").c_str(), st == PK_JOB_OK && m.misses() == 0 && results(m, N));
        CHECK((kind + "asked_twice").c_str(), g_rooms.size() == 2 && g_rooms[0] == PK_SG_MAX_RANGES && g_rooms[1] == 2 * N + 1);
    }
    {
        pkdev::MemIo m;
        fill(m);
        instance_ranges(137, NONE);
        const int st = run(m, k_dynamic, lifted);
        CHECK((kind + "missing_read_refused").c_str(), st == PK_JOB_EIO && m.writes().empty() &&
              logged(m, "get 0x122400 size 128 outside allow-list (read)"));
    }
    {   /* the 137 results before it are out, its own and the later ones are not */
        pkdev::MemIo m;
        fill(m);
        instance_ranges(NONE, 137);
        const int st = run(m, k_dynamic, lifted);
        CHECK((kind + "missing_write_refused").c_str(), st == PK_JOB_EIO && results(m, 137) &&
              logged(m, "put 0x408900 size 32 outside allow-list (write)"));
    }
    {
        static const pk_sg_range wide[] = {{IN, N * IN_STEP, PK_SG_READ}, {OUT, N * OUT_STEP, PK_SG_READ | PK_SG_WRITE}};
        static const pk_sg_range narrow[] = {{IN, N * IN_STEP, PK_SG_READ}, {OUT, 137 * OUT_STEP, PK_SG_WRITE}};
        const pk_sg_desc both{"Test.Both", 0, 0x100, wide, 2, whole_list}, cut{"Test.Cut", 0, 0x100, narrow, 2, whole_list};
        instance_ranges();
        pkdev::MemIo m, c;
        fill(m), fill(c);
        CHECK((kind + "under_a_static_list").c_str(), run(m, both, lifted) == PK_JOB_OK && results(m, N));
        CHECK((kind + "static_list_still_narrows").c_str(), run(c, cut, lifted) == PK_JOB_EIO && results(c, 137) &&
              logged(c, "put 0x408900 size 32 outside allow-list (write)"));
    }
}

static void test_shapes()
{
    /* a long range, a short one inside it, and one that overlaps its end */
    g_list = {{IN + 0x80, 0x100, PK_SG_READ}, {IN + 0x40, 0x20, PK_SG_READ}, {IN, 0x100, PK_SG_READ}};
    CHECK("overlap.past_a_nested_range", copies(false, IN + 0x50, 0x40));
    CHECK("overlap.across_both", copies(false, IN, 0x180));
    CHECK("overlap.one_byte_past", !copies(false, IN + 0x100, 0x81));
    CHECK("overlap.one_byte_before", !copies(false, IN - 1, 0x10));
    g_list = {{IN + 0x40, 0x40, PK_SG_READ}, {IN, 0x40, PK_SG_READ}};
    CHECK("touch.across", copies(false, IN, 0x80));
    CHECK("touch.one_byte_past", !copies(false, IN, 0x81));
    g_list = {{IN + 0x41, 0x3F, PK_SG_READ}, {IN, 0x40, PK_SG_READ}};
    CHECK("gap.one_byte_refused", !copies(false, IN, 0x80) && copies(false, IN + 0x41, 0x3F));
    g_list = {{IN, 0x40, PK_SG_READ | PK_SG_WRITE}, {IN + 0x40, 0x40, PK_SG_READ}};
    CHECK("touch.rights_kept_apart", copies(false, IN, 0x80) && copies(true, IN, 0x40) && !copies(true, IN, 0x41) &&
                                         !copies(true, IN + 0x40, 4));
    g_list = {{~0ull - 0xFF, 0x200, PK_SG_READ}, {IN, 0x40, PK_SG_READ}};
    CHECK("wrap.allows_nothing", !copies(false, 0x10, 4) && !copies(false, ~0ull - 0x7F, 4) && copies(false, IN, 0x40));
    /* the range ends at the last address but one; a copy from inside it that runs past the last address wraps to 0x80 */
    g_list = {{~0ull - 0xFF, 0xFF, PK_SG_WRITE}};
    CHECK("wrap.copy_refused", copies(true, ~0ull - 0xFF, 0x80) && !copies(true, ~0ull - 0x7F, 0x100));
    g_list.clear();
    CHECK("zero.nothing_allowed", !copies(false, IN, 4) && !copies(true, IN, 4) && g_rooms.size() == 1);
    CHECK("zero.a_body_without_copies_runs", copies(false, IN, 0) && g_body_runs == 1);
}

static void test_limits()
{
    const auto refused = [](const pk_sg_desc& d, const char* text) {
        pkdev::MemIo m;
        g_put = true, g_ea = IN, g_size = 4;
        return run(m, d, false, one_copy) == PK_JOB_EINVAL && g_body_runs == 0 && m.writes().empty() && logged(m, text);
    };
    g_list.assign(PK_SG_RANGES_LIMIT, {IN, 4, PK_SG_WRITE});
    CHECK("limit.at_it", copies(true, IN, 4));
    g_list.push_back({IN, 4, PK_SG_WRITE});
    CHECK("limit.over_it", refused(k_dynamic, "the allow-list callback named 65537 ranges, over the 65536 words of a local store") &&
                               g_rooms.size() == 1);
    const pk_sg_desc fixed{"Test.Static", 0, 0x100, g_list.data(), g_list.size(), nullptr};
    CHECK("limit.static_list", refused(fixed, "the allow-list named 65537 ranges"));
    const std::vector<pk_sg_range> two(2, {IN, 0x100, PK_SG_WRITE});
    g_list.resize(40000);
    const pk_sg_desc product{"Test.Product", 0, 0x100, two.data(), two.size(), whole_list};
    CHECK("limit.overlaps", refused(product, "the allow-list named 65537 ranges"));
    const pk_sg_desc growing{"Test.Growing", 0, 0x100, nullptr, 0, never_enough};
    CHECK("callback.never_enough_refused", refused(growing, "named 33 ranges, then 35 when offered more room") && g_rooms.size() == 2);

    const pk_sg_desc old{"Test.Old", 0, 0x100, nullptr, 0, old_style};
    g_list.assign(PK_SG_MAX_RANGES, {IN + 0x100, 4, PK_SG_WRITE});
    g_list[31].ea = IN;
    pkdev::MemIo m;
    g_put = true, g_ea = IN, g_size = 4;
    CHECK("old_callback.32_asked_once", run(m, old, false, one_copy) == PK_JOB_OK && m.writes().size() == 4 &&
                                            g_rooms == std::vector<size_t>{32});
    g_list.push_back({IN, 4, PK_SG_WRITE});
    CHECK("old_callback.33_refused_as_before", refused(old, "the allow-list callback refused the parameter block") &&
                                                   g_rooms == std::vector<size_t>{32});
}

int main()
{
    test_instances(false);
    test_instances(true);
    test_shapes();
    test_limits();
    std::printf("%s %d/%d\n", g_ok == g_n ? "RANGES PASS" : "RANGES FAIL", g_ok, g_n);
    return g_ok == g_n ? 0 : 1;
}
