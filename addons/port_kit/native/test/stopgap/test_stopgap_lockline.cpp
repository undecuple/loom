/* Host tests for the stopgap's lock-line stores under the line stripes (spurs/pk_stopgap.cpp, spurs/pk_lockline.*), on
 * synthetic guest memory held as 64-bit words with real atomic access (no game code or data):
 *   - each PUTLLC class: one doubleword (an 8-byte job header), a whole line (several headers), a writer of six words
 *     in three doublewords; and the trace counts by class;
 *   - a store into the reserved line between GETLLAR and a multi-doubleword PUTLLC: the PUTLLC fails and stores nothing;
 *   - a 32-bit store into either half of the doubleword at the moment of its 64-bit compare-and-swap: the PUTLLC fails
 *     and neither half of its value is stored;
 *   - a writer that skips the stripe and changes a later doubleword part way through a multi-doubleword store: fatal;
 *   - the stripe: a PUTLLC waits while another thread holds its line's stripe; a nested acquire or a release of a stripe not held prints its message and traps; every EA of a
 *     line maps to one stripe and neighbouring lines spread;
 *   - contention on a job array line: SPU AddJob-style one-header claims and AddJobList-style three-header fills,
 *     a PPU thread claiming slots by 64-bit CAS under the stripe, a consumer taking headers under the stripe, and a
 *     reader that never locks: every header is consumed exactly once, a fill is always consumed whole, no header is
 *     ever seen torn;
 *   - contention on a counter doubleword: SPU doubleword PUTLLCs raising both halves against PPU 32-bit CAS
 *     increments of each half without the stripe: both halves end exact.
 * Planted builds that must FAIL (the runner requires it): -DPK_STOPGAP_PLANT_UNLOCKED (stores without the stripe),
 * -DPK_STOPGAP_PLANT_PER_WORD (a doubleword stored as two word CASes), -DPK_STOPGAP_PLANT_NO_COMPARE (no line compare
 * under the stripe). */
#include "../../spurs/pk_lockline.h"
#include "../../spurs/pk_stopgap.h"

#include <fcntl.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <thread>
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

/* ------------------------------------------------------------------ guest memory of atomic doublewords ------------- */
static const uint64_t BASE = 0x40000, SIZE = 0x1000, LINE = BASE + 0x100, CTR = BASE + 0x200;

static uint64_t host_of(uint64_t be) /* a big-endian value as the host word holding its guest bytes */
{
    uint8_t b[8];
    for (int i = 0; i < 8; i++) b[i] = (uint8_t)(be >> (56 - 8 * i));
    uint64_t h;
    std::memcpy(&h, b, 8);
    return h;
}
static uint64_t be_of(uint64_t host)
{
    uint8_t b[8];
    std::memcpy(b, &host, 8);
    uint64_t v = 0;
    for (int i = 0; i < 8; i++) v = v << 8 | b[i];
    return v;
}

struct Guest {
    alignas(128) uint64_t dw[SIZE / 8];
    std::mutex log_mu;
    std::vector<std::string> lines;
    pk_job_io io{};
    /* single-threaded tests: run `hook` just before the hook_at-th compare-and-swap (1-based) */
    void (*hook)(Guest*) = nullptr;
    int hook_at = 0, cas_calls = 0;

    uint64_t* at(uint64_t ea) { return &dw[(ea - BASE) / 8]; }
    static bool inside(uint64_t ea, uint64_t n) { return ea >= BASE && ea + n <= BASE + SIZE && ea % 4 == 0 && n % 4 == 0; }
    void before_cas()
    {
        if (hook && ++cas_calls == hook_at) hook(this);
    }
    uint64_t get64(uint64_t ea) { return be_of(__atomic_load_n(at(ea), __ATOMIC_SEQ_CST)); }
    uint32_t get32(uint64_t ea)
    {
        const uint64_t d = get64(ea & ~7ull);
        return ea & 4 ? (uint32_t)d : (uint32_t)(d >> 32);
    }
    /* a 32-bit compare-and-swap of one half (what a PPU stwcx does without the stripe) */
    uint32_t cas32(uint64_t ea, uint32_t expect, uint32_t desired)
    {
        uint64_t* p = at(ea & ~7ull);
        uint64_t cur = __atomic_load_n(p, __ATOMIC_SEQ_CST);
        for (;;) {
            const uint64_t v = be_of(cur);
            const uint32_t half = ea & 4 ? (uint32_t)v : (uint32_t)(v >> 32);
            if (half != expect) return half;
            const uint64_t nv = ea & 4 ? (v & 0xFFFFFFFF00000000ull) | desired : (v & 0xFFFFFFFFull) | (uint64_t)desired << 32;
            if (__atomic_compare_exchange_n(p, &cur, host_of(nv), false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return expect;
        }
    }
    void set32(uint64_t ea, uint32_t v) /* a plain 32-bit store (stw) */
    {
        for (;;) {
            const uint32_t cur = get32(ea);
            if (cas32(ea, cur, v) == cur) return;
        }
    }
    bool cas64(uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* seen)
    {
        uint64_t e = host_of(expect);
        const bool ok = __atomic_compare_exchange_n(at(ea), &e, host_of(desired), false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
        *seen = be_of(e);
        return ok;
    }
    Guest()
    {
        std::memset(dw, 0, sizeof dw);
        io.user = this;
        io.get = [](void* u, void* dst, uint64_t ea, uint32_t n) -> int {
            Guest* g = (Guest*)u;
            if (!inside(ea, n)) return 1;
            for (uint32_t i = 0; i < n; i += 4) {
                const uint32_t w = g->get32(ea + i);
                const uint8_t b[4] = {(uint8_t)(w >> 24), (uint8_t)(w >> 16), (uint8_t)(w >> 8), (uint8_t)w};
                std::memcpy((uint8_t*)dst + i, b, 4);
            }
            return 0;
        };
        io.put = [](void* u, uint64_t ea, const void* src, uint32_t n) -> int {
            Guest* g = (Guest*)u;
            if (!inside(ea, n)) return 1;
            for (uint32_t i = 0; i < n; i += 4) {
                const uint8_t* b = (const uint8_t*)src + i;
                g->set32(ea + i, (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3]);
            }
            return 0;
        };
        io.atomic_cas_be32 = [](void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old) -> int {
            Guest* g = (Guest*)u;
            if (!inside(ea, 4)) return 1;
            g->before_cas();
            *old = g->cas32(ea, expect, desired);
            return 0;
        };
        io.atomic_cas_be64 = [](void* u, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old) -> int {
            Guest* g = (Guest*)u;
            if (!inside(ea, 8) || ea % 8) return 1;
            g->before_cas();
            g->cas64(ea, expect, desired, old);
            return 0;
        };
        io.log = [](void* u, const char* msg) {
            Guest* g = (Guest*)u;
            std::lock_guard<std::mutex> lk(g->log_mu);
            g->lines.push_back(msg);
        };
    }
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

static const pk_sg_range k_ranges[] = {{BASE, 0x800, PK_SG_READ | PK_SG_WRITE}};
static const pk_sg_desc k_desc{"Test.LockLine", 64 * 1024, 0x100, k_ranges, 1, nullptr};
static const uint32_t KEY = 0x200000CAu, LS = 0x1000;

/* A job array line: 14 slots of one 8-byte header {word0 = size/type (0 = empty), word1 = command list EA}, then at
 * 0x70 a doubleword whose high word counts the fills. A header here is {id, ~id}, so a torn one shows. */
static const unsigned SLOTS = 14, COUNT_DW = 14;
static void header(uint8_t* p, uint32_t id)
{
    w32(p, id);
    w32(p + 4, ~id);
}

/* ------------------------------------------------------------------ single-threaded cases --------------------------- */
static uint32_t g_mode, g_stat[4];

static int body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    cmd(sg, LS, LINE, PK_MFC_GETLLAR);
    pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
    switch (g_mode) {
    case 1: header(ls + 16, 0x80000001u); break;                                            /* one doubleword */
    case 2: header(ls + 0, 0x80000010u); header(ls + 8, 0x80000011u); header(ls + 40, 0x80000012u); break; /* line */
    case 3: for (unsigned w = 0; w < 6; w++) w32(ls + 4 * w, 0x60000000u + w); break;      /* six words, 3 dwords */
    case 4: /* a store into the reserved line (a doubleword the PUTLLC does not change), then a line update */
        ((Guest*)sg->io->user)->set32(LINE + 100, 0xC0FFEEu);
        header(ls + 0, 0x80000020u);
        header(ls + 8, 0x80000021u);
        break;
    case 5: header(ls + 16, 0x80000030u); break; /* one doubleword; the hook stores into one half at its CAS */
    case 6: header(ls + 0, 0x80000040u); header(ls + 8, 0x80000041u); break; /* the hook changes dword 1 at CAS 2 */
    }
    cmd(sg, LS, LINE, PK_MFC_PUTLLC);
    g_stat[0] = sg->status == PK_JOB_OK ? pk_sg_rdch(sg, PK_MFC_RdAtomicStat) : 0xDEAD;
    return PK_JOB_OK;
}

static int run(Guest& g, uint32_t mode, pk_sg_result* r = nullptr)
{
    pk_job_args a{};
    a.key = KEY;
    g_mode = mode;
    return pk_sg_run(&k_desc, &a, &g.io, body, r);
}

static void line_init(Guest& g)
{
    for (uint32_t w = 0; w < 32; w++) g.set32(LINE + 4 * w, w == 0 || w == 1 || w == 4 || w == 5 || w == 10 || w == 11 ? 0 : 0x100u + w);
}
static bool line_is_init(Guest& g, std::set<uint32_t> skip = {})
{
    for (uint32_t w = 0; w < 32; w++) {
        if (skip.count(w)) continue;
        const uint32_t want = w == 0 || w == 1 || w == 4 || w == 5 || w == 10 || w == 11 ? 0 : 0x100u + w;
        if (g.get32(LINE + 4 * w) != want) return false;
    }
    return true;
}

static void hook_low_half(Guest* g) { g->set32(LINE + 20, 0x51515151u); }
static void hook_high_half(Guest* g) { g->set32(LINE + 16, 0x52525252u); }
static void hook_dword1(Guest* g) { g->set32(LINE + 12, 0x53535353u); }

/* Runs fn in a child with stderr captured: the signal that ended it (0 for a clean exit) and what it printed. */
template <class F> static int fatal_child(F fn, std::string* err)
{
    int fds[2];
    if (pipe(fds) != 0) return -1;
    const pid_t pid = fork();
    if (pid == 0) {
        close(fds[0]);
        dup2(fds[1], 2);
        fn();
        _exit(0);
    }
    close(fds[1]);
    err->clear();
    char buf[512];
    for (ssize_t n; (n = read(fds[0], buf, sizeof buf)) > 0;) err->append(buf, (size_t)n);
    close(fds[0]);
    int ws = 0;
    waitpid(pid, &ws, 0);
    return WIFSIGNALED(ws) ? WTERMSIG(ws) : (WIFEXITED(ws) && WEXITSTATUS(ws) == 0 ? 0 : -1);
}

/* __builtin_trap: ud2 (SIGILL) on x86-64, brk (SIGTRAP) on arm64. Never SIGABRT: that would be a libc abort. */
static bool trapped(int sig) { return sig == SIGILL || sig == SIGTRAP; }

static void unit_cases()
{
    setenv("PK_STOPGAP_TRACE", "1", 1);
    {
        Guest g;
        line_init(g);
        const int st = run(g, 1);
        CHECK("doubleword.stored", st == PK_JOB_OK && g_stat[0] == 0 && g.get32(LINE + 16) == 0x80000001u &&
                                       g.get32(LINE + 20) == ~0x80000001u && line_is_init(g, {4, 5}));
        CHECK("doubleword.traced", g.logged("PUTLLC stored: none=0 word=0 doubleword=1 line=0; failed=0"));
    }
    {
        Guest g;
        line_init(g);
        const int st = run(g, 2);
        CHECK("line.three_headers_stored", st == PK_JOB_OK && g_stat[0] == 0 && g.get64(LINE) == 0x800000107FFFFFEFull &&
                                               g.get32(LINE + 8) == 0x80000011u && g.get32(LINE + 40) == 0x80000012u &&
                                               g.get32(LINE + 44) == ~0x80000012u && line_is_init(g, {0, 1, 2, 3, 10, 11}));
        CHECK("line.traced", g.logged("PUTLLC stored: none=0 word=0 doubleword=0 line=1; failed=0"));
    }
    {
        Guest g;
        line_init(g);
        bool words = true;
        const int st = run(g, 3);
        for (unsigned w = 0; w < 6; w++) words = words && g.get32(LINE + 4 * w) == 0x60000000u + w;
        CHECK("line.six_words_in_three_doublewords", st == PK_JOB_OK && g_stat[0] == 0 && words &&
                                                         line_is_init(g, {0, 1, 2, 3, 4, 5}));
    }
    {
        Guest g;
        line_init(g);
        const int st = run(g, 4);
        CHECK("line.store_after_getllar_fails_whole", st == PK_JOB_OK && g_stat[0] == PK_SG_ATOMIC_PUTLLC_FAILED &&
                                                          g.get32(LINE + 100) == 0xC0FFEEu && line_is_init(g, {25}));
        CHECK("line.failure_traced", g.logged("PUTLLC stored: none=0 word=0 doubleword=0 line=0; failed=1"));
    }
    {
        Guest g;
        line_init(g);
        g.hook = hook_low_half;
        g.hook_at = 1;
        const int st = run(g, 5);
        CHECK("doubleword.store_to_low_half_at_cas_fails_whole", st == PK_JOB_OK && g_stat[0] == PK_SG_ATOMIC_PUTLLC_FAILED &&
                                                                     g.get32(LINE + 16) == 0 && g.get32(LINE + 20) == 0x51515151u);
    }
    {
        Guest g;
        line_init(g);
        g.hook = hook_high_half;
        g.hook_at = 1;
        const int st = run(g, 5);
        CHECK("doubleword.store_to_high_half_at_cas_fails_whole", st == PK_JOB_OK && g_stat[0] == PK_SG_ATOMIC_PUTLLC_FAILED &&
                                                                      g.get32(LINE + 16) == 0x52525252u && g.get32(LINE + 20) == 0);
    }
    {
        Guest g;
        line_init(g);
        g.hook = hook_dword1;
        g.hook_at = 2;
        pk_sg_result r{};
        const int st = run(g, 6, &r);
        CHECK("line.writer_skipping_the_stripe_is_fatal",
              st == PK_JOB_EPROTO && g.logged("PUTLLC 0x40100 (key 20:0000ca): the doubleword at 0x40108 changed under the "
                                              "line lock after part of the update was stored"));
    }
    unsetenv("PK_STOPGAP_TRACE");
    {
        /* another thread holds the line's stripe: the PUTLLC must not store until it is released */
        Guest g;
        line_init(g);
        pk_lockline_acquire(LINE + 64);
        std::atomic<int> done{0};
        int st = -1;
        std::thread t([&] {
            st = run(g, 2);
            done = 1;
        });
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        const bool waited = !done && line_is_init(g);
        pk_lockline_release(LINE);
        t.join();
        CHECK("stripe.putllc_waits_for_the_holder", waited);
        CHECK("stripe.stored_after_release", st == PK_JOB_OK && g.get32(LINE + 40) == 0x80000012u);
    }
    {
        std::set<uint32_t> spread;
        bool same = true, range = true;
        for (uint64_t l = 0; l < 256; l++) {
            const uint64_t ea = 0x10000000ull + 128 * l;
            const uint32_t s = pk_lockline_stripe(ea);
            spread.insert(s);
            range = range && s < PK_LOCKLINE_STRIPES;
            for (uint64_t off = 4; off < 128; off += 4) same = same && pk_lockline_stripe(ea + off) == s;
        }
        CHECK("stripe.one_per_line", same && range);
        CHECK("stripe.neighbouring_lines_spread", spread.size() >= 150);
    }
    std::string msg;
    int sig = fatal_child([] { pk_lockline_acquire(LINE); pk_lockline_acquire(CTR); }, &msg); /* nested */
    CHECK("stripe.nested_acquire_traps", trapped(sig));
    CHECK("stripe.nested_acquire_names_itself", msg.find("pk_lockline: line 0x") == 0 &&
                                                msg.find("stripes never nest") != std::string::npos);
    sig = fatal_child([] { pk_lockline_release(LINE); }, &msg);                                   /* not held */
    CHECK("stripe.release_not_held_traps", trapped(sig));
    CHECK("stripe.release_not_held_names_itself", msg.find("which this thread does not hold") != std::string::npos);
    sig = fatal_child([] { pk_lockline_acquire(LINE); pk_lockline_release(LINE); }, &msg);       /* the good path */
    CHECK("stripe.acquire_release_exits_cleanly", sig == 0 && msg.empty());
}

/* ------------------------------------------------------------------ contention: a job array line -------------------- */
static const uint32_t ADDJOB_PER = 400, FILLS_PER = 150, PPU_CLAIMS = 400, FILL = 3;
static Guest* g_cg;
static thread_local uint32_t t_prod;
static thread_local std::vector<uint32_t>* t_made;
static std::atomic<int> g_busy{0};

static int addjob_body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    for (uint32_t seq = 0; seq < ADDJOB_PER;) {
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        unsigned slot = SLOTS;
        for (unsigned s = 0; s < SLOTS && slot == SLOTS; s++)
            if (r32(ls + 8 * s) == 0) slot = s;
        if (slot == SLOTS) { /* full: let the consumer run */
            std::this_thread::yield();
            continue;
        }
        const uint32_t id = 0x80000000u | t_prod << 24 | seq;
        header(ls + 8 * slot, id);
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        if (!(pk_sg_rdch(sg, PK_MFC_RdAtomicStat) & PK_SG_ATOMIC_PUTLLC_FAILED)) {
            t_made->push_back(id);
            seq++;
        }
        if (sg->status != PK_JOB_OK) return sg->status;
    }
    return PK_JOB_OK;
}

static int addjoblist_body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    for (uint32_t fill = 0; fill < FILLS_PER;) {
        cmd(sg, LS, LINE, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        unsigned slots[FILL], n = 0;
        for (unsigned s = 0; s < SLOTS && n < FILL; s++)
            if (r32(ls + 8 * s) == 0) slots[n++] = s;
        if (n < FILL) {
            std::this_thread::yield();
            continue;
        }
        uint32_t ids[FILL];
        for (unsigned i = 0; i < FILL; i++) {
            ids[i] = 0x80000000u | t_prod << 24 | fill << 2 | i;
            header(ls + 8 * slots[i], ids[i]);
        }
        w32(ls + 8 * COUNT_DW, r32(ls + 8 * COUNT_DW) + 1); /* the fill count, in the same store */
        cmd(sg, LS, LINE, PK_MFC_PUTLLC);
        if (!(pk_sg_rdch(sg, PK_MFC_RdAtomicStat) & PK_SG_ATOMIC_PUTLLC_FAILED)) {
            for (uint32_t id : ids) t_made->push_back(id);
            fill++;
        }
        if (sg->status != PK_JOB_OK) return sg->status;
    }
    return PK_JOB_OK;
}

static void contention_job_array()
{
    Guest g;
    g_cg = &g;
    enum { ADDJOB_A = 1, ADDJOB_B = 2, LIST_A = 3, LIST_B = 4, PPU = 5 };
    std::vector<uint32_t> made[6];
    int status[6] = {};
    g_busy = 5;
    std::vector<std::thread> ts;
    for (uint32_t p : {ADDJOB_A, ADDJOB_B, LIST_A, LIST_B})
        ts.emplace_back([p, &made, &status, &g] {
            t_prod = p;
            t_made = &made[p];
            pk_job_args a{};
            a.key = KEY;
            status[p] = pk_sg_run(&k_desc, &a, &g.io, p <= ADDJOB_B ? addjob_body : addjoblist_body, nullptr);
            g_busy--;
        });
    ts.emplace_back([&made, &g] { /* the PPU: a 64-bit CAS claim under the stripe, as stdcx does */
        for (uint32_t seq = 0; seq < PPU_CLAIMS;) {
            pk_lockline_acquire(LINE);
            bool claimed = false;
            for (unsigned s = 0; s < SLOTS && !claimed; s++) {
                uint64_t seen;
                const uint32_t id = 0x80000000u | (uint32_t)PPU << 24 | seq;
                if (g.get64(LINE + 8 * s) == 0 && g.cas64(LINE + 8 * s, 0, (uint64_t)id << 32 | (uint32_t)~id, &seen)) {
                    made[PPU].push_back(id);
                    claimed = true;
                }
            }
            pk_lockline_release(LINE);
            if (claimed) seq++;
            else std::this_thread::yield();
        }
        g_busy--;
    });
    std::atomic<bool> stop{false};
    std::atomic<uint32_t> torn{0}, reads{0};
    std::thread reader([&] { /* never locks: one 64-bit load per header */
        while (!stop) {
            for (unsigned s = 0; s < SLOTS; s++) {
                const uint64_t v = g.get64(LINE + 8 * s);
                if (v && (uint32_t)v != (uint32_t)~(uint32_t)(v >> 32)) torn++;
            }
            reads++;
        }
    });
    std::map<uint32_t, uint32_t> consumed; /* id -> scan */
    uint32_t dup = 0, cas_err = 0, scan = 0;
    for (;;) { /* the consumer: takes every header under the stripe */
        const bool last = g_busy == 0;
        pk_lockline_acquire(LINE);
        scan++;
        for (unsigned s = 0; s < SLOTS; s++) {
            const uint64_t v = g.get64(LINE + 8 * s);
            if (!v) continue;
            uint64_t seen;
            if (!g.cas64(LINE + 8 * s, v, 0, &seen)) cas_err++;
            if (!consumed.emplace((uint32_t)(v >> 32), scan).second) dup++;
            if ((uint32_t)v != (uint32_t)~(uint32_t)(v >> 32)) torn++;
        }
        pk_lockline_release(LINE);
        if (last) break;
        std::this_thread::yield();
    }
    stop = true;
    reader.join();
    for (auto& t : ts) t.join();
    std::multiset<uint32_t> produced;
    for (const auto& v : made) produced.insert(v.begin(), v.end());
    bool same = produced.size() == consumed.size();
    for (const auto& kv : consumed) same = same && produced.count(kv.first) == 1;
    std::map<uint32_t, std::set<uint32_t>> fill_scans; /* (producer, fill) -> scans its headers were taken in */
    for (const auto& kv : consumed) {
        const uint32_t p = kv.first >> 24 & 0x7F;
        if (p == LIST_A || p == LIST_B) fill_scans[kv.first & 0xFFFFFFFCu].insert(kv.second);
    }
    bool whole = fill_scans.size() == 2 * FILLS_PER;
    for (const auto& kv : fill_scans) whole = whole && kv.second.size() == 1;
    bool ok = true;
    for (int p = ADDJOB_A; p <= LIST_B; p++) ok = ok && status[p] == PK_JOB_OK;
    const uint32_t want = 2 * ADDJOB_PER + 2 * FILLS_PER * FILL + PPU_CLAIMS;
    std::printf("contention: job array: %zu headers made, %zu consumed in %u scans, expected %u; fills %u; %u unlocked "
                "reads, %u torn\n",
                produced.size(), consumed.size(), scan, want, g.get32(LINE + 8 * COUNT_DW), reads.load(), torn.load());
    CHECK("contention.every_header_consumed_once", ok && same && dup == 0 && produced.size() == want && cas_err == 0);
    CHECK("contention.fills_consumed_whole", whole && g.get32(LINE + 8 * COUNT_DW) == 2 * FILLS_PER);
    CHECK("contention.no_torn_header", torn == 0);
}

/* ------------------------------------------------------------------ contention: halves of one doubleword ------------ */
static const uint32_t SPU_INCS = 1500, PPU_INCS = 2500, START = 1000;

static int both_halves_body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    for (uint32_t done = 0; done < SPU_INCS;) {
        cmd(sg, LS, CTR, PK_MFC_GETLLAR);
        pk_sg_rdch(sg, PK_MFC_RdAtomicStat);
        w32(ls + 0, r32(ls + 0) + 1);
        w32(ls + 4, r32(ls + 4) + 1);
        cmd(sg, LS, CTR, PK_MFC_PUTLLC);
        if (!(pk_sg_rdch(sg, PK_MFC_RdAtomicStat) & PK_SG_ATOMIC_PUTLLC_FAILED)) done++;
        if (sg->status != PK_JOB_OK) return sg->status;
    }
    return PK_JOB_OK;
}

static void contention_halves()
{
    Guest g;
    g.set32(CTR, START);
    g.set32(CTR + 4, START);
    int status[2] = {};
    std::vector<std::thread> ts;
    for (int i = 0; i < 2; i++)
        ts.emplace_back([i, &status, &g] {
            pk_job_args a{};
            a.key = KEY;
            status[i] = pk_sg_run(&k_desc, &a, &g.io, both_halves_body, nullptr);
        });
    for (uint64_t half : {CTR, CTR + 4})
        ts.emplace_back([half, &g] { /* the PPU: 32-bit CAS increments of one half, without the stripe */
            for (uint32_t done = 0; done < PPU_INCS;) {
                const uint32_t cur = g.get32(half);
                if (g.cas32(half, cur, cur + 1) == cur) done++;
            }
        });
    for (auto& t : ts) t.join();
    const uint32_t want = START + 2 * SPU_INCS + PPU_INCS;
    std::printf("contention: halves: high %u, low %u, expected %u each\n", g.get32(CTR), g.get32(CTR + 4), want);
    CHECK("contention.both_halves_exact", status[0] == PK_JOB_OK && status[1] == PK_JOB_OK && g.get32(CTR) == want &&
                                              g.get32(CTR + 4) == want);
}

int main()
{
    unit_cases();
    contention_job_array();
    contention_halves();
    std::printf("%s %d/%d\n", g_ok == g_n ? "STOPGAP LOCKLINE PASS" : "STOPGAP LOCKLINE FAIL", g_ok, g_n);
    return g_ok == g_n ? 0 : 1;
}
