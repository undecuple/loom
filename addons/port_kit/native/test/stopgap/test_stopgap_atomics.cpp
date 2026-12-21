/* Host tests for what interface decision 18 adds to the stopgap adapter (spurs/pk_stopgap.*), on synthetic guest
 * memory with real atomic word access (no game code or data):
 *   - the decrementer (counts down at 79.8 MHz), SPU_WrDec and channel 69 ignored, SPU_RdMachStat 0;
 *   - GETLLAR / PUTLLC / MFC_RdAtomicStat: a one-word update, a no-change update, no reservation, another line, a
 *     planted concurrent writer between GETLLAR and PUTLLC (must fail, the writer's value kept), a multi-word update
 *     through an io without atomic_cas_be64 (fatal, line unchanged), alignment and allow-list refusals, and the trace
 *     counts (the doubleword and line classes are in test_stopgap_lockline.cpp);
 *   - the print port exchange, its log line, and every out-of-order use;
 *   - must fail: PUTLLUC, PUTQLLUC, a signal read, an event-mask write, an atomic status read with nothing pending;
 *   - a fetch-and-decrement loop on one counter from 4 threads, against a "PPU" thread doing direct CAS increments:
 *     the final value must be exact (build with -fsanitize=thread too).
 * Build with -DPK_STOPGAP_PLANT for a planted wrong expectation (the runner requires that build to FAIL). */
#include "../../spurs/pk_stopgap.h"

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>
#include <mutex>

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

/* ------------------------------------------------------------------ guest memory with atomic words ----------------- */
static const uint64_t BASE = 0x40000, SIZE = 0x1000, LINE = BASE + 0x100, OTHER = BASE + 0x200, RO = BASE + 0x800;

struct Guest {
    alignas(128) uint32_t words[SIZE / 4]; /* big-endian bytes in each word, as the guest sees them */
    std::mutex log_mu;
    std::vector<std::string> lines;
    pk_job_io io{};

    static uint32_t* at(Guest* g, uint64_t ea) { return &g->words[(ea - BASE) / 4]; }
    static bool inside(uint64_t ea, uint64_t n) { return ea >= BASE && ea + n <= BASE + SIZE && ea % 4 == 0 && n % 4 == 0; }
    Guest()
    {
        std::memset(words, 0, sizeof words);
        io.user = this;
        io.get = [](void* u, void* dst, uint64_t ea, uint32_t n) -> int {
            if (!inside(ea, n)) return 1;
            for (uint32_t i = 0; i < n; i += 4) {
                const uint32_t w = __atomic_load_n(at((Guest*)u, ea + i), __ATOMIC_SEQ_CST);
                std::memcpy((uint8_t*)dst + i, &w, 4);
            }
            return 0;
        };
        io.put = [](void* u, uint64_t ea, const void* src, uint32_t n) -> int {
            if (!inside(ea, n)) return 1;
            for (uint32_t i = 0; i < n; i += 4) {
                uint32_t w;
                std::memcpy(&w, (const uint8_t*)src + i, 4);
                __atomic_store_n(at((Guest*)u, ea + i), w, __ATOMIC_SEQ_CST);
            }
            return 0;
        };
        io.atomic_cas_be32 = [](void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old) -> int {
            if (!inside(ea, 4)) return 1;
            uint32_t e = __builtin_bswap32(expect);
            const uint32_t d = __builtin_bswap32(desired);
            __atomic_compare_exchange_n(at((Guest*)u, ea), &e, d, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
            *old = __builtin_bswap32(e);
            return 0;
        };
        io.log = [](void* u, const char* msg) {
            Guest* g = (Guest*)u;
            std::lock_guard<std::mutex> lk(g->log_mu);
            g->lines.push_back(msg);
        };
    }
    uint32_t get(uint64_t ea) { return __builtin_bswap32(__atomic_load_n(at(this, ea), __ATOMIC_SEQ_CST)); }
    void set(uint64_t ea, uint32_t v) { __atomic_store_n(at(this, ea), __builtin_bswap32(v), __ATOMIC_SEQ_CST); }
    bool logged(const char* needle)
    {
        std::lock_guard<std::mutex> lk(log_mu);
        for (const auto& l : lines)
            if (l.find(needle) != std::string::npos) return true;
        return false;
    }
};

static uint32_t r32(const uint8_t* p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
static void w32(uint8_t* p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static void cmd(pk_stopgap* sg, uint32_t lsa, uint64_t ea, uint32_t op)
{
    pk_sg_wrch(sg, PK_MFC_LSA, lsa);
    pk_sg_wrch(sg, PK_MFC_EAH, (uint32_t)(ea >> 32));
    pk_sg_wrch(sg, PK_MFC_EAL, (uint32_t)ea);
    pk_sg_wrch(sg, PK_MFC_Size, 128);
    pk_sg_wrch(sg, PK_MFC_Cmd, op);
}

static const pk_sg_range k_ranges[] = {{BASE, 0x800, PK_SG_READ | PK_SG_WRITE}, {RO, 0x100, PK_SG_READ}};
static const pk_sg_desc k_desc{"Test.Atomic", 64 * 1024, 0x100, k_ranges, 2, nullptr};
static const uint32_t KEY = 0x200000C9u, LS = 0x1000;

/* One test body per mode; the body's observations go to g_seen. */
static uint32_t g_mode;
static Guest* g_guest;
static uint32_t g_seen[8];

static int body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    std::memset(g_seen, 0, sizeof g_seen);
    switch (g_mode) {
    case 0: { /* decrementer, ignored channels, machine status */
        g_seen[0] = pk_sg_rdch(sg, PK_SPU_RdDec);
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
        g_seen[1] = pk_sg_rdch(sg, PK_SPU_RdDec);
        pk_sg_wrch(sg, PK_SPU_WrDec, 12345);
        pk_sg_wrch(sg, PK_SPU_WrBookmark, 7);
        g_seen[2] = pk_sg_rdch(sg, PK_SPU_RdMachStat);
        g_seen[3] = pk_sg_rchcnt(sg, PK_SPU_RdDec) + pk_sg_rchcnt(sg, PK_SPU_WrDec) + pk_sg_rchcnt(sg, PK_SPU_RdMachStat) +
                    pk_sg_rchcnt(sg, PK_SPU_WrBookmark);
        return PK_JOB_OK;
    }
    case 1: /* GETLLAR, one word changed, PUTLLC */
        g_seen[0] = pk_sg_rchcnt(sg, PK_MFC_RdAtomicStat);
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        g_seen[1] = pk_sg_rchcnt(sg, PK_MFC_RdAtomicStat);
        g_seen[2] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        g_seen[3] = r32(ls + 20);
        w32(ls + 20, r32(ls + 20) + 1);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        g_seen[4] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        g_seen[5] = pk_sg_rchcnt(sg, PK_MFC_RdAtomicStat);
        return PK_JOB_OK;
    case 2: /* no word changed; then, without reading in between, the pending bits accumulate (GETLLAR | success) */
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        g_seen[0] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        g_seen[1] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        return PK_JOB_OK;
    case 3: /* PUTLLC without a reservation, then on another line than the one reserved */
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        g_seen[0] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        cmd(sg, LS, OTHER, PK_MFC_PUTLLC);
        g_seen[1] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        return PK_JOB_OK;
    case 4: /* a planted concurrent writer between GETLLAR and PUTLLC */
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        g_guest->set(LINE + 40, 0xC0FFEEu); /* the PPU stores into the reserved line */
        w32(ls + 12, 0x1234u);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        g_seen[0] = pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        return PK_JOB_OK;
    case 5: /* two words in two doublewords, and this io has no atomic_cas_be64: fatal */
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        w32(ls + 0, 1);
        w32(ls + 64, 2);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        return PK_JOB_OK;
    case 6: cmd(sg, LS + 4, LINE, PK_MFC_GETLLAR); return PK_JOB_OK;      /* LS not 128-aligned */
    case 7: cmd(sg, LS, LINE + 8, PK_MFC_GETLLAR); return PK_JOB_OK;      /* EA not 128-aligned */
    case 8: /* PUTLLC to a read-only line */
        cmd(sg, LS, RO, PK_MFC_GETLLAR);
        cmd(sg, LS, RO, PK_MFC_PUTLLC);
        return PK_JOB_OK;
    case 9: /* two prints */
        for (uint32_t i = 0; i < 2; i++) {
            pk_sg_wrch(sg, PK_SPU_WrOutMbox, 0x1234u + i);
            pk_sg_wrch(sg, PK_SPU_WrOutIntrMbox, 0x01000042u + i);
            g_seen[2 * i] = pk_sg_rchcnt(sg, PK_SPU_RdInMbox);
            g_seen[2 * i + 1] = pk_sg_rdch(sg, PK_SPU_RdInMbox);
        }
        return PK_JOB_OK;
    case 10: pk_sg_wrch(sg, PK_SPU_WrOutMbox, 1); pk_sg_wrch(sg, PK_SPU_WrOutMbox, 2); return PK_JOB_OK;
    case 11: pk_sg_rdch(sg, PK_SPU_RdInMbox); return PK_JOB_OK;
    case 12: /* the intr write, then the end of the job without reading the answer */
        pk_sg_wrch(sg, PK_SPU_WrOutMbox, 1);
        pk_sg_wrch(sg, PK_SPU_WrOutIntrMbox, 2);
        return PK_JOB_OK;
    case 13: cmd(sg, LS, LINE, PK_MFC_PUTLLUC); return PK_JOB_OK;
    case 14: cmd(sg, LS, LINE, PK_MFC_PUTQLLUC); return PK_JOB_OK;
    case 15: pk_sg_rdch(sg, PK_SPU_RdSigNotify1); return PK_JOB_OK;
    case 16: pk_sg_wrch(sg, PK_SPU_WrEventMask, 2); return PK_JOB_OK;
    case 17: pk_sg_rdch(sg, PK_MFC_RdAtomicStat); return PK_JOB_OK;
    case 18: /* for the trace: one no-change and one one-word PUTLLC */
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        w32(ls + 4, r32(ls + 4) ^ 1u);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        return PK_JOB_OK;
    }
    return PK_JOB_EINVAL;
}

static int run(Guest& g, uint32_t mode, pk_sg_result* r = nullptr)
{
    pk_job_args a{};
    a.key = KEY;
    g_mode = mode;
    g_guest = &g;
    return pk_sg_run(&k_desc, &a, &g.io, body, r);
}

static void line_init(Guest& g)
{
    for (uint32_t w = 0; w < 32; w++) g.set(LINE + 4 * w, 0x100u + w);
}
static bool line_is_init(Guest& g, int skip_word = -1)
{
    for (uint32_t w = 0; w < 32; w++)
        if ((int)w != skip_word && g.get(LINE + 4 * w) != 0x100u + w) return false;
    return true;
}

/* ------------------------------------------------------------------ contention ------------------------------------- */
static const uint32_t THREADS = 4, PER_THREAD = 2000, PPU_INCS = 3000, START = 100000;
static Guest* g_cg;
static uint32_t g_retries[THREADS];
static thread_local uint32_t t_index;

static int dec_body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    for (uint32_t done = 0; done < PER_THREAD;) {
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        w32(ls + 8, r32(ls + 8) - 1);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        if (pk_sg_rdch(sg, PK_MFC_RdAtomicStat) & PK_SG_ATOMIC_PUTLLC_FAILED) g_retries[t_index]++;
        else done++;
        if (sg->status != PK_JOB_OK) return sg->status;
    }
    return PK_JOB_OK;
}

static void test_contention()
{
    Guest g;
    g_cg = &g;
    line_init(g);
    g.set(LINE + 8, START);
    std::vector<std::thread> ts;
    int status[THREADS] = {};
    for (uint32_t i = 0; i < THREADS; i++)
        ts.emplace_back([i, &status, &g] {
            t_index = i;
            pk_job_args a{};
            a.key = KEY;
            status[i] = pk_sg_run(&k_desc, &a, &g.io, dec_body, nullptr);
        });
    ts.emplace_back([&g] { /* the PPU: direct CAS increments on the same word */
        for (uint32_t done = 0; done < PPU_INCS;) {
            const uint32_t cur = g.get(LINE + 8);
            uint32_t seen = 0;
            g.io.atomic_cas_be32(&g, LINE + 8, cur, cur + 1, &seen);
            if (seen == cur) done++;
        }
    });
    for (auto& t : ts) t.join();
    uint32_t retries = 0;
    bool ok = true;
    for (uint32_t i = 0; i < THREADS; i++) {
        retries += g_retries[i];
        ok = ok && status[i] == PK_JOB_OK;
    }
    const uint32_t want = START - THREADS * PER_THREAD + PPU_INCS;
#ifdef PK_STOPGAP_PLANT
    CHECK("planted: a wrong expectation", g.get(LINE + 8) == want + 1);
#endif
    std::printf("contention: final %u, expected %u, %u lost reservations retried\n", g.get(LINE + 8), want, retries);
    CHECK("contention.exact_sum", ok && g.get(LINE + 8) == want);
    CHECK("contention.rest_of_line_untouched", line_is_init(g, 2));
}

int main()
{
    {
        Guest g;
        const int st = run(g, 0);
        const uint32_t d1 = g_seen[0], d2 = g_seen[1];
        CHECK("decrementer.counts_down_from_all_ones", d1 > d2 && d1 > 0xFFFFFFFFu - PK_SG_DEC_HZ);
        CHECK("decrementer.about_79_8_mhz", d1 - d2 >= 2u * 79800u && d1 - d2 < 2u * PK_SG_DEC_HZ);
        CHECK("wrdec_bookmark_ignored_machstat_zero", st == PK_JOB_OK && g_seen[2] == 0 && g_seen[3] == 4);
    }
    {
        Guest g;
        line_init(g);
        const int st = run(g, 1);
        CHECK("getllar.status_and_counts", st == PK_JOB_OK && g_seen[0] == 0 && g_seen[1] == 1 &&
                                               g_seen[2] == PK_SG_ATOMIC_GETLLAR && g_seen[3] == 0x105u);
        CHECK("putllc.one_word_stored", g_seen[4] == 0 && g_seen[5] == 0 && g.get(LINE + 20) == 0x106u && line_is_init(g, 5));
    }
    {
        Guest g;
        line_init(g);
        CHECK("putllc.no_change_succeeds", run(g, 2) == PK_JOB_OK && g_seen[0] == 0 && g_seen[1] == PK_SG_ATOMIC_GETLLAR &&
                                               line_is_init(g));
    }
    {
        Guest g;
        line_init(g);
        CHECK("putllc.fails_without_a_reservation", run(g, 3) == PK_JOB_OK && g_seen[0] == PK_SG_ATOMIC_PUTLLC_FAILED &&
                                                         g_seen[1] == PK_SG_ATOMIC_PUTLLC_FAILED && line_is_init(g));
    }
    {
        Guest g;
        line_init(g);
        CHECK("putllc.planted_concurrent_writer_fails", run(g, 4) == PK_JOB_OK && g_seen[0] == PK_SG_ATOMIC_PUTLLC_FAILED &&
                                                             g.get(LINE + 40) == 0xC0FFEEu && g.get(LINE + 12) == 0x103u);
    }
    const struct {
        const char* name;
        uint32_t mode;
        int status;
        const char* text;
    } fatal[] = {
        {"refuse.putllc_two_doublewords_without_cas64", 5, PK_JOB_EUNSUPPORTED,
         "PUTLLC 0x40100 (key 20:0000c9) changes 2 words in 2 doublewords, and the io has no atomic_cas_be64"},
        {"refuse.getllar_ls_unaligned", 6, PK_JOB_EINVAL, "GETLLAR 0x40100 to LS 0x1004 is not a whole aligned"},
        {"refuse.getllar_ea_unaligned", 7, PK_JOB_EINVAL, "GETLLAR 0x40108"},
        {"refuse.putllc_read_only", 8, PK_JOB_EIO, "PUTLLC 0x40800 outside allow-list (read and write)"},
        {"refuse.print_twice", 10, PK_JOB_EUNSUPPORTED, "wrch 28 (SPU_WrOutMbox) value 0x2 outside a print exchange"},
        {"refuse.mbox_read_outside_print", 11, PK_JOB_EUNSUPPORTED, "rdch 29 (SPU_RdInMbox) outside a print exchange"},
        {"refuse.print_unfinished", 12, PK_JOB_EUNSUPPORTED, "left unfinished (after SPU_WrOutIntrMbox)"},
        {"refuse.putlluc", 13, PK_JOB_EUNSUPPORTED, "MFC command 0xb0 (PUTLLUC)"},
        {"refuse.putqlluc", 14, PK_JOB_EUNSUPPORTED, "MFC command 0xb8 (PUTQLLUC)"},
        {"refuse.signal_read", 15, PK_JOB_EUNSUPPORTED, "rdch 3 (SPU_RdSigNotify1)"},
        {"refuse.event_mask_write", 16, PK_JOB_EUNSUPPORTED, "wrch 1 (SPU_WrEventMask)"},
        {"refuse.atomic_status_none_pending", 17, PK_JOB_EUNSUPPORTED, "with no atomic command pending"},
    };
    for (const auto& f : fatal) {
        Guest g;
        line_init(g);
        pk_sg_result r{};
        const int st = run(g, f.mode, &r);
        CHECK(f.name, st == f.status && r.status == f.status && g.logged(f.text) && g.logged("stopgap Test.Atomic: ") &&
                          line_is_init(g));
    }
    {
        Guest g;
        const int st = run(g, 9);
        CHECK("print.two_exchanges_answer_zero", st == PK_JOB_OK && g_seen[0] == 1 && g_seen[1] == 0 && g_seen[2] == 1 &&
                                                     g_seen[3] == 0);
        CHECK("print.logged", g.logged("stopgap Test.Atomic (key 20:0000c9): spu print: port 1 data0 0x000042 data1 0x00001234") &&
                                  g.logged("port 1 data0 0x000043 data1 0x00001235"));
    }
    {
        setenv("PK_STOPGAP_TRACE", "1", 1);
        Guest g;
        line_init(g);
        const int st = run(g, 18);
        CHECK("trace.putllc_by_changed_words", st == PK_JOB_OK && g.logged("PUTLLC stored: none=1 word=1 doubleword=0 line=0; failed=0"));
        unsetenv("PK_STOPGAP_TRACE");
    }
    test_contention();
    std::printf("%s %d/%d\n", g_ok == g_n ? "STOPGAP ATOMICS PASS" : "STOPGAP ATOMICS FAIL", g_ok, g_n);
    return g_ok == g_n ? 0 : 1;
}
