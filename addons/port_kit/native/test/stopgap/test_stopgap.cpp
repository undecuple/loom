/* Host tests for the SPU stopgap adapter (spurs/pk_stopgap.h, spurs/pk_stopgap_lifted.hpp) on synthetic bodies
 * and synthetic guest memory (devjobs MemIo). No game code or data.
 *   - a hand-wrapped body on an LS buffer (get, transform, put; list get and put);
 *   - a lifted-style body that reaches the outside only through spu_rdch / spu_wrch / spu_rchcnt on a fake lifter
 *     context, forwarded to the adapter the way a title's forwarding unit does;
 *   - every refusal: outside the allow-list, a write to a read-only range, the 16 KiB limit, a stall-and-notify
 *     element, and each channel and command the adapter does not translate (signals, events, mailboxes outside a
 *     print exchange, an unfinished print, an atomic status read with nothing pending, PUTLLUC, PUTQLLUC, SNDSIG,
 *     stall acknowledgement). The channels decision 18 allows are tested in test_stopgap_atomics.cpp.
 * Build with -DPK_STOPGAP_PLANT for the planted failing check (the runner requires that build to FAIL). */
#include "../../devjobs/pk_memio.h"
#include "../../spu_rt/pk_be.h"
#include "../../spurs/pk_job_registry.h"
#include "../../spurs/pk_stopgap.h"
#include "../../spurs/pk_stopgap_lifted.hpp"

#include <cstdio>
#include <cstdlib>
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

static void w32(uint8_t* p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}
static uint32_t r32(const uint8_t* p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }

/* Guest written word at ea (from MemIo's byte writes), or `dflt` when a byte was not written. */
static uint32_t written32(const pkdev::MemIo& m, uint64_t ea, uint32_t dflt = 0xDEADBEEFu)
{
    uint8_t b[4];
    for (int i = 0; i < 4; i++) {
        auto it = m.writes().find(ea + i);
        if (it == m.writes().end()) return dflt;
        b[i] = it->second;
    }
    return r32(b);
}
static bool logged(const pkdev::MemIo& m, const char* needle)
{
    for (const auto& l : m.log())
        if (l.find(needle) != std::string::npos) return true;
    return false;
}

/* Guest layout of the tests: SRC readable, DST writable, RO readable and must not be written. */
static const uint64_t SRC = 0x10000, DST = 0x20000, RO = 0x30000;
static const uint32_t PARAMS_LSA = 0x100;

static void fill_src(pkdev::MemIo& m, uint32_t n)
{
    std::vector<uint8_t> b(n * 4);
    for (uint32_t i = 0; i < n; i++) w32(&b[4 * i], 0x01000000u * i + 3u * i + 7u);
    m.add_readable(SRC, b.data(), b.size());
    std::vector<uint8_t> ro(64, 0x5A);
    m.add_readable(RO, ro.data(), ro.size());
}
static uint32_t expect_word(uint32_t i) { return (0x01000000u * i + 3u * i + 7u) * 3u + 1u; }

/* ------------------------------------------------------------------ hand-wrapped body ------------------------------ */
/* params (BE): src ea, dst ea, count (u32 words, <= 4096), op (0 = triple-plus-one, 1 = put to RO, 2 = oversized get,
 * 3 = get outside, 4 = list round trip, 5 = list with stall bit) */
static int hand_body(pk_stopgap* sg)
{
    const uint8_t* p = sg->ls + sg->desc->params_lsa;
    const uint32_t src = r32(p), dst = r32(p + 4), n = r32(p + 8), op = r32(p + 12);
    const uint32_t buf = 0x1000;
    switch (op) {
    case 0:
        if (pk_sg_get(sg, buf, src, n * 4)) return pk_sg_end(sg);
        for (uint32_t i = 0; i < n; i++) w32(sg->ls + buf + 4 * i, r32(sg->ls + buf + 4 * i) * 3u + 1u);
        if (pk_sg_put(sg, buf, dst, n * 4)) return pk_sg_end(sg);
        return PK_JOB_OK;
    case 1: return pk_sg_put(sg, buf, RO, 16) ? pk_sg_end(sg) : PK_JOB_OK;
    case 2: return pk_sg_get(sg, buf, src, PK_SG_MAX_DMA + 16) ? pk_sg_end(sg) : PK_JOB_OK;
    case 3: return pk_sg_get(sg, buf, src - 16, 16) ? pk_sg_end(sg) : PK_JOB_OK;
    case 4: case 5: {
        /* three elements: 20 bytes at src+4 (EA low nibble 4), 8 bytes at src+64, 36 bytes at src+128 */
        const uint32_t list = 0x800;
        const uint32_t sizes[3] = {20, 8, 36}, offs[3] = {4, 64, 128};
        for (int e = 0; e < 3; e++) {
            w32(sg->ls + list + 8 * e, sizes[e] | (op == 5 && e == 1 ? 0x80000000u : 0u));
            w32(sg->ls + list + 8 * e + 4, src + offs[e]);
        }
        if (pk_sg_getl(sg, buf, 0, list, 24)) return pk_sg_end(sg);
        /* put the same elements back out to dst, same layout */
        for (int e = 0; e < 3; e++) w32(sg->ls + list + 8 * e + 4, dst + offs[e]);
        if (pk_sg_putl(sg, buf, 0, list, 24)) return pk_sg_end(sg);
        return PK_JOB_OK;
    }
    }
    return PK_JOB_EINVAL;
}

static const pk_sg_range k_ranges[] = {{SRC, 0x4000, PK_SG_READ}, {DST, 0x4000, PK_SG_READ | PK_SG_WRITE},
                                       {RO, 64, PK_SG_READ}};
static const pk_sg_desc k_hand{"Test.Hand", 0, PARAMS_LSA, k_ranges, 3, nullptr};

static int run_hand(pkdev::MemIo& m, uint32_t n, uint32_t op, pk_sg_result* r, const pk_sg_desc* d = &k_hand)
{
    uint8_t params[16];
    w32(params, (uint32_t)SRC);
    w32(params + 4, (uint32_t)DST);
    w32(params + 8, n);
    w32(params + 12, op);
    pk_job_args a{};
    a.key = 1;
    a.params = params;
    a.params_size = 16;
    return pk_sg_run(d, &a, m.io(), hand_body, r);
}

static void test_hand()
{
    {
        pkdev::MemIo m;
        fill_src(m, 64);
        pk_sg_result r{};
        const int st = run_hand(m, 64, 0, &r);
        bool all = st == PK_JOB_OK && m.misses() == 0;
        for (uint32_t i = 0; i < 64; i++) all = all && written32(m, DST + 4 * i) == expect_word(i);
#ifdef PK_STOPGAP_PLANT
        all = all && written32(m, DST) == expect_word(0) + 1u; /* planted: a wrong expectation must fail */
#endif
        CHECK("hand.get_transform_put", all);
        CHECK("hand.writes_only_dst", m.writes().size() == 64 * 4 && m.writes().begin()->first == DST);
    }
    {
        pkdev::MemIo m;
        fill_src(m, 64);
        pk_sg_result r{};
        const int st = run_hand(m, 0, 4, &r);
        /* CBEA list rule: element 0 lands at (0x1000 & ~15) | 4 = 0x1004, then the LS address advances by
         * round16(20) = 32 to 0x1020; element 1 (EA low nibble 0) at 0x1020, advance 16 to 0x1030; element 2 at 0x1030.
         * The put walks the same rule, so dst gets back exactly the three source spans. */
        bool same = st == PK_JOB_OK && m.misses() == 0;
        const uint32_t sizes[3] = {20, 8, 36}, offs[3] = {4, 64, 128};
        size_t bytes = 0;
        for (int e = 0; e < 3; e++)
            for (uint32_t k = 0; k < sizes[e]; k += 4) {
                const uint32_t i = (offs[e] + k) / 4;
                same = same && written32(m, DST + offs[e] + k) == 0x01000000u * i + 3u * i + 7u;
                bytes += 4;
            }
        CHECK("hand.list_round_trip", same && m.writes().size() == bytes);
    }
    struct Refusal {
        const char* name;
        uint32_t op;
        int status;
        const char* text;
    } refusals[] = {
        {"hand.refuse_write_to_read_only", 1, PK_JOB_EIO, "put 0x30000 size 16 outside allow-list (write)"},
        {"hand.refuse_over_16k", 2, PK_JOB_EINVAL, "over the 16 KiB DMA limit"},
        {"hand.refuse_outside_list", 3, PK_JOB_EIO, "get 0xfff0 size 16 outside allow-list (read)"},
        {"hand.refuse_stall_and_notify", 5, PK_JOB_EUNSUPPORTED, "element 1 sets stall-and-notify"},
    };
    for (const Refusal& f : refusals) {
        pkdev::MemIo m;
        fill_src(m, 64);
        pk_sg_result r{};
        const int st = run_hand(m, 0, f.op, &r);
        const bool nothing_written = f.op == 5 || m.writes().empty();
        CHECK(f.name, st == f.status && r.status == f.status && logged(m, f.text) && nothing_written &&
                          std::strstr(r.report, "stopgap Test.Hand: ") == r.report);
    }
    {
        pkdev::MemIo m;
        fill_src(m, 64);
        static const pk_sg_desc none{"Test.None", 0, PARAMS_LSA, nullptr, 0, nullptr};
        CHECK("hand.no_ranges_allows_nothing", run_hand(m, 4, 0, nullptr, &none) == PK_JOB_EIO && m.writes().empty());
    }
    {
        pkdev::MemIo m;
        /* 16 bytes of params at 0x38 end at 0x48, past a 64-byte LS: pk_sg_begin refuses before the body runs */
        static const pk_sg_desc tiny{"Test.Tiny", 64, 0x38, k_ranges, 3, nullptr};
        pk_sg_result r{};
        CHECK("hand.params_must_fit_ls", run_hand(m, 4, 0, &r, &tiny) == PK_JOB_EINVAL &&
                                              std::strstr(r.report, "does not fit LS at 0x38") != nullptr);
    }
}

/* ------------------------------------------------------------------ allow-list callback ---------------------------- */
static int ranges_from_params(const pk_job_args* a, pk_sg_range* out, size_t max)
{
    if (a->params_size < 16 || max < 1) return -1;
    const uint8_t* p = (const uint8_t*)a->params;
    if (r32(p + 12) == 99) return -1;                  /* op 99: an unusable parameter block */
    out[0] = pk_sg_range{SRC + 0x40, 0x100, PK_SG_READ}; /* narrower than the static SRC range */
    out[1] = pk_sg_range{DST, 0x10, PK_SG_READ | PK_SG_WRITE};
    out[2] = pk_sg_range{RO, 64, PK_SG_READ | PK_SG_WRITE}; /* the static list keeps RO read-only */
    (void)r32(p);
    return 3;
}

static int cb_body(pk_stopgap* sg)
{
    const uint32_t op = r32(sg->ls + PARAMS_LSA + 12);
    if (op == 10) return pk_sg_get(sg, 0x1000, SRC + 0x40, 0x100) ? pk_sg_end(sg) : PK_JOB_OK;
    if (op == 11) return pk_sg_get(sg, 0x1000, SRC, 16) ? pk_sg_end(sg) : PK_JOB_OK;      /* static yes, dynamic no */
    if (op == 12) return pk_sg_put(sg, 0x1000, DST + 0x10, 4) ? pk_sg_end(sg) : PK_JOB_OK; /* past the dynamic DST */
    if (op == 13) return pk_sg_put(sg, 0x1000, RO, 4) ? pk_sg_end(sg) : PK_JOB_OK;         /* rights ANDed */
    if (op == 14) return pk_sg_put(sg, 0x1000, DST + 0xC, 4) ? pk_sg_end(sg) : PK_JOB_OK;
    return PK_JOB_EINVAL;
}

static void test_callback()
{
    static const pk_sg_desc d{"Test.Callback", 0, PARAMS_LSA, k_ranges, 3, ranges_from_params};
    const struct {
        const char* name;
        uint32_t op;
        int status;
    } cases[] = {{"callback.inside_both", 10, PK_JOB_OK}, {"callback.static_only_refused", 11, PK_JOB_EIO},
                 {"callback.past_dynamic_refused", 12, PK_JOB_EIO}, {"callback.rights_anded", 13, PK_JOB_EIO},
                 {"callback.write_inside_both", 14, PK_JOB_OK}, {"callback.unusable_params", 99, PK_JOB_EINVAL}};
    for (const auto& c : cases) {
        pkdev::MemIo m;
        fill_src(m, 256);
        uint8_t params[16] = {};
        w32(params + 12, c.op);
        pk_job_args a{};
        a.key = 2;
        a.params = params;
        a.params_size = 16;
        CHECK(c.name, pk_sg_run(&d, &a, m.io(), cb_body, nullptr) == c.status);
    }
}

/* ------------------------------------------------------------------ lifted-style body ------------------------------ */
/* A fake lifter context: what a ps3recomp SPU lift takes (register file plus local store). The adapter only needs `ls`. */
typedef union {
    uint32_t u32[4];
    uint8_t u8[16];
} u128;
struct fake_spu_context {
    u128 gpr[128];
    uint32_t pc;
    uint8_t ls[256 * 1024];
};

/* The title's forwarding unit: the preferred slot is word 0. */
static u128 spu_rdch(fake_spu_context*, uint32_t ch)
{
    u128 v{};
    v.u32[0] = pk_sg_rdch(pk_sg_current(), ch);
    return v;
}
static void spu_wrch(fake_spu_context*, uint32_t ch, u128 v) { pk_sg_wrch(pk_sg_current(), ch, v.u32[0]); }
static uint32_t spu_rchcnt(fake_spu_context*, uint32_t ch) { return pk_sg_rchcnt(pk_sg_current(), ch); }
static u128 word(uint32_t x)
{
    u128 v{};
    v.u32[0] = x;
    return v;
}

static int g_after_fatal; /* set by code that must not run after a fatal report */

static void mfc(fake_spu_context* c, uint32_t lsa, uint64_t ea, uint32_t size, uint32_t tag, uint32_t cmd)
{
    spu_wrch(c, PK_MFC_LSA, word(lsa));
    spu_wrch(c, PK_MFC_EAH, word((uint32_t)(ea >> 32)));
    spu_wrch(c, PK_MFC_EAL, word((uint32_t)ea));
    spu_wrch(c, PK_MFC_Size, word(size));
    spu_wrch(c, PK_MFC_TagID, word(tag));
    spu_wrch(c, PK_MFC_Cmd, word(cmd));
}
static void wait_tag(fake_spu_context* c, uint32_t tag)
{
    spu_wrch(c, PK_MFC_WrTagMask, word(1u << tag));
    spu_wrch(c, PK_MFC_WrTagUpdate, word(2));
    while ((spu_rdch(c, PK_MFC_RdTagStat).u32[0] & (1u << tag)) == 0) {
    }
}

/* r3 preferred slot = the mode, r4 = the word count; set by prepare(). Modes 1 and up must end in a fatal report. */
static void lifted_entry(fake_spu_context* c)
{
    const uint32_t mode = c->gpr[3].u32[0], n = c->gpr[4].u32[0];
    const uint32_t src = r32(c->ls + PARAMS_LSA), dst = r32(c->ls + PARAMS_LSA + 4);
    switch (mode) {
    case 0: /* GETB, wait, transform, PUTF, SYNC, wait; a list get and put back through channels too */
        if (spu_rchcnt(c, PK_MFC_Cmd) == 0) return;
        mfc(c, 0x2000, src, n * 4, 5, PK_MFC_GETB);
        wait_tag(c, 5);
        for (uint32_t i = 0; i < n; i++) w32(c->ls + 0x2000 + 4 * i, r32(c->ls + 0x2000 + 4 * i) * 3u + 1u);
        mfc(c, 0x2000, dst, n * 4, 6, PK_MFC_PUTF);
        mfc(c, 0, 0, 0, 0, PK_MFC_SYNC);
        wait_tag(c, 6);
        w32(c->ls + 0x800, 16);
        w32(c->ls + 0x804, (uint32_t)src + 0x200);
        w32(c->ls + 0x808, 8);
        w32(c->ls + 0x80C, (uint32_t)src + 0x300);
        mfc(c, 0x4000, 0x800, 16, 7, PK_MFC_GETL); /* list commands: EAL is the list's LS address */
        w32(c->ls + 0x804, (uint32_t)dst + 0x200);
        w32(c->ls + 0x80C, (uint32_t)dst + 0x300);
        mfc(c, 0x4000, 0x800, 16, 7, PK_MFC_PUTLB);
        if (spu_rdch(c, PK_MFC_RdListStallStat).u32[0] != PK_SG_TAGS_COMPLETE) return;
        g_after_fatal = 2; /* reached the end */
        return;
    case 1: spu_rdch(c, PK_SPU_RdInMbox); break;
    case 2: spu_wrch(c, PK_SPU_WrOutMbox, word(1)); break;
    case 3: spu_wrch(c, PK_SPU_WrOutIntrMbox, word(1)); break;
    case 4: spu_rdch(c, PK_SPU_RdSigNotify1); break;
    case 5: spu_rdch(c, PK_SPU_RdDec); break;
    case 6: spu_wrch(c, PK_SPU_WrDec, word(1000)); break;
    case 7: spu_rdch(c, PK_SPU_RdEventStat); break;
    case 8: spu_wrch(c, PK_SPU_WrEventMask, word(2)); break;
    case 9: mfc(c, 0x3000, DST, 128, 0, PK_MFC_PUTQLLUC); break;
    case 11: mfc(c, 0x3000, DST, 128, 0, PK_MFC_PUTLLUC); break;
    case 12: spu_rdch(c, PK_MFC_RdAtomicStat); break;
    case 13: mfc(c, 0, DST, 4, 0, PK_MFC_SNDSIG); break;
    case 14: spu_wrch(c, PK_MFC_WrListStallAck, word(7)); break;
    case 15: mfc(c, 0x2000, RO + 64, 16, 1, PK_MFC_GET); break;
    case 16: /* a list element with stall-and-notify set */
        w32(c->ls + 0x800, 0x80000000u | 16);
        w32(c->ls + 0x804, (uint32_t)src);
        mfc(c, 0x4000, 0x800, 8, 7, PK_MFC_GETL);
        break;
    case 17: spu_rchcnt(c, PK_SPU_RdInMbox); break;
    case 18: spu_rdch(c, PK_MFC_RdTagMask); break;
    }
    g_after_fatal = 1;
}

static uint32_t g_mode;
static void prepare(fake_spu_context* c, pk_stopgap*, const pk_job_args*)
{
    c->gpr[3] = word(g_mode);
    c->gpr[4] = word(48);
}

static const pk_sg_range k_lifted_ranges[] = {{SRC, 0x4000, PK_SG_READ}, {DST, 0x4000, PK_SG_READ | PK_SG_WRITE},
                                              {RO, 64, PK_SG_READ}};
static const pk_sg_desc k_lifted{"Test.Lifted", 0, PARAMS_LSA, k_lifted_ranges, 3, nullptr};

static int run_lifted(pkdev::MemIo& m, uint32_t mode, pk_sg_result* r)
{
    uint8_t params[8];
    w32(params, (uint32_t)SRC);
    w32(params + 4, (uint32_t)DST);
    pk_job_args a{};
    a.key = 3;
    a.params = params;
    a.params_size = 8;
    g_mode = mode;
    g_after_fatal = 0;
    return pk_sg_run_lifted<fake_spu_context>(&k_lifted, &a, m.io(), lifted_entry, prepare, r);
}

static void test_lifted()
{
    {
        pkdev::MemIo m;
        fill_src(m, 256);
        pk_sg_result r{};
        const int st = run_lifted(m, 0, &r);
        bool all = st == PK_JOB_OK && m.misses() == 0 && g_after_fatal == 2;
        for (uint32_t i = 0; i < 48; i++) all = all && written32(m, DST + 4 * i) == expect_word(i);
        for (uint32_t k = 0; k < 16; k += 4) all = all && written32(m, DST + 0x200 + k) == 0x01000000u * ((0x200 + k) / 4) + 3u * ((0x200 + k) / 4) + 7u;
        for (uint32_t k = 0; k < 8; k += 4) all = all && written32(m, DST + 0x300 + k) == 0x01000000u * ((0x300 + k) / 4) + 3u * ((0x300 + k) / 4) + 7u;
        CHECK("lifted.dma_through_channels", all && m.writes().size() == 48 * 4 + 16 + 8);
        CHECK("lifted.current_cleared", pk_sg_current() == nullptr);
    }
    const struct {
        const char* name;
        uint32_t mode;
        int status;
        const char* text;
    } fatal[] = {
        {"lifted.refuse_in_mbox_outside_print", 1, PK_JOB_EUNSUPPORTED, "rdch 29 (SPU_RdInMbox) outside a print exchange"},
        {"lifted.refuse_out_intr_mbox_first", 3, PK_JOB_EUNSUPPORTED,
         "wrch 30 (SPU_WrOutIntrMbox) value 0x1 outside a print exchange"},
        {"lifted.refuse_signal", 4, PK_JOB_EUNSUPPORTED, "rdch 3 (SPU_RdSigNotify1)"},
        {"lifted.refuse_event_status", 7, PK_JOB_EUNSUPPORTED, "rdch 0 (SPU_RdEventStat)"},
        {"lifted.refuse_event_mask", 8, PK_JOB_EUNSUPPORTED, "wrch 1 (SPU_WrEventMask)"},
        {"lifted.refuse_putqlluc", 9, PK_JOB_EUNSUPPORTED, "MFC command 0xb8 (PUTQLLUC)"},
        {"lifted.refuse_putlluc", 11, PK_JOB_EUNSUPPORTED, "MFC command 0xb0 (PUTLLUC)"},
        {"lifted.refuse_atomic_status_none_pending", 12, PK_JOB_EUNSUPPORTED,
         "rdch 27 (MFC_RdAtomicStat) with no atomic command pending"},
        {"lifted.refuse_sndsig", 13, PK_JOB_EUNSUPPORTED, "MFC command 0xa0 (SNDSIG)"},
        {"lifted.refuse_stall_ack", 14, PK_JOB_EUNSUPPORTED, "wrch 26 (MFC_WrListStallAck)"},
        {"lifted.refuse_outside_list", 15, PK_JOB_EIO, "get 0x30040 size 16 outside allow-list (read)"},
        {"lifted.refuse_stall_and_notify", 16, PK_JOB_EUNSUPPORTED, "getl element 0 sets stall-and-notify"},
        {"lifted.refuse_mbox_count", 17, PK_JOB_EUNSUPPORTED, "rchcnt 29 (SPU_RdInMbox) outside a print exchange"},
        {"lifted.refuse_tag_mask_read", 18, PK_JOB_EUNSUPPORTED, "rdch 12 (MFC_RdTagMask)"},
    };
    for (const auto& f : fatal) {
        pkdev::MemIo m;
        fill_src(m, 64);
        pk_sg_result r{};
        const int st = run_lifted(m, f.mode, &r);
        CHECK(f.name, st == f.status && r.status == f.status && logged(m, f.text) && logged(m, "stopgap Test.Lifted: ") &&
                          g_after_fatal == 0 && m.writes().empty() && pk_sg_current() == nullptr);
    }
    {   /* a print begun (SPU_WrOutMbox) and never finished: the body runs to its end, pk_sg_end reports it */
        pkdev::MemIo m;
        fill_src(m, 64);
        pk_sg_result r{};
        const int st = run_lifted(m, 2, &r);
        CHECK("lifted.refuse_unfinished_print", st == PK_JOB_EUNSUPPORTED && g_after_fatal == 1 &&
                                                    logged(m, "a print exchange was left unfinished (after SPU_WrOutMbox)"));
    }
}

/* ------------------------------------------------------------------ registry and tracing --------------------------- */
static int registered_body(const pk_job_args* a, const pk_job_io* io)
{
    return pk_sg_run(&k_hand, a, io, hand_body, nullptr);
}

static void test_registry_and_trace()
{
    pk_jobs_reset_for_tests();
    static const pk_job_desc d{PK_JOB_ABI_VERSION, 1, "Test.Hand", nullptr, registered_body, 16, 0, 0, PK_JOB_F_STOPGAP};
    CHECK("registry.stopgap_registered", pk_jobs_register(&d) == PK_JOBS_REG_OK);
    pk_jobs_freeze();
    CHECK("registry.count_stopgap", pk_jobs_count_flags(PK_JOB_F_STOPGAP) == 1);
    const pk_job_desc* left[4] = {};
    CHECK("registry.list_stopgap", pk_jobs_list_flags(PK_JOB_F_STOPGAP, left, 4) == 1 && left[0] == &d &&
                                       pk_jobs_list_flags(PK_JOB_F_NATIVE, nullptr, 0) == 0);
    setenv("PK_STOPGAP_TRACE", "1", 1);
    pkdev::MemIo m;
    fill_src(m, 8);
    uint8_t params[16];
    w32(params, (uint32_t)SRC);
    w32(params + 4, (uint32_t)DST);
    w32(params + 8, 8);
    w32(params + 12, 0);
    pk_job_args a{};
    a.key = 1;
    a.params = params;
    a.params_size = 16;
    const int s1 = pk_jobs_run(1, &a, m.io()), s2 = pk_jobs_run(1, &a, m.io());
    size_t heads = 0;
    for (const auto& l : m.log())
        if (l.find("allowed ranges") != std::string::npos) heads++;
    CHECK("registry.run_through_registry", s1 == PK_JOB_OK && s2 == PK_JOB_OK && written32(m, DST + 28) == expect_word(7));
    CHECK("trace.effective_list_once_per_key", heads == 1 && logged(m, "0x30000..0x30040 r-") && m.log().size() == 4);
    unsetenv("PK_STOPGAP_TRACE");
    pk_jobs_reset_for_tests();
}

int main()
{
    test_hand();
    test_callback();
    test_lifted();
    test_registry_and_trace();
    std::printf("%s %d/%d\n", g_ok == g_n ? "STOPGAP UNITS PASS" : "STOPGAP UNITS FAIL", g_ok, g_n);
    return g_ok == g_n ? 0 : 1;
}
