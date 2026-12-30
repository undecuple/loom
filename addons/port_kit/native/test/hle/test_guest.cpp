// The guest access service (hle/pk_guest.h, "port.guest" v2), the display interface (hle/pk_gcm_display.h,
// "gcm.display" v1) and module needs (pk_service_need) on a fake port: a register block and a byte array as guest
// memory, a fake port.guest over pk_guest_window, and a recording fake gcm.display that a test completes. A sample
// generic module, written only against Loom's headers, reads a 16-byte big-endian struct, writes an s32 out-parameter,
// queues a resolution-converter flip and registers a flip handler that the fake display calls with 1. The fake can
// answer a full queue, or break the contract with any other answer, which the module's view must report.
// Prints "PASS name: what" / "FAIL name: what" per check and "GUEST checks=N fails=M"; exit 0 only when all pass.
//   test_guest OUTDIR   also writes OUTDIR/guest_registry.json and OUTDIR/guest_fatal_missing.txt for run_test.sh.
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <functional>
#include <map>
#include <sys/resource.h>
#include <string>
#include <thread>
#include <vector>

#include "pk_gcm_display.h"
#include "pk_guest.h"
#include "pk_hle_registry.h"

static int g_checks = 0, g_fails = 0;
static void check(const char* test, bool ok, const std::string& what)
{
    g_checks++;
    if (ok)
        std::printf("PASS %s: %s\n", test, what.c_str());
    else {
        g_fails++;
        std::printf("FAIL %s: %s\n", test, what.c_str());
    }
}
#define CHECK(test, cond) check(test, (cond), #cond)

// ------------------------------------------------------------------------------------------------- the fake port
static const uint64_t k_window = 0x10000; // guest window size
static const uint64_t k_guard = 0x400;    // host bytes past the window, which must never change
static const uint8_t k_guard_byte = 0xEE;

struct FakePort;
struct pk_guest_ctx {
    uint64_t gpr[32];
    double fpr[32];
    FakePort* port;
};

struct FakePort {
    std::vector<uint8_t> host = std::vector<uint8_t>(k_window + k_guard, 0);
    pk_guest_window win{nullptr, 0};
    struct Fatal {
        int kind;
        std::string text;
    };
    std::vector<Fatal> fatals;
    int call_entries = 0; // how often the provider's call was entered
    // When not 0: the provider runs a callback on the caller's register block, with the callback's frame at this r1,
    // and leaves r1 there when the service resumes (a callback into lifted code moves the guest's r1).
    uint64_t r1_after_call = 0;
    // When true: the provider runs a callback on the caller's own registers and restores nothing, so after the call
    // r4..r10 hold what the callback left (valid window addresses here), r3 its result, and f1..f4 its values.
    bool clobber_after_call = false;
    struct Call {
        uint32_t opd, func;
        std::vector<uint64_t> regs; // r3..r10 as the callee saw them
    };
    std::vector<Call> calls;
    std::map<uint32_t, std::function<uint64_t(pk_guest_ctx*)>> funcs; // lifted functions by address
    FakePort()
    {
        win = {host.data(), k_window};
        std::memset(host.data() + k_window, k_guard_byte, k_guard);
    }
    bool guard_intact() const
    {
        for (uint64_t i = 0; i < k_guard; i++)
            if (host[k_window + i] != k_guard_byte) return false;
        return true;
    }
    int fatals_of(int kind) const
    {
        int n = 0;
        for (const Fatal& f : fatals) n += f.kind == kind;
        return n;
    }
};

static void f_fatal(pk_guest_ctx* c, int kind, const char* text) { c->port->fatals.push_back({kind, text ? text : ""}); }

static int f_mem_ok(pk_guest_ctx* c, uint32_t ea, uint64_t n) { return pk_guest_window_ok(&c->port->win, ea, n); }
static int f_mem_read(pk_guest_ctx* c, uint32_t ea, void* dst, uint64_t n)
{
    if (pk_guest_window_read(&c->port->win, ea, dst, n)) return 1;
    char t[128];
    pk_guest_mem_text(t, sizeof t, "mem_read", ea, n);
    f_fatal(c, PK_GUEST_FATAL_MEM, t);
    return 0;
}
static int f_mem_write(pk_guest_ctx* c, uint32_t ea, const void* src, uint64_t n)
{
    if (pk_guest_window_write(&c->port->win, ea, src, n)) return 1;
    char t[128];
    pk_guest_mem_text(t, sizeof t, "mem_write", ea, n);
    f_fatal(c, PK_GUEST_FATAL_MEM, t);
    return 0;
}
static uint64_t f_gpr(pk_guest_ctx* c, unsigned r)
{
    if (r != 1 && (r < 3 || r > 10)) {
        f_fatal(c, PK_GUEST_FATAL_REG, ("r" + std::to_string(r) + " is not an argument register").c_str());
        return 0;
    }
    return c->gpr[r];
}
static double f_fpr(pk_guest_ctx* c, unsigned f)
{
    if (f < 1 || f > 4) {
        f_fatal(c, PK_GUEST_FATAL_REG, ("f" + std::to_string(f) + " is not an argument register").c_str());
        return 0;
    }
    return c->fpr[f];
}
static void f_set_r3(pk_guest_ctx* c, uint64_t v) { c->gpr[3] = v; }
static void f_set_f1(pk_guest_ctx* c, double v) { c->fpr[1] = v; }
// Through the descriptor: the OPD's first big-endian word is the function's address, as the lifted code's table has
// it, and its second the TOC the callee gets in r2. The callee runs on a copy of the caller's block.
static uint64_t f_call(pk_guest_ctx* c, uint32_t opd, const uint64_t* args, unsigned n)
{
    FakePort& p = *c->port;
    p.call_entries++;
    if (n > PK_GUEST_MAX_ARGS) { // a provider refuses too; pk_guest_call refuses before it gets here
        f_fatal(c, PK_GUEST_FATAL_CALL_ARGS, "too many arguments");
        return 0;
    }
    uint8_t d[8];
    if (!pk_guest_window_read(&p.win, opd, d, 8)) {
        f_fatal(c, PK_GUEST_FATAL_CALL_MISS, "descriptor outside the window");
        return 0;
    }
    const uint32_t func = pk::hle::be_load32(d);
    auto it = p.funcs.find(func);
    if (it == p.funcs.end()) {
        f_fatal(c, PK_GUEST_FATAL_CALL_MISS, "no lifted function");
        return 0;
    }
    pk_guest_ctx callee = *c;
    callee.gpr[2] = pk::hle::be_load32(d + 4); // the descriptor's TOC
    for (unsigned i = 0; i < 8; i++) callee.gpr[3 + i] = i < n ? args[i] : 0;
    p.calls.push_back({opd, func, std::vector<uint64_t>(callee.gpr + 3, callee.gpr + 11)});
    if (p.r1_after_call) c->gpr[1] = callee.gpr[1] = p.r1_after_call;
    const uint64_t r = it->second(&callee);
    if (p.clobber_after_call) {
        for (unsigned i = 4; i <= 10; i++) c->gpr[i] = 0x5000 + 0x10 * i;
        for (unsigned f = 1; f <= 4; f++) c->fpr[f] = -100.0 * f;
        c->gpr[3] = r;
    }
    return r;
}
static const pk_guest_ops k_guest_ops = {f_call, f_gpr, f_fpr, f_set_r3, f_set_f1, f_mem_ok, f_mem_read, f_mem_write,
                                         f_fatal};
static const pk_service_desc k_guest_desc = {PK_HLE_ABI_VERSION, PK_GUEST_SERVICE, PK_GUEST_VERSION, PK_SERVICE_NATIVE,
                                             &k_guest_ops, (uint32_t)sizeof k_guest_ops};

// ------------------------------------------------------------------------------------------ the fake gcm.display
struct FakeDisplay {
    uint32_t flip_handler = 0, vblank_handler = 0, status = 0;
    uint64_t last_time = 0, clock = 1000000;
    std::vector<pk_flip_request> queued;
    int refused = 0;
    size_t capacity = SIZE_MAX; // a full queue answers PK_DISPLAY_QUEUE_FULL
    bool force = false;         // a broken provider: queue_flip answers force_rc and queues nothing
    int force_rc = 0;
    pk_guest_ctx* present = nullptr; // the context of its present thread, for the handler calls
};
static FakeDisplay g_disp;
static void d_set_flip(void* s, uint32_t opd) { static_cast<FakeDisplay*>(s)->flip_handler = opd; }
static void d_set_vblank(void* s, uint32_t opd) { static_cast<FakeDisplay*>(s)->vblank_handler = opd; }
static uint32_t d_status(void* s) { return static_cast<FakeDisplay*>(s)->status; }
static void d_reset(void* s) { static_cast<FakeDisplay*>(s)->status = 1; }
static uint64_t d_last(void* s) { return static_cast<FakeDisplay*>(s)->last_time; }
static int d_queue(void* s, const pk_flip_request* r)
{
    FakeDisplay& d = *static_cast<FakeDisplay*>(s);
    if (const int c = pk_flip_request_check(r)) {
        d.refused++;
        return c;
    }
    if (d.force) return d.force_rc;
    if (d.queued.size() >= d.capacity) return PK_DISPLAY_QUEUE_FULL;
    d.queued.push_back(*r);
    return PK_DISPLAY_OK;
}
static const pk_gcm_display_ops k_disp_ops = {&g_disp, d_set_flip, d_set_vblank, d_status, d_reset, d_last, d_queue};
static const pk_service_desc k_disp_desc = {PK_HLE_ABI_VERSION, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION,
                                            PK_SERVICE_NATIVE, &k_disp_ops, (uint32_t)sizeof k_disp_ops};
// The renderer presented: the oldest flip is done, then the flip handler with 1 through port.guest.
static bool complete_flip(FakeDisplay& d)
{
    if (d.queued.empty()) return false;
    d.queued.erase(d.queued.begin());
    d.status = 0;
    d.clock += 16667;
    d.last_time = d.clock;
    if (d.flip_handler) pk::hle::GuestCaller(&k_guest_ops, d.present).call(d.flip_handler, {1});
    return true;
}

// ------------------------------------------------------------------- the sample generic module, Loom headers only
static const int32_t k_err_addr = (int32_t)0x80010002;  // a bad source pointer
static const int32_t k_err_flip = (int32_t)0x80010003;  // the display refused the flip
static const int32_t k_err_full = (int32_t)0x80010004;  // the flip queue is full
static const void* g_guest_slot = nullptr;              // filled at the freeze
static const void* g_disp_slot = nullptr;
static int g_sample_runs = 0, g_null_runs = 0;
static bool sample_enter()
{
    g_sample_runs++;
    if (g_guest_slot && g_disp_slot) return true;
    g_null_runs++; // a handler ran without its tables: the needs did not stop the call
    return false;
}
// r3: a 16-byte big-endian source {u32 format; u32 pitch; u16 width; u16 height; u32 offset}; r4: output mode;
// r5: an s32 out-parameter for the buffer size (0: skipped); f1, f2: the aspect factors.
static void sample_set_source(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::Guest g(g_guest_slot, c);
    pk::hle::GcmDisplay disp(g_disp_slot);
    uint8_t b[16];
    if (!g.mem().read(g.r32(3), b, sizeof b)) return g.ret_s32(k_err_addr);
    pk_flip_resc_source src{};
    src.format = pk::hle::be_load32(b);
    src.pitch = pk::hle::be_load32(b + 4);
    src.width = pk::hle::be_load16(b + 8);
    src.height = pk::hle::be_load16(b + 10);
    src.offset = pk::hle::be_load32(b + 12);
    src.output_mode = g.r32(4);
    src.aspect_h = (float)g.f(1);
    src.aspect_v = (float)g.f(2);
    if (const uint32_t out = g.r32(5))
        if (!g.mem().w32(out, src.pitch * src.height)) return g.ret_s32(k_err_addr);
    const int q = disp.queue_flip(pk::hle::GcmDisplay::resc_source(src), g);
    if (q == PK_DISPLAY_QUEUE_FULL) return g.ret_s32(k_err_full);
    if (q != PK_DISPLAY_OK) return g.ret_s32(k_err_flip);
    g.ret_s32(0);
}
// r3, r4, r5: three s32 out-parameters, each may be 0 (skipped). Every one is checked before any is written; a bad one
// is reported through refuse() and nothing is written.
static void sample_buffer_sizes(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::Guest g(g_guest_slot, c);
    const pk::hle::GuestMem m = g.mem();
    const uint32_t out[3] = {g.r32(3), g.r32(4), g.r32(5)};
    for (uint32_t ea : out)
        if (ea && !m.ok(ea, 4)) {
            m.refuse("sample.BufferSizes out-parameter", ea, 4);
            return g.ret_s32(k_err_addr);
        }
    for (int i = 0; i < 3; i++)
        if (out[i]) m.w32(out[i], 0x1000u * (i + 1));
    g.ret_s32(0);
}
static void sample_set_flip_handler(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::GcmDisplay(g_disp_slot).set_flip_handler(pk::hle::Guest(g_guest_slot, c).r32(3));
}
static void sample_get_flip_status(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::Guest(g_guest_slot, c).ret(pk::hle::GcmDisplay(g_disp_slot).flip_status());
}
static void sample_reset_flip_status(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::GcmDisplay(g_disp_slot).reset_flip_status();
    pk::hle::Guest(g_guest_slot, c).ret_s32(0);
}
static void sample_last_flip_time(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::Guest(g_guest_slot, c).ret(pk::hle::GcmDisplay(g_disp_slot).last_flip_time());
}
static void sample_sum4f(pk_guest_ctx* c)
{
    if (!sample_enter()) return;
    pk::hle::Guest g(g_guest_slot, c);
    g.ret_f(g.f(1) + g.f(2) + g.f(3) + g.f(4));
}
enum : uint32_t {
    NID_SET_SOURCE = 0x5A000001,
    NID_SET_FLIP_HANDLER = 0x5A000002,
    NID_GET_FLIP_STATUS = 0x5A000003,
    NID_RESET_FLIP_STATUS = 0x5A000004,
    NID_LAST_FLIP_TIME = 0x5A000005,
    NID_SUM4F = 0x5A000006,
    NID_BUFFER_SIZES = 0x5A000007,
    NID_PLAIN = 0x5B000001,
    NID_OWN_SERVICE = 0x5C000001,
};
static const pk_nid_row k_sample_rows[] = {
    {NID_SET_SOURCE, "sample.SetSource", sample_set_source, nullptr, 0},
    {NID_SET_FLIP_HANDLER, "sample.SetFlipHandler", sample_set_flip_handler, nullptr, 0},
    {NID_GET_FLIP_STATUS, "sample.GetFlipStatus", sample_get_flip_status, nullptr, 0},
    {NID_RESET_FLIP_STATUS, "sample.ResetFlipStatus", sample_reset_flip_status, nullptr, 0},
    {NID_LAST_FLIP_TIME, "sample.GetLastFlipTime", sample_last_flip_time, nullptr, 0},
    {NID_SUM4F, "sample.Sum4f", sample_sum4f, nullptr, 0},
    {NID_BUFFER_SIZES, "sample.BufferSizes", sample_buffer_sizes, nullptr, 0},
};
static const pk_nid_module k_sample = {PK_HLE_ABI_VERSION, "sample", k_sample_rows, 7};
static const pk_service_need k_need_guest = {PK_HLE_ABI_VERSION, &k_sample, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                             (uint32_t)sizeof(pk_guest_ops), &g_guest_slot};
static const pk_service_need k_need_disp = {PK_HLE_ABI_VERSION, &k_sample, PK_GCM_DISPLAY_SERVICE,
                                            PK_GCM_DISPLAY_VERSION, (uint32_t)sizeof(pk_gcm_display_ops),
                                            &g_disp_slot};
// A module with no needs, which must run whatever happens to sample's.
static int g_plain_runs = 0;
static void plain(pk_guest_ctx* c) { g_plain_runs++; c->gpr[3] = 42; }
static const pk_nid_row k_plain_rows[] = {{NID_PLAIN, "plain.Answer", plain, nullptr, 0}};
static const pk_nid_module k_plain = {PK_HLE_ABI_VERSION, "plain", k_plain_rows, 1};
// A module whose row names its own (missing) service and also needs port.guest: the row's own service is named first.
static const void* g_own_slot = nullptr;
static const pk_nid_row k_own_rows[] = {{NID_OWN_SERVICE, "own.Call", plain, "own.svc", 0}};
static const pk_nid_module k_own = {PK_HLE_ABI_VERSION, "own", k_own_rows, 1};
static const pk_service_need k_need_own = {PK_HLE_ABI_VERSION, &k_own, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                           (uint32_t)sizeof(pk_guest_ops), &g_own_slot};

// Registered at static initialisation through the macros.
static const void* g_static_slot = nullptr;
static const pk_nid_row k_static_rows[] = {{0x5D000001, "static.Answer", plain, nullptr, 0}};
PK_NID_MODULE(static_mod, "static", k_static_rows);
PK_SERVICE_NEED(static_guest, static_mod, PK_GUEST_SERVICE, PK_GUEST_VERSION, (uint32_t)sizeof(pk_guest_ops),
                g_static_slot);

static char g_err[512];

// A fresh fake port and display, and the registry emptied.
static void fresh(FakePort& p, pk_guest_ctx& ctx)
{
    pk_hle_reset_for_tests();
    std::memset(&ctx, 0, sizeof ctx);
    ctx.port = &p;
    g_disp = FakeDisplay{};
    g_disp.present = &ctx;
    g_sample_runs = g_null_runs = g_plain_runs = 0;
}
static bool reg(const pk_service_desc* guest, const pk_service_desc* disp)
{
    bool ok = pk_nid_register_module(&k_sample, g_err, sizeof g_err) == PK_HLE_OK &&
              pk_nid_register_module(&k_plain, g_err, sizeof g_err) == PK_HLE_OK &&
              pk_service_need_register(&k_need_guest, g_err, sizeof g_err) == PK_HLE_OK &&
              pk_service_need_register(&k_need_disp, g_err, sizeof g_err) == PK_HLE_OK;
    if (guest) ok = ok && pk_service_register(guest, g_err, sizeof g_err) == PK_HLE_OK;
    if (disp) ok = ok && pk_service_register(disp, g_err, sizeof g_err) == PK_HLE_OK;
    return ok;
}
static std::string miss_text(const pk_hle_miss& m)
{
    char t[256];
    pk_hle_miss_text(&m, t, sizeof t);
    return t;
}
static bool regs_equal(const pk_guest_ctx& a, const pk_guest_ctx& b)
{
    return std::memcmp(a.gpr, b.gpr, sizeof a.gpr) == 0 && std::memcmp(a.fpr, b.fpr, sizeof a.fpr) == 0;
}
static void put_be32(FakePort& p, uint32_t ea, uint32_t v) { pk::hle::be_store32(p.host.data() + ea, v); }
static void put_be16(FakePort& p, uint32_t ea, uint16_t v) { pk::hle::be_store16(p.host.data() + ea, v); }
static uint32_t get_be32(const FakePort& p, uint32_t ea) { return pk::hle::be_load32(p.host.data() + ea); }

// --------------------------------------------------------------------------------------------------------- tests
static void t_static_need()
{
    const char* T = "static_need";
    CHECK(T, pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, g_static_slot == &k_guest_ops); // the macro's need was registered before main and resolved at the freeze
    pk_hle_reset_for_tests();
    CHECK(T, g_static_slot == nullptr); // the reset forgets the slot with the need
}

static void t_window_bounds()
{
    const char* T = "window_bounds";
    FakePort p;
    const pk_guest_window* w = &p.win;
    CHECK(T, pk_guest_window_ok(w, 0x100, 16) == 1);
    CHECK(T, pk_guest_window_ok(w, (uint32_t)(k_window - 16), 16) == 1); // ends exactly at the window's end
    CHECK(T, pk_guest_window_ok(w, (uint32_t)(k_window - 16), 0) == 1);
    CHECK(T, pk_guest_window_ok(w, 0, 4) == 0);                          // null
    CHECK(T, pk_guest_window_ok(w, 0, 0) == 0);
    CHECK(T, pk_guest_window_ok(w, (uint32_t)(k_window - 15), 16) == 0); // one byte past the end
    CHECK(T, pk_guest_window_ok(w, (uint32_t)k_window, 1) == 0);
    CHECK(T, pk_guest_window_ok(w, 0x100, k_window) == 0);               // longer than what is left
    CHECK(T, pk_guest_window_ok(w, 0xFFFFFFF0u, 0x20) == 0);             // ea + n wraps in 32 bits
    CHECK(T, pk_guest_window_ok(w, 0x100, UINT64_MAX - 0x80) == 0);     // ea + n wraps in 64 bits
    CHECK(T, pk_guest_window_ok(w, 0x100, UINT64_MAX) == 0);
    const pk_guest_window none{nullptr, k_window};
    CHECK(T, pk_guest_window_ok(&none, 0x100, 4) == 0);
    CHECK(T, pk_guest_window_ok(nullptr, 0x100, 4) == 0);
}

static void t_mem_refused_whole()
{
    const char* T = "mem_refused_whole";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    const uint32_t ea = (uint32_t)(k_window - 8);
    std::memset(p.host.data() + ea, 0x11, 8);
    uint8_t src[16];
    std::memset(src, 0x77, sizeof src);
    CHECK(T, pk_guest_window_ok(&p.win, ea, 16) == 0);
    CHECK(T, f_mem_write(&c, ea, src, 16) == 0); // straddles the end: refused whole
    bool kept = true;
    for (int i = 0; i < 8; i++) kept = kept && p.host[ea + i] == 0x11;
    CHECK(T, kept);              // the in-window half is unchanged: no partial write
    CHECK(T, p.guard_intact());
    CHECK(T, p.fatals_of(PK_GUEST_FATAL_MEM) == 1);
    CHECK(T, p.fatals.size() == 1 && p.fatals[0].text == "mem_write of 16 bytes at guest 0x0000FFF8: outside the guest window");
    uint8_t dst[16];
    std::memset(dst, 0x55, sizeof dst);
    CHECK(T, f_mem_read(&c, ea, dst, 16) == 0);
    bool dst_kept = true;
    for (uint8_t b : dst) dst_kept = dst_kept && b == 0x55;
    CHECK(T, dst_kept);          // a refused read writes nothing to the host buffer either
    CHECK(T, f_mem_write(&c, 0, src, 4) == 0); // null
    CHECK(T, p.fatals.size() == 3 && p.fatals[2].text == "mem_write of 4 bytes at guest 0x00000000: a null address");
    CHECK(T, f_mem_write(&c, 0x200, src, 16) == 1 && p.host[0x200] == 0x77 && p.host[0x20F] == 0x77);
    CHECK(T, f_mem_write(&c, 0x200, nullptr, 0) == 1); // nothing to move at a valid address
}

static void t_mem_overflow_refused()
{
    const char* T = "mem_overflow_refused";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    uint8_t src[0x20];
    std::memset(src, 0x99, sizeof src);
    // The predicate first, so a broken check fails here before a wrapped copy can touch memory.
    const bool wrap32 = pk_guest_window_ok(&p.win, 0xFFFFFFF0u, sizeof src) == 0;
    const bool wrap64 = pk_guest_window_ok(&p.win, 0x100, UINT64_MAX - 0x80) == 0;
    CHECK(T, wrap32);
    CHECK(T, wrap64);
    if (wrap32) CHECK(T, f_mem_write(&c, 0xFFFFFFF0u, src, sizeof src) == 0);
    if (wrap64) CHECK(T, f_mem_write(&c, 0x100, src, UINT64_MAX - 0x80) == 0);
    if (wrap32 && wrap64) CHECK(T, p.fatals_of(PK_GUEST_FATAL_MEM) == 2 && p.guard_intact());
    bool low_kept = true;
    for (int i = 0; i < 0x200; i++) low_kept = low_kept && p.host[i] == 0;
    CHECK(T, low_kept);
}

static void t_partial_fill()
{
    const char* T = "partial_fill";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    pk::hle::GuestMem m(&k_guest_ops, &c);
    const uint32_t ea = (uint32_t)(k_window - 0x200);
    CHECK(T, m.ok(ea, 0x300) == false);
    CHECK(T, p.fatals.empty()); // ok() asks without a report
    CHECK(T, m.fill(ea, 0xAB, 0x300) == false);
    bool kept = true;
    for (uint32_t i = 0; i < 0x200; i++) kept = kept && p.host[ea + i] == 0;
    CHECK(T, kept); // checked whole before any piece is written
    CHECK(T, p.guard_intact());
    CHECK(T, p.fatals_of(PK_GUEST_FATAL_MEM) == 1);
    CHECK(T, m.fill(ea, 0xAB, 0x200) == true && p.host[ea] == 0xAB && p.host[k_window - 1] == 0xAB && p.guard_intact());
    CHECK(T, m.fill(0x100, 0xCD, 0) == true && p.host[0x100] == 0);
}

static void t_guest_mem_typed()
{
    const char* T = "guest_mem_typed";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    pk::hle::GuestMem m(&k_guest_ops, &c);
    CHECK(T, m.w32(0x100, 0x11223344) && p.host[0x100] == 0x11 && p.host[0x103] == 0x44);
    CHECK(T, m.r32(0x100) == 0x11223344);
    CHECK(T, m.w16(0x110, 0xA1B2) && p.host[0x110] == 0xA1 && p.host[0x111] == 0xB2 && m.r16(0x110) == 0xA1B2);
    CHECK(T, m.w64(0x120, 0x0102030405060708ull) && p.host[0x120] == 0x01 && p.host[0x127] == 0x08);
    CHECK(T, m.r64(0x120) == 0x0102030405060708ull);
    CHECK(T, m.w8(0x130, 0x5A) && m.r8(0x130) == 0x5A);
    CHECK(T, m.wf32(0x140, 1.5f) && get_be32(p, 0x140) == 0x3FC00000u && m.rf32(0x140) == 1.5f);
    CHECK(T, m.wf64(0x148, -2.25) && p.host[0x148] == 0xC0 && p.host[0x149] == 0x02 && m.rf64(0x148) == -2.25);
    CHECK(T, p.fatals.empty());
    CHECK(T, m.r32((uint32_t)(k_window - 2)) == 0 && p.fatals_of(PK_GUEST_FATAL_MEM) == 1); // refused read: 0, reported
    CHECK(T, m.w32((uint32_t)(k_window - 2), 0xFFFFFFFF) == false && p.host[k_window - 2] == 0 && p.guard_intact());
    // Strings.
    std::memcpy(p.host.data() + 0x200, "hello\0world", 11);
    CHECK(T, m.str(0x200, 64) == "hello");
    CHECK(T, m.str(0x200, 3) == "hel");
    CHECK(T, m.str(0, 64).empty());
    const size_t before = p.fatals.size();
    std::memcpy(p.host.data() + k_window - 3, "abc", 3);
    CHECK(T, m.str((uint32_t)(k_window - 3), 64) == "abc"); // stops at the window's end
    CHECK(T, m.str((uint32_t)k_window, 8).empty());
    CHECK(T, p.fatals.size() == before); // str reports nothing
    std::memset(p.host.data() + 0x300, 0x7E, 8);
    CHECK(T, m.put_str(0x300, "abcdefgh", 6) && std::memcmp(p.host.data() + 0x300, "abcde\0", 6) == 0 &&
                 p.host[0x306] == 0x7E);
    CHECK(T, m.put_str(0x300, "ab", 6) && std::memcmp(p.host.data() + 0x300, "ab\0\0\0\0", 6) == 0);
    CHECK(T, m.put_str(0x300, "ab", 0) == false);
    CHECK(T, m.put_str((uint32_t)(k_window - 4), "abcdefgh", 8) == false && p.host[k_window - 4] == 0 && p.guard_intact());
    CHECK(T, p.fatals.size() == before + 1);
}

static void t_args_and_results()
{
    const char* T = "args_and_results";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    for (unsigned r = 0; r < 32; r++) c.gpr[r] = 0x1000 + r;
    for (unsigned f = 0; f < 32; f++) c.fpr[f] = 0.5 + f;
    pk::hle::Guest g(&k_guest_ops, &c);
    bool all = true;
    for (unsigned r = 3; r <= 10; r++) all = all && g.r(r) == 0x1000 + r;
    CHECK(T, all);
    CHECK(T, g.r32(4) == 0x1004);
    CHECK(T, g.f(1) == 1.5 && g.f(4) == 4.5);
    CHECK(T, p.fatals.empty());
    CHECK(T, g.r(1) == 0x1001 && p.fatals.empty()); // the stack pointer
    CHECK(T, g.r(0) == 0 && g.r(2) == 0 && g.r(11) == 0 && g.f(0) == 0 && g.f(5) == 0);
    CHECK(T, p.fatals_of(PK_GUEST_FATAL_REG) == 5);
    g.ret_s32(-1);
    CHECK(T, c.gpr[3] == 0xFFFFFFFFFFFFFFFFull); // sign-extended
    g.ret(0x123456789ull);
    CHECK(T, c.gpr[3] == 0x123456789ull);
    g.ret_f(-0.75);
    CHECK(T, c.fpr[1] == -0.75);
}

static void t_call_through_opd()
{
    const char* T = "call_through_opd";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    put_be32(p, 0x3000, 0x00400000); // OPD: function address, TOC
    put_be32(p, 0x3004, 0x00480000);
    p.funcs[0x00400000] = [](pk_guest_ctx* x) { return x->gpr[3] * 100 + x->gpr[4] * 10 + x->gpr[5]; };
    pk::hle::GuestCaller caller(&k_guest_ops, &c);
    CHECK(T, caller.call(0x3000, {1, 2, 3}) == 123);
    CHECK(T, p.calls.size() == 1 && p.calls[0].opd == 0x3000 && p.calls[0].func == 0x00400000);
    CHECK(T, caller.call(0x3000, {1, 2, 3, 4, 5, 6, 7, 8}) == 123 && p.calls.size() == 2 && p.calls[1].regs[7] == 8);
    CHECK(T, p.fatals.empty());
    // The callee runs with r2 from the descriptor's second word, not the caller's TOC.
    c.gpr[2] = 0x00990000;
    put_be32(p, 0x3020, 0x00410000);
    put_be32(p, 0x3024, 0x00480000);
    p.funcs[0x00410000] = [](pk_guest_ctx* x) { return x->gpr[2]; };
    CHECK(T, caller.call(0x3020, {}) == 0x00480000u && p.calls.size() == 3);
    put_be32(p, 0x3010, 0x00500000); // a descriptor without a lifted function
    CHECK(T, caller.call(0x3010, {1}) == 0 && p.fatals_of(PK_GUEST_FATAL_CALL_MISS) == 1 && p.calls.size() == 3);
    CHECK(T, caller.call((uint32_t)(k_window - 4), {1}) == 0 && p.fatals_of(PK_GUEST_FATAL_CALL_MISS) == 2);
    CHECK(T, std::strcmp(pk_guest_fatal_name(PK_GUEST_FATAL_CALL_MISS), "call") == 0 &&
                 std::strcmp(pk_guest_fatal_name(PK_GUEST_FATAL_MEM), "mem") == 0 &&
                 std::strcmp(pk_guest_fatal_name(99), "?") == 0);
}

static void t_call_more_than_8()
{
    const char* T = "call_more_than_8";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    put_be32(p, 0x3000, 0x00400000);
    p.funcs[0x00400000] = [](pk_guest_ctx*) { return (uint64_t)7; };
    pk::hle::GuestCaller caller(&k_guest_ops, &c);
    CHECK(T, caller.call(0x3000, {1, 2, 3, 4, 5, 6, 7, 8, 9}) == 0);
    CHECK(T, p.call_entries == 0); // refused before the provider saw it
    CHECK(T, p.fatals_of(PK_GUEST_FATAL_CALL_ARGS) == 1);
    CHECK(T, p.fatals.size() == 1 && p.fatals[0].text == "guest call of 0x00003000 with 9 arguments (at most 8)");
    const uint64_t many[12] = {};
    CHECK(T, pk_guest_call(&k_guest_ops, &c, 0x3000, many, 12) == 0 && p.call_entries == 0);
    CHECK(T, pk_guest_call(&k_guest_ops, &c, 0x3000, many, 8) == 7 && p.call_entries == 1);
}

static void t_flip_request_check()
{
    const char* T = "flip_request_check";
    pk_flip_resc_source src{};
    src.width = 1280;
    pk_flip_request ok_buf = pk::hle::GcmDisplay::display_buffer(1), ok_src = pk::hle::GcmDisplay::resc_source(src);
    CHECK(T, pk_flip_request_check(&ok_buf) == PK_DISPLAY_OK && pk_flip_request_check(&ok_src) == PK_DISPLAY_OK);
    CHECK(T, ok_src.u.resc_source.width == 1280 && ok_buf.u.display_buffer == 1);
    CHECK(T, pk_flip_request_check(nullptr) == PK_DISPLAY_NULL);
    for (uint32_t kind : {0u, 3u, 99u, 0xFFFFFFFFu}) {
        pk_flip_request r = ok_buf;
        r.kind = kind;
        check(T, pk_flip_request_check(&r) == PK_DISPLAY_BAD_KIND, "kind " + std::to_string(kind) + " refused");
    }
    pk_flip_request small = ok_buf;
    small.size = sizeof small - 4;
    CHECK(T, pk_flip_request_check(&small) == PK_DISPLAY_BAD_SIZE);
    pk_flip_request zero = ok_buf;
    zero.size = 0;
    CHECK(T, pk_flip_request_check(&zero) == PK_DISPLAY_BAD_SIZE);
    // Through the module's view: refused before the provider queues anything.
    g_disp = FakeDisplay{};
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    const pk::hle::Guest g(&k_guest_ops, &c);
    pk::hle::GcmDisplay d(&k_disp_ops);
    pk_flip_request bad = ok_buf;
    bad.kind = 99;
    CHECK(T, d.queue_flip(bad, g) == PK_DISPLAY_BAD_KIND && g_disp.queued.empty() && g_disp.refused == 0);
    CHECK(T, d.queue_flip(small, g) == PK_DISPLAY_BAD_SIZE && g_disp.queued.empty() && g_disp.refused == 0);
    CHECK(T, d.queue_flip(ok_buf, g) == PK_DISPLAY_OK && g_disp.queued.size() == 1);
    CHECK(T, p.fatals.empty());
    // And by the provider itself, called directly.
    CHECK(T, d_queue(&g_disp, &bad) == PK_DISPLAY_BAD_KIND && g_disp.queued.size() == 1 && g_disp.refused == 1);
}

static void t_sample_row(const char* outdir)
{
    const char* T = "sample_row";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg(&k_guest_desc, &k_disp_desc));
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, g_guest_slot == &k_guest_ops && g_disp_slot == &k_disp_ops);
    // The source struct, big-endian, at 0x1000; the out-parameter at 0x2000; the handler's OPD at 0x3000.
    put_be32(p, 0x1000, 0x0A);
    put_be32(p, 0x1004, 0x1400);
    put_be16(p, 0x1008, 1280);
    put_be16(p, 0x100A, 720);
    put_be32(p, 0x100C, 0x00200000);
    put_be32(p, 0x3000, 0x00400000);
    int handler_runs = 0;
    uint64_t handler_arg = 0;
    p.funcs[0x00400000] = [&](pk_guest_ctx* x) { handler_runs++; handler_arg = x->gpr[3]; return (uint64_t)0; };
    c.gpr[3] = 0x1000;
    c.gpr[4] = 2;
    c.gpr[5] = 0x2000;
    c.fpr[1] = 1.0;
    c.fpr[2] = 0.75;
    CHECK(T, pk_hle_call(NID_SET_SOURCE, &c) == PK_HLE_OK);
    CHECK(T, c.gpr[3] == 0);
    CHECK(T, get_be32(p, 0x2000) == 0x1400u * 720u); // the s32 out-parameter, big-endian
    CHECK(T, g_disp.queued.size() == 1);
    if (g_disp.queued.size() == 1) {
        const pk_flip_request& q = g_disp.queued[0];
        const pk_flip_resc_source& s = q.u.resc_source;
        CHECK(T, q.size == sizeof(pk_flip_request) && q.kind == PK_FLIP_RESC_SOURCE);
        CHECK(T, s.format == 0x0A && s.pitch == 0x1400 && s.width == 1280 && s.height == 720 && s.offset == 0x00200000);
        CHECK(T, s.output_mode == 2 && s.aspect_h == 1.0f && s.aspect_v == 0.75f);
    }
    // A null out-parameter is skipped.
    c.gpr[3] = 0x1000;
    c.gpr[5] = 0;
    CHECK(T, pk_hle_call(NID_SET_SOURCE, &c) == PK_HLE_OK && c.gpr[3] == 0 && g_disp.queued.size() == 2);
    // A bad source pointer: an error result, the provider's fatal report, nothing queued.
    c.gpr[3] = 0;
    CHECK(T, pk_hle_call(NID_SET_SOURCE, &c) == PK_HLE_OK && c.gpr[3] == (uint64_t)(int64_t)k_err_addr);
    CHECK(T, g_disp.queued.size() == 2 && p.fatals_of(PK_GUEST_FATAL_MEM) == 1);
    // The flip handler, completed by the fake display with 1 through GuestCaller.
    c.gpr[3] = 0x3000;
    CHECK(T, pk_hle_call(NID_SET_FLIP_HANDLER, &c) == PK_HLE_OK && g_disp.flip_handler == 0x3000);
    CHECK(T, pk_hle_call(NID_RESET_FLIP_STATUS, &c) == PK_HLE_OK && g_disp.status == 1);
    CHECK(T, pk_hle_call(NID_GET_FLIP_STATUS, &c) == PK_HLE_OK && c.gpr[3] == 1);
    CHECK(T, complete_flip(g_disp));
    CHECK(T, handler_runs == 1 && handler_arg == 1);
    CHECK(T, pk_hle_call(NID_GET_FLIP_STATUS, &c) == PK_HLE_OK && c.gpr[3] == 0);
    CHECK(T, pk_hle_call(NID_LAST_FLIP_TIME, &c) == PK_HLE_OK && c.gpr[3] == g_disp.last_time && g_disp.last_time != 0);
    c.fpr[1] = 1;
    c.fpr[2] = 2;
    c.fpr[3] = 4;
    c.fpr[4] = 8;
    CHECK(T, pk_hle_call(NID_SUM4F, &c) == PK_HLE_OK && c.fpr[1] == 15);
    CHECK(T, g_null_runs == 0);
    if (outdir) {
        CHECK(T, pk_hle_write_registry("sample", (std::string(outdir) + "/guest_registry_complete.json").c_str()) == 0);
    }
}

static void t_flip_status_live()
{
    const char* T = "flip_status_live";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg(&k_guest_desc, &k_disp_desc) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    pk::hle::GcmDisplay d(&k_disp_ops);
    for (int round = 0; round < 3; round++) {
        g_disp.status = 1;
        CHECK(T, pk_hle_call(NID_GET_FLIP_STATUS, &c) == PK_HLE_OK && c.gpr[3] == 1);
        CHECK(T, d.flip_status() == 1);
        g_disp.status = 0;
        CHECK(T, pk_hle_call(NID_GET_FLIP_STATUS, &c) == PK_HLE_OK && c.gpr[3] == 0);
        CHECK(T, d.flip_status() == 0);
    }
    g_disp.last_time = 5;
    CHECK(T, d.last_flip_time() == 5);
    g_disp.last_time = 6;
    CHECK(T, d.last_flip_time() == 6);
}

// A failed need: every row of the module misses with PK_HLE_UNIMPLEMENTED, names the service, runs nothing and leaves
// the register block untouched; the slot is NULL; other modules run.
static void expect_need_miss(const char* T, pk_guest_ctx& c, int why, const char* service, const char* text_tail)
{
    pk_nid_entry e{};
    CHECK(T, pk_nid_lookup(NID_SET_SOURCE, &e) == PK_HLE_UNIMPLEMENTED && e.why == why);
    check(T, e.miss_service && std::strcmp(e.miss_service, service) == 0,
          std::string("the lookup names the needed service: ") + (e.miss_service ? e.miss_service : "NULL"));
    pk_nid_entry at{};
    bool found = false;
    for (size_t i = 0; i < pk_nid_count(); i++)
        if (pk_nid_at(i, &at) == PK_HLE_OK && at.row && at.row->nid == NID_SET_SOURCE) { found = true; break; }
    check(T, found && at.why == why && at.miss_service && std::strcmp(at.miss_service, service) == 0, "pk_nid_at names it too");
    for (uint32_t nid : {NID_SET_SOURCE, NID_GET_FLIP_STATUS, NID_SUM4F}) {
        for (unsigned r = 0; r < 32; r++) c.gpr[r] = 0xC0DE0000 + r;
        const pk_guest_ctx before = c;
        pk_hle_miss m{};
        const int st = pk_hle_call_ex(nid, &c, &m);
        check(T, st == PK_HLE_UNIMPLEMENTED, "NID " + std::to_string(nid) + ": status " + pk_hle_status_name(st));
        check(T, m.why == why && m.service && std::strcmp(m.service, service) == 0,
              "NID " + std::to_string(nid) + ": why " + std::to_string(m.why) + " service " + (m.service ? m.service : "NULL"));
        check(T, regs_equal(before, c), "NID " + std::to_string(nid) + ": register block untouched");
        const std::string t = miss_text(m);
        check(T, t.size() >= std::strlen(text_tail) && t.compare(t.size() - std::strlen(text_tail), std::string::npos, text_tail) == 0,
              "text '" + t + "'");
    }
    CHECK(T, g_sample_runs == 0);
    CHECK(T, pk_hle_call(NID_PLAIN, &c) == PK_HLE_OK && c.gpr[3] == 42 && g_plain_runs == 1);
    pk_nid_entry pe{};
    CHECK(T, pk_nid_lookup(NID_PLAIN, &pe) == PK_HLE_OK && pe.why == 0 && pe.miss_service == nullptr); // a row that runs
}

static void t_need_missing(const char* outdir)
{
    const char* T = "need_missing";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg(nullptr, &k_disp_desc)); // no port.guest
    pk_nid_entry e{};
    CHECK(T, pk_nid_lookup(NID_SET_SOURCE, &e) == PK_HLE_UNIMPLEMENTED && e.why == PK_HLE_MISS_SERVICE_MISSING); // before
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK); // not a start failure: the rows report it when called
    CHECK(T, g_guest_slot == nullptr);
    CHECK(T, g_disp_slot == &k_disp_ops);
    expect_need_miss(T, c, PK_HLE_MISS_SERVICE_MISSING, PK_GUEST_SERVICE, "): service port.guest is not registered");
    CHECK(T, g_null_runs == 0);
    std::vector<char> j(pk_hle_registry_json("sample", nullptr, 0) + 1);
    pk_hle_registry_json("sample", j.data(), j.size());
    const std::string js(j.data());
    CHECK(T, js.find("{\"nid\": \"0x5A000001\", \"module\": \"sample\", \"name\": \"sample.SetSource\", \"service\": null, "
                     "\"status\": \"service-missing\"}") != std::string::npos);
    CHECK(T, js.find("\"name\": \"plain.Answer\", \"service\": null, \"status\": \"native\"") != std::string::npos);
    if (outdir) {
        CHECK(T, pk_hle_write_registry("sample", (std::string(outdir) + "/guest_registry_missing.json").c_str()) == 0);
        pk_hle_miss m{};
        const int st = pk_hle_call_ex(NID_SET_SOURCE, &c, &m);
        FILE* f = std::fopen((std::string(outdir) + "/guest_fatal_missing.txt").c_str(), "w");
        CHECK(T, f != nullptr);
        if (f) {
            std::fprintf(f, "[sample] boot\n[sample] FATAL %s on guest thread 'main': %s\n", pk_hle_fatal_kind(st),
                         miss_text(m).c_str());
            std::fclose(f);
        }
    }
}

static void t_need_unimplemented()
{
    const char* T = "need_unimplemented";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    static const pk_service_desc disp_unimpl = {PK_HLE_ABI_VERSION, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION,
                                                PK_SERVICE_UNIMPLEMENTED, &k_disp_ops, (uint32_t)sizeof k_disp_ops};
    CHECK(T, reg(&k_guest_desc, &disp_unimpl) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, g_guest_slot == &k_guest_ops && g_disp_slot == nullptr);
    expect_need_miss(T, c, PK_HLE_MISS_SERVICE_UNIMPLEMENTED, PK_GCM_DISPLAY_SERVICE, "): service gcm.display is unimplemented");
    CHECK(T, g_null_runs == 0);
    std::vector<char> j(pk_hle_registry_json("sample", nullptr, 0) + 1);
    pk_hle_registry_json("sample", j.data(), j.size());
    CHECK(T, std::string(j.data()).find("\"name\": \"sample.SetSource\", \"service\": null, \"status\": \"unimplemented\"") !=
                 std::string::npos);
}

static void t_need_version()
{
    const char* T = "need_version";
    static const pk_service_desc disp_v2 = {PK_HLE_ABI_VERSION, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION + 1,
                                            PK_SERVICE_NATIVE, &k_disp_ops, (uint32_t)sizeof k_disp_ops};
    static const pk_service_desc disp_short = {PK_HLE_ABI_VERSION, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION,
                                               PK_SERVICE_NATIVE, &k_disp_ops, (uint32_t)sizeof k_disp_ops - 8};
    // A bigger table than the need's is refused too: the size must be the need's exactly, as the version must.
    static const pk_service_desc disp_long = {PK_HLE_ABI_VERSION, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION,
                                              PK_SERVICE_NATIVE, &k_disp_ops, (uint32_t)sizeof k_disp_ops + 8};
    static const pk_service_desc guest_v0 = {PK_HLE_ABI_VERSION, PK_GUEST_SERVICE, 0, PK_SERVICE_NATIVE, &k_guest_ops,
                                             (uint32_t)sizeof k_guest_ops};
    // A version 1 provider answers registers only (no r1, so no stack arguments): a module written against 2 can't take it.
    static const pk_service_desc guest_v1 = {PK_HLE_ABI_VERSION, PK_GUEST_SERVICE, 1, PK_SERVICE_NATIVE, &k_guest_ops,
                                             (uint32_t)sizeof k_guest_ops};
    const char* tail_disp = "): service gcm.display has another interface version or table size";
    const char* tail_guest = "): service port.guest has another interface version or table size";
    struct Case {
        const pk_service_desc* guest;
        const pk_service_desc* disp;
        const char* service;
        const char* tail;
    } cases[] = {{&k_guest_desc, &disp_v2, PK_GCM_DISPLAY_SERVICE, tail_disp},
                 {&k_guest_desc, &disp_short, PK_GCM_DISPLAY_SERVICE, tail_disp},
                 {&k_guest_desc, &disp_long, PK_GCM_DISPLAY_SERVICE, tail_disp},
                 {&guest_v0, &k_disp_desc, PK_GUEST_SERVICE, tail_guest},
                 {&guest_v1, &k_disp_desc, PK_GUEST_SERVICE, tail_guest}};
    for (const Case& k : cases) {
        FakePort p;
        pk_guest_ctx c;
        fresh(p, c);
        CHECK(T, reg(k.guest, k.disp) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
        const void* slot = std::strcmp(k.service, PK_GUEST_SERVICE) == 0 ? g_guest_slot : g_disp_slot;
        check(T, slot == nullptr, std::string("the ") + k.service + " slot is NULL");
        expect_need_miss(T, c, PK_HLE_MISS_SERVICE_VERSION, k.service, k.tail);
        CHECK(T, g_null_runs == 0);
    }
}

static void t_need_order()
{
    const char* T = "need_order";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg(nullptr, nullptr) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    pk_hle_miss m{};
    CHECK(T, pk_hle_call_ex(NID_SET_SOURCE, &c, &m) == PK_HLE_UNIMPLEMENTED);
    CHECK(T, m.service && std::strcmp(m.service, PK_GCM_DISPLAY_SERVICE) == 0); // first by name, not by registration
    // The row's own service is checked before its module's needs.
    fresh(p, c);
    CHECK(T, pk_nid_register_module(&k_own, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_need_own, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    m = pk_hle_miss{};
    CHECK(T, pk_hle_call_ex(NID_OWN_SERVICE, &c, &m) == PK_HLE_UNIMPLEMENTED && m.why == PK_HLE_MISS_SERVICE_MISSING &&
                 m.service && std::strcmp(m.service, "own.svc") == 0);
    pk_nid_entry e{};
    CHECK(T, pk_nid_lookup(NID_OWN_SERVICE, &e) == PK_HLE_UNIMPLEMENTED && e.miss_service && std::strcmp(e.miss_service, "own.svc") == 0);
    CHECK(T, g_own_slot == nullptr);
}

static void t_need_refusals()
{
    const char* T = "need_refusals";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    pk_service_need n = k_need_guest;
    n.abi = PK_HLE_ABI_VERSION + 1;
    CHECK(T, pk_service_need_register(&n, g_err, sizeof g_err) == PK_HLE_ABI);
    CHECK(T, std::strstr(g_err, "need of module sample for service port.guest") != nullptr);
    pk_hle_reset_for_tests();
    n = k_need_guest;
    n.module = nullptr;
    CHECK(T, pk_service_need_register(&n, g_err, sizeof g_err) == PK_HLE_BAD);
    pk_hle_reset_for_tests();
    n = k_need_guest;
    n.service = "";
    CHECK(T, pk_service_need_register(&n, g_err, sizeof g_err) == PK_HLE_BAD);
    pk_hle_reset_for_tests();
    n.service = nullptr;
    CHECK(T, pk_service_need_register(&n, g_err, sizeof g_err) == PK_HLE_BAD);
    CHECK(T, pk_service_need_register(nullptr, g_err, sizeof g_err) == PK_HLE_BAD);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_BAD); // a refused need fails start
    pk_hle_reset_for_tests();
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_service_need_register(&k_need_guest, g_err, sizeof g_err) == PK_HLE_FROZEN);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_FROZEN);
}

static void t_queue_full()
{
    const char* T = "queue_full";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg(&k_guest_desc, &k_disp_desc) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    g_disp.capacity = 1;
    const pk::hle::Guest g(&k_guest_ops, &c);
    pk::hle::GcmDisplay d(&k_disp_ops);
    const pk_flip_request r = pk::hle::GcmDisplay::display_buffer(0);
    CHECK(T, d.queue_flip(r, g) == PK_DISPLAY_OK && g_disp.queued.size() == 1);
    CHECK(T, d.queue_flip(r, g) == PK_DISPLAY_QUEUE_FULL && g_disp.queued.size() == 1);
    CHECK(T, d_queue(&g_disp, &r) == PK_DISPLAY_QUEUE_FULL && g_disp.queued.size() == 1);
    CHECK(T, PK_DISPLAY_QUEUE_FULL == 4);
    // The sample row turns it into its own error result.
    put_be32(p, 0x1000, 0x0A);
    put_be32(p, 0x1004, 0x1400);
    put_be16(p, 0x1008, 1280);
    put_be16(p, 0x100A, 720);
    c.gpr[3] = 0x1000;
    c.gpr[5] = 0;
    CHECK(T, pk_hle_call(NID_SET_SOURCE, &c) == PK_HLE_OK && c.gpr[3] == (uint64_t)(int64_t)k_err_full);
    CHECK(T, g_disp.queued.size() == 1);
    CHECK(T, p.fatals.empty()); // a full queue is an answer, not a fault
    CHECK(T, complete_flip(g_disp) && g_disp.queued.empty());
    c.gpr[3] = 0x1000;
    CHECK(T, pk_hle_call(NID_SET_SOURCE, &c) == PK_HLE_OK && c.gpr[3] == 0 && g_disp.queued.size() == 1);
}

static void t_queue_provider_contract()
{
    const char* T = "queue_provider_contract";
    for (int rc : {1, 2, 3, 6, 7, -22}) { // 1-3: a provider never sees a request the check refuses
        FakePort p;
        pk_guest_ctx c{};
        c.port = &p;
        g_disp = FakeDisplay{};
        g_disp.force = true;
        g_disp.force_rc = rc;
        const pk::hle::Guest g(&k_guest_ops, &c);
        const int q = pk::hle::GcmDisplay(&k_disp_ops).queue_flip(pk::hle::GcmDisplay::display_buffer(0), g);
        const std::string tag = "provider answer " + std::to_string(rc);
        check(T, q != rc && q == PK_DISPLAY_PROVIDER_FAULT, tag + ": not passed through (got " + std::to_string(q) + ")");
        check(T, p.fatals.size() == 1 && p.fatals_of(PK_GUEST_FATAL_SERVICE) == 1, tag + ": one service fatal");
        const std::string want = "gcm.display queue_flip returned " + std::to_string(rc) + " (a provider answers a checked request with 0 or 4)";
        check(T, !p.fatals.empty() && p.fatals[0].text == want, tag + ": text '" + (p.fatals.empty() ? "" : p.fatals[0].text) + "'");
        check(T, g_disp.queued.empty(), tag + ": nothing queued");
    }
    CHECK(T, std::strcmp(pk_guest_fatal_name(PK_GUEST_FATAL_SERVICE), "service") == 0);
}

static void t_guest_mem_refuse()
{
    const char* T = "guest_mem_refuse";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    const pk::hle::GuestMem m(&k_guest_ops, &c);
    const uint32_t ea = (uint32_t)(k_window - 2);
    std::memset(p.host.data() + ea, 0x33, 2);
    CHECK(T, !m.ok(ea, 4) && p.fatals.empty());
    CHECK(T, m.refuse("demo.Out", ea, 4) == false);
    CHECK(T, p.fatals.size() == 1 && p.fatals_of(PK_GUEST_FATAL_MEM) == 1);
    CHECK(T, !p.fatals.empty() && p.fatals[0].text == "demo.Out of 4 bytes at guest 0x0000FFFE: outside the guest window");
    CHECK(T, p.host[ea] == 0x33 && p.host[ea + 1] == 0x33 && p.guard_intact()); // nothing written
    CHECK(T, m.refuse("demo.Out", 0, 4) == false && p.fatals.size() == 2 &&
                 p.fatals[1].text == "demo.Out of 4 bytes at guest 0x00000000: a null address");
}

static void t_sample_out_params()
{
    const char* T = "sample_out_params";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg(&k_guest_desc, &k_disp_desc) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    c.gpr[3] = 0x2000;
    c.gpr[4] = 0;
    c.gpr[5] = 0x2010;
    CHECK(T, pk_hle_call(NID_BUFFER_SIZES, &c) == PK_HLE_OK && c.gpr[3] == 0);
    CHECK(T, get_be32(p, 0x2000) == 0x1000 && get_be32(p, 0x2010) == 0x3000 && p.fatals.empty()); // null skipped
    // The second is bad: one report naming it, and none of the three written.
    c.gpr[3] = 0x2100;
    c.gpr[4] = (uint32_t)(k_window - 2);
    c.gpr[5] = 0x2110;
    CHECK(T, pk_hle_call(NID_BUFFER_SIZES, &c) == PK_HLE_OK && c.gpr[3] == (uint64_t)(int64_t)k_err_addr);
    CHECK(T, get_be32(p, 0x2100) == 0 && get_be32(p, 0x2110) == 0 && p.host[k_window - 2] == 0 && p.guard_intact());
    CHECK(T, p.fatals.size() == 1 &&
                 p.fatals[0].text == "sample.BufferSizes out-parameter of 4 bytes at guest 0x0000FFFE: outside the guest window");
}

// ------------------------------------------------------------------------------- arguments past r10, on the stack
// The 64-bit PowerPC ELF ABI: argument i (0-based) is in r(3 + i) for i < 8, and the caller's parameter save area
// holds a doubleword slot for every argument at r1 + 0x30 + 8 * i, so the ninth (i = 8) is at r1 + 0x70 and the tenth
// at r1 + 0x78. The values below differ in every slot and register a wrong reader could land on.
static const uint32_t k_sp = 0x8000;
static const uint64_t k_r10 = 0x0000000000A10A10ull;
static const uint64_t k_slot7 = 0x0000000000707070ull;      // r1 + 0x68: argument 7's slot (an off-by-8 reader)
static const uint64_t k_arg8 = 0xDEADBEEF00012345ull;       // r1 + 0x70: high word non-zero
static const uint64_t k_arg9 = 0x0000000100C0FFEEull;       // r1 + 0x78
static const uint64_t k_slot10 = 0x0000000000BBBBBBull;     // r1 + 0x80
static void put_be64(FakePort& p, uint32_t ea, uint64_t v) { pk::hle::be_store64(p.host.data() + ea, v); }
static void stack_frame(FakePort& p, pk_guest_ctx& c, uint64_t r1)
{
    for (unsigned i = 0; i < 8; i++) c.gpr[3 + i] = 0x300 + i;
    c.gpr[10] = k_r10;
    c.gpr[1] = r1;
    const uint32_t sp = (uint32_t)r1;
    put_be64(p, sp + 0x68, k_slot7);
    put_be64(p, sp + 0x70, k_arg8);
    put_be64(p, sp + 0x78, k_arg9);
    put_be64(p, sp + 0x80, k_slot10);
}
// Whether a reader of argument n gets the nine and ten argument calls right; the must-fail control runs the same
// checks on a wrong reader.
using ArgReader = std::function<uint64_t(const pk::hle::Guest&, unsigned)>;
static bool nine_ten_ok(const ArgReader& rd, const pk::hle::Guest& g, std::string* why)
{
    for (unsigned i = 0; i < 8; i++)
        if (rd(g, i) != g.r(3 + i)) { *why = "argument " + std::to_string(i); return false; }
    if (rd(g, 8) != k_arg8) { *why = "argument 8"; return false; }
    if (rd(g, 9) != k_arg9) { *why = "argument 9"; return false; }
    return true;
}

static void t_stack_args()
{
    const char* T = "stack_args";
    CHECK(T, PK_GUEST_VERSION == 2u);
    for (uint64_t r1 : {(uint64_t)k_sp, (uint64_t)(0xFFFFFFFF00000000ull | k_sp)}) { // r1's high word is dropped, as r32 drops it
        FakePort p;
        pk_guest_ctx c{};
        c.port = &p;
        stack_frame(p, c, r1);
        const pk::hle::Guest g(&k_guest_ops, &c);
        char tag[64];
        std::snprintf(tag, sizeof tag, "r1 0x%016llX", (unsigned long long)r1);
        bool regs = true;
        for (unsigned i = 0; i < 8; i++) regs = regs && g.arg(i) == c.gpr[3 + i] && g.arg32(i) == (uint32_t)c.gpr[3 + i];
        check(T, regs, std::string(tag) + ": arguments 0..7 are r3..r10");
        check(T, g.arg(8) == k_arg8, std::string(tag) + ": argument 8 is the big-endian doubleword at r1+0x70");
        check(T, g.arg32(8) == 0x00012345u, std::string(tag) + ": arg32(8) is its low word, as r32 truncates a register");
        check(T, g.arg(9) == k_arg9 && g.arg32(9) == 0x00C0FFEEu, std::string(tag) + ": argument 9 is at r1+0x78");
        check(T, g.arg(8) != k_r10 && g.arg(8) != k_slot7 && g.arg(9) != k_slot10, std::string(tag) + ": no neighbour read");
        check(T, p.fatals.empty(), std::string(tag) + ": no report");
        std::string why;
        check(T, nine_ten_ok([](const pk::hle::Guest& x, unsigned n) { return x.arg(n); }, g, &why), std::string(tag) + ": " + why);
    }
}

// Must-fail control: a reader that answers r10 for the ninth argument (the register-only reading of v1) fails the
// same check, naming argument 8.
static void t_stack_args_control()
{
    const char* T = "stack_args_control";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    stack_frame(p, c, k_sp);
    const pk::hle::Guest g(&k_guest_ops, &c);
    std::string why;
    const ArgReader r10_for_8 = [](const pk::hle::Guest& x, unsigned n) { return n >= 8 ? x.r(10) : x.arg(n); };
    CHECK(T, !nine_ten_ok(r10_for_8, g, &why) && why == "argument 8");
    const ArgReader off_by_8 = [](const pk::hle::Guest& x, unsigned n) { return n >= 8 ? x.mem().r64(x.r32(1) + 0x68 + 8 * (n - 8)) : x.arg(n); };
    CHECK(T, !nine_ten_ok(off_by_8, g, &why) && why == "argument 8");
}

// A slot outside the window, straddling its end, or past 4 GiB is the provider's mem fatal naming the argument and 0,
// with nothing written and no crash.
static void t_stack_arg_refused()
{
    const char* T = "stack_arg_refused";
    struct Case {
        uint64_t r1;
        unsigned n;
        const char* text;
    } cases[] = {
        {k_window - 0x70 - 4, 8, "stack argument 8 at r1+0x70 of 8 bytes at guest 0x0000FFFC: outside the guest window"},
        {k_window, 8, "stack argument 8 at r1+0x70 of 8 bytes at guest 0x00010070: outside the guest window"},
        {k_window - 0x78, 9, "stack argument 9 at r1+0x78 of 8 bytes at guest 0x00010000: outside the guest window"},
        {0xFFFFFFF0u, 8, "stack argument 8 at r1+0x70 with r1 0xFFFFFFF0: the slot is past the 32-bit guest space"},
        {0xFFFFFF90u, 8, "stack argument 8 at r1+0x70 with r1 0xFFFFFF90: the slot is past the 32-bit guest space"},
    };
    for (const Case& k : cases) {
        FakePort p;
        pk_guest_ctx c{};
        c.port = &p;
        for (uint64_t i = 0; i < k_window; i++) p.host[i] = 0x5A; // every in-window byte non-zero: a wrapped read shows
        c.gpr[1] = k.r1;
        c.gpr[10] = k_r10;
        const pk::hle::Guest g(&k_guest_ops, &c);
        const uint64_t v = g.arg(k.n);
        char tag[64];
        std::snprintf(tag, sizeof tag, "r1 0x%08llX argument %u", (unsigned long long)k.r1, k.n);
        check(T, v == 0, std::string(tag) + ": 0");
        check(T, p.fatals.size() == 1 && p.fatals_of(PK_GUEST_FATAL_MEM) == 1, std::string(tag) + ": one mem fatal");
        check(T, !p.fatals.empty() && p.fatals[0].text == k.text,
              std::string(tag) + ": text '" + (p.fatals.empty() ? "" : p.fatals[0].text) + "'");
        check(T, p.guard_intact(), std::string(tag) + ": guard intact");
    }
    // In the window up to its last byte is fine: the slot ends exactly at the window's end.
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    c.gpr[1] = k_window - 0x78;
    put_be64(p, (uint32_t)(k_window - 8), k_arg8);
    CHECK(T, pk::hle::Guest(&k_guest_ops, &c).arg(8) == k_arg8 && p.fatals.empty());
}

// A save-data style row: nine arguments, the ninth a userdata pointer that its callback gets back in r3.
static void t_stack_arg_userdata()
{
    const char* T = "stack_arg_userdata";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    stack_frame(p, c, k_sp);
    put_be32(p, 0x3000, 0x00400000); // the callback's descriptor
    c.gpr[3] = 0x3000;
    p.funcs[0x00400000] = [](pk_guest_ctx* x) { return x->gpr[3]; };
    const pk::hle::Guest g(&k_guest_ops, &c);
    const uint64_t got = g.caller().call(g.r32(3), {g.arg32(8)});
    CHECK(T, got == 0x00012345u && p.calls.size() == 1 && p.calls[0].regs[0] == 0x00012345u && p.fatals.empty());
}

// ------------------------------------------------------------------------- r1 is the import's entry value
// A row that calls back into lifted code and only then reads its ninth and tenth arguments. The arguments live in the
// import's caller's frame, so they must come from r1 as it was when the row was entered, not from the live register,
// which the callback may have moved. r3: the callback's descriptor; the callback gets the ninth argument's low word.
static const void* g_entry_slot = nullptr;
static struct {
    uint64_t arg8_before, arg8, arg9, r1_live;
} g_entry;
static void entry_callback_then_args(pk_guest_ctx* c)
{
    const pk::hle::Guest g(g_entry_slot, c); // the view is made at the handler's entry, before any call
    g_entry.arg8_before = g.arg(8);
    g.caller().call(g.r32(3), {g.arg32(8)});
    g_entry.arg8 = g.arg(8);
    g_entry.arg9 = g.arg(9);
    g_entry.r1_live = g.r(1);
    g.ret(g.arg(8));
}
enum : uint32_t { NID_ENTRY = 0x5E000001 };
static const pk_nid_row k_entry_rows[] = {{NID_ENTRY, "entry.CallbackThenArgs", entry_callback_then_args, nullptr, 0}};
static const pk_nid_module k_entry = {PK_HLE_ABI_VERSION, "entry", k_entry_rows, 1};
static const pk_service_need k_need_entry = {PK_HLE_ABI_VERSION, &k_entry, PK_GUEST_SERVICE, 2u,
                                             (uint32_t)sizeof(pk_guest_ops), &g_entry_slot};
static const uint32_t k_moved_sp = k_sp - 0x200;            // the callback's frame
static const uint64_t k_moved8 = 0x0000000000F00D08ull;     // its r1 + 0x70: what a live-r1 reader gets
static const uint64_t k_moved9 = 0x0000000000F00D09ull;     // its r1 + 0x78

static void t_stack_arg_entry_r1()
{
    const char* T = "stack_arg_entry_r1";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    g_entry = {};
    CHECK(T, pk_nid_register_module(&k_entry, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_need_entry, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK && g_entry_slot == &k_guest_ops);
    stack_frame(p, c, k_sp);
    put_be64(p, k_moved_sp + 0x70, k_moved8);
    put_be64(p, k_moved_sp + 0x78, k_moved9);
    put_be32(p, 0x3000, 0x00400000);
    c.gpr[3] = 0x3000;
    p.funcs[0x00400000] = [](pk_guest_ctx* x) { return x->gpr[3]; };
    p.r1_after_call = k_moved_sp;
    CHECK(T, pk_hle_call(NID_ENTRY, &c) == PK_HLE_OK);
    CHECK(T, p.calls.size() == 1 && p.calls[0].regs[0] == 0x00012345u); // the callback ran, with the ninth argument
    CHECK(T, c.gpr[1] == k_moved_sp && g_entry.r1_live == k_moved_sp); // the premise: the callback really moved r1
    CHECK(T, g_entry.arg8_before == k_arg8);
    check(T, g_entry.arg8 == k_arg8, "argument 8 after the callback is the entry frame's r1+0x70, not the moved one's");
    check(T, g_entry.arg9 == k_arg9, "argument 9 after the callback is the entry frame's r1+0x78");
    CHECK(T, c.gpr[3] == k_arg8);
    CHECK(T, p.fatals.empty());
    // A copy keeps the entry r1; a view made after the move takes the moved frame, so a handler makes its view first.
    FakePort q;
    pk_guest_ctx d{};
    d.port = &q;
    stack_frame(q, d, k_sp);
    put_be64(q, k_moved_sp + 0x70, k_moved8);
    put_be64(q, k_moved_sp + 0x78, k_moved9);
    const pk::hle::Guest g(&k_guest_ops, &d);
    d.gpr[1] = k_moved_sp;
    const pk::hle::Guest copy = g;
    CHECK(T, g.arg(8) == k_arg8 && copy.arg(8) == k_arg8 && copy.arg(9) == k_arg9);
    CHECK(T, g.r(1) == k_moved_sp); // r(1) stays the live register
    const pk::hle::Guest late(&k_guest_ops, &d);
    CHECK(T, late.arg(8) == k_moved8 && late.arg(9) == k_moved9 && q.fatals.empty());
}

// ----------------------------------------------------------------------------- both version directions refused
// The registry hands a need its table only when the provider's version equals the need's (pk_service_ops). Neither
// direction of a port.guest mismatch is accepted: a version 1 provider can't serve a need of 2 (it refuses r1), and
// a version 2 provider is refused for a need of 1. The sample module's need of PK_GUEST_VERSION (2) is the control.
static const pk_service_need k_need_guest_v1 = {PK_HLE_ABI_VERSION, &k_sample, PK_GUEST_SERVICE, 1u,
                                                (uint32_t)sizeof(pk_guest_ops), &g_guest_slot};
static const pk_service_desc k_guest_v1_desc = {PK_HLE_ABI_VERSION, PK_GUEST_SERVICE, 1, PK_SERVICE_NATIVE,
                                                &k_guest_ops, (uint32_t)sizeof k_guest_ops};
static bool reg_guest(const pk_service_need* need, const pk_service_desc* guest)
{
    return pk_nid_register_module(&k_sample, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_nid_register_module(&k_plain, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_need_register(need, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_need_register(&k_need_disp, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(guest, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(&k_disp_desc, g_err, sizeof g_err) == PK_HLE_OK;
}
static void guest_direction_refused(const char* T, const pk_service_need* need, const pk_service_desc* guest)
{
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, reg_guest(need, guest) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK); // refused per row, not at start
    check(T, g_guest_slot == nullptr, "the port.guest slot is NULL");
    CHECK(T, g_disp_slot == &k_disp_ops);
    expect_need_miss(T, c, PK_HLE_MISS_SERVICE_VERSION, PK_GUEST_SERVICE,
                     "): service port.guest has another interface version or table size");
    CHECK(T, g_null_runs == 0);
}
static void t_guest_v1_provider_v2_need() { guest_direction_refused("guest_v1_provider_v2_need", &k_need_guest, &k_guest_v1_desc); }
static void t_guest_v2_provider_v1_need() { guest_direction_refused("guest_v2_provider_v1_need", &k_need_guest_v1, &k_guest_desc); }
static void t_guest_v2_provider_v2_need()
{
    const char* T = "guest_v2_provider_v2_need";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    CHECK(T, k_need_guest.version == 2u && k_guest_desc.version == PK_GUEST_VERSION);
    CHECK(T, reg_guest(&k_need_guest, &k_guest_desc) && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, g_guest_slot == &k_guest_ops && g_disp_slot == &k_disp_ops);
    for (unsigned f = 1; f <= 4; f++) c.fpr[f] = 0.25 * f;
    CHECK(T, pk_hle_call(NID_SUM4F, &c) == PK_HLE_OK && c.fpr[1] == 2.5 && g_sample_runs == 1 && p.fatals.empty());
}

// ------------------------------------------------------------------------------- float arguments and slots
// f(int a, double d, int b, int c3, int c4, int c5, int c6, int c7, int s8): every argument takes one parameter save
// area slot, the double included, so b is argument 2 in r5 and s8 is argument 8 at r1 + 0x70. The double is in f1;
// its slot's GPR (r4) is skipped by the caller, so arg(1) is whatever r4 holds and never the double. A float is read
// with f(k), k counting float arguments from 1.
static void t_float_arg_slots()
{
    const char* T = "float_arg_slots";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    stack_frame(p, c, k_sp);
    c.gpr[3] = 0xA0;
    c.gpr[4] = 0x0000000000BAD004ull; // skipped by the caller: not the double's bits
    c.gpr[5] = 0xB0;
    c.fpr[1] = -6.5;
    const pk::hle::Guest g(&k_guest_ops, &c);
    uint64_t bits;
    const double d = -6.5;
    std::memcpy(&bits, &d, 8);
    CHECK(T, g.arg(0) == 0xA0 && g.arg(2) == 0xB0 && g.f(1) == -6.5);
    CHECK(T, g.arg(1) == 0x0000000000BAD004ull && g.arg(1) != bits); // arg(n) reads a GPR or a slot, never an FPR
    CHECK(T, g.arg(8) == k_arg8 && g.arg(9) == k_arg9); // later slots counted with the double's
    CHECK(T, p.fatals.empty());
}

// ------------------------------------------------------------------------------------- no wrap past 4 GiB
// A window may be larger than the 32-bit guest space (a port that maps more host bytes than the guest addresses), but a
// guest range never goes past 4 GiB: [ea, ea + n) must end at or below 2^32, or it would wrap to low addresses.
static void t_window_4gib_end()
{
    const char* T = "window_4gib_end";
    const pk_guest_window big{reinterpret_cast<uint8_t*>(uintptr_t(0x1000)), 0x100001000ull}; // bounds only, never read
    CHECK(T, pk_guest_window_ok(&big, 0xFFFFFF80u, 0x80) == 1);  // ends exactly at 4 GiB
    CHECK(T, pk_guest_window_ok(&big, 0xFFFFFFFFu, 1) == 1);
    CHECK(T, pk_guest_window_ok(&big, 0xFFFFFF80u, 0x200) == 0); // would wrap to 0x00000000..0x00000180
    CHECK(T, pk_guest_window_ok(&big, 0xFFFFFFFFu, 2) == 0);
    CHECK(T, pk_guest_window_ok(&big, 1, 0xFFFFFFFFull) == 1 && pk_guest_window_ok(&big, 1, 0x100000000ull) == 0);
}

// The module's view guards the same end itself, whatever its provider checks: a provider here that accepts any range
// ending inside a window larger than 4 GiB (64-bit sums, no 2^32 end) never sees a wrapping fill, read or write.
static std::vector<std::pair<uint32_t, uint64_t>> g_loose_moves;
static int l_ok(pk_guest_ctx*, uint32_t ea, uint64_t n) { return ea != 0 && (uint64_t)ea + n <= 0x100001000ull; }
static int l_read(pk_guest_ctx* c, uint32_t ea, void* dst, uint64_t n)
{
    if (!l_ok(c, ea, n)) return f_fatal(c, PK_GUEST_FATAL_MEM, "loose mem_read refused"), 0;
    g_loose_moves.push_back({ea, n});
    if (n) std::memset(dst, 0x77, (size_t)n);
    return 1;
}
static int l_write(pk_guest_ctx* c, uint32_t ea, const void*, uint64_t n)
{
    if (!l_ok(c, ea, n)) return f_fatal(c, PK_GUEST_FATAL_MEM, "loose mem_write refused"), 0;
    g_loose_moves.push_back({ea, n});
    return 1;
}
static const pk_guest_ops k_loose_ops = {f_call, f_gpr, f_fpr, f_set_r3, f_set_f1, l_ok, l_read, l_write, f_fatal};

static void t_guestmem_no_wrap()
{
    const char* T = "guestmem_no_wrap";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    g_loose_moves.clear();
    const pk::hle::GuestMem m(&k_loose_ops, &c);
    uint8_t b[0x200];
    std::memset(b, 0x11, sizeof b);
    check(T, !m.fill(0xFFFFFF80u, 0, 0x200), "fill across 4 GiB refused");
    check(T, !m.read(0xFFFFFF80u, b, 0x200) && b[0] == 0x11 && b[0x1FF] == 0x11, "read across 4 GiB refused, buffer unchanged");
    check(T, !m.write(0xFFFFFF80u, b, 0x200), "write across 4 GiB refused");
    check(T, m.r32(0xFFFFFFFEu) == 0 && !m.w32(0xFFFFFFFEu, 1), "a 4-byte access at 0xFFFFFFFE refused");
    check(T, g_loose_moves.empty(), "the provider moved nothing (" + std::to_string(g_loose_moves.size()) + " moves)");
    CHECK(T, p.fatals.size() == 5 && p.fatals_of(PK_GUEST_FATAL_MEM) == 5);
    CHECK(T, !p.fatals.empty() && p.fatals[0].text == "fill of 512 bytes at guest 0xFFFFFF80: outside the guest window");
    // Up to the end exactly is fine.
    p.fatals.clear();
    CHECK(T, m.fill(0xFFFFFF00u, 0, 0x100) && m.read(0xFFFFFF80u, b, 0x80) && m.write(0xFFFFFF80u, b, 0x80));
    CHECK(T, p.fatals.empty() && g_loose_moves.size() == 3 && g_loose_moves[0].first == 0xFFFFFF00u);
}

// ------------------------------------------------------------------------------- zero-length accesses
// One rule for 0 bytes, the provider's: at a valid address it is true and moves nothing; at a null address or one
// outside the window it is the mem fatal and false, as any other length there is.
static void t_mem_zero_length()
{
    const char* T = "mem_zero_length";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    const pk::hle::GuestMem m(&k_guest_ops, &c);
    uint8_t b[4] = {0x11, 0x11, 0x11, 0x11};
    CHECK(T, m.read(0x100, b, 0) && m.write(0x100, b, 0) && m.fill(0x100, 0xCD, 0) && p.fatals.empty());
    CHECK(T, m.read(0x100, nullptr, 0) && m.write(0x100, nullptr, 0) && p.fatals.empty());
    check(T, !m.read(0, b, 0), "read of 0 bytes at a null address refused");
    check(T, !m.write(0, b, 0), "write of 0 bytes at a null address refused");
    check(T, !m.fill(0, 0xCD, 0), "fill of 0 bytes at a null address refused");
    check(T, !m.read((uint32_t)k_window + 0x10, b, 0), "read of 0 bytes outside the window refused");
    check(T, !m.write((uint32_t)k_window + 0x10, b, 0), "write of 0 bytes outside the window refused");
    check(T, p.fatals.size() == 5 && p.fatals_of(PK_GUEST_FATAL_MEM) == 5, "one mem fatal each (" + std::to_string(p.fatals.size()) + ")");
    CHECK(T, p.fatals.size() > 2 && p.fatals[2].text == "fill of 0 bytes at guest 0x00000000: a null address");
    CHECK(T, b[0] == 0x11 && p.host[0x100] == 0 && p.guard_intact());
}

// ------------------------------------------------------------------------------------ a slot shared by needs
// Two modules may share one slot only with the same need (service, version, table size): then the freeze gives both
// the same answer. A second need on the slot that differs is refused at registration, naming both, and fails start;
// otherwise the later failing need would write NULL over the earlier one's table while its rows still run.
static const void* g_shared_slot = nullptr;
static int g_shared_runs = 0, g_shared_null = 0;
static void shared_row(pk_guest_ctx*) { g_shared_runs++; if (!g_shared_slot) g_shared_null++; }
static const pk_nid_row k_sa_rows[] = {{0x5F000001, "sa.Fn", shared_row, nullptr, 0}};
static const pk_nid_row k_sb_rows[] = {{0x5F000002, "sb.Fn", shared_row, nullptr, 0}};
static const pk_nid_module k_sa = {PK_HLE_ABI_VERSION, "sa", k_sa_rows, 1};
static const pk_nid_module k_sb = {PK_HLE_ABI_VERSION, "sb", k_sb_rows, 1};
static const pk_service_need k_sa_need = {PK_HLE_ABI_VERSION, &k_sa, PK_GUEST_SERVICE, 2u, (uint32_t)sizeof(pk_guest_ops), &g_shared_slot};
static const pk_service_need k_sb_need_v1 = {PK_HLE_ABI_VERSION, &k_sb, PK_GUEST_SERVICE, 1u, (uint32_t)sizeof(pk_guest_ops), &g_shared_slot};
static const pk_service_need k_sb_need_v2 = {PK_HLE_ABI_VERSION, &k_sb, PK_GUEST_SERVICE, 2u, (uint32_t)sizeof(pk_guest_ops), &g_shared_slot};
static const pk_service_need k_sb_need_disp = {PK_HLE_ABI_VERSION, &k_sb, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION,
                                               (uint32_t)sizeof(pk_gcm_display_ops), &g_shared_slot};
static void t_need_shared_slot()
{
    const char* T = "need_shared_slot";
    for (const pk_service_need* other : {&k_sb_need_v1, &k_sb_need_disp}) {
        FakePort p;
        pk_guest_ctx c;
        fresh(p, c);
        g_shared_runs = g_shared_null = 0;
        const std::string tag = std::string("sb needs ") + other->service + " v" + std::to_string(other->version);
        CHECK(T, pk_nid_register_module(&k_sa, g_err, sizeof g_err) == PK_HLE_OK &&
                     pk_nid_register_module(&k_sb, g_err, sizeof g_err) == PK_HLE_OK &&
                     pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK &&
                     pk_service_register(&k_disp_desc, g_err, sizeof g_err) == PK_HLE_OK &&
                     pk_service_need_register(&k_sa_need, g_err, sizeof g_err) == PK_HLE_OK);
        const int st = pk_service_need_register(other, g_err, sizeof g_err);
        check(T, st == PK_HLE_DUP, tag + ": a second, different need on the slot is refused (status " + pk_hle_status_name(st) + ")");
        check(T, std::strstr(g_err, "module sa") && std::strstr(g_err, "module sb") && std::strstr(g_err, "slot"),
              tag + ": the message names both needs: '" + g_err + "'");
        check(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_DUP, tag + ": start fails");
        pk_hle_call(0x5F000001, &c);
        pk_hle_call(0x5F000002, &c);
        check(T, g_shared_null == 0, tag + ": no row ran with a NULL slot (" + std::to_string(g_shared_null) + ")");
    }
    // The same need twice on one slot is fine: both modules get the table and run.
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    g_shared_runs = g_shared_null = 0;
    CHECK(T, pk_nid_register_module(&k_sa, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_nid_register_module(&k_sb, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_sa_need, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_sb_need_v2, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, g_shared_slot == &k_guest_ops);
    CHECK(T, pk_hle_call(0x5F000001, &c) == PK_HLE_OK && pk_hle_call(0x5F000002, &c) == PK_HLE_OK && g_shared_runs == 2 &&
                 g_shared_null == 0);
}

// ------------------------------------------------------------------------- calls racing the freeze (TSan)
// Guest threads call a row of a needs-module while the main thread freezes. Before the freeze every call is
// PK_HLE_NOT_FROZEN and runs nothing; after it, the row runs with its slot set. Under TSan, no data race on the rows,
// the resolved needs or the slot.
static const void* g_spin_slot = nullptr;
static std::atomic<int> g_spin_runs{0}, g_spin_null{0};
static void spin_row(pk_guest_ctx* c)
{
    if (!g_spin_slot) {
        g_spin_null++;
        return;
    }
    g_spin_runs++;
    const pk::hle::Guest g(g_spin_slot, c);
    g.ret(g.r(3) + 1);
}
static const pk_nid_row k_spin_rows[] = {{0x5F000010, "spin.Inc", spin_row, nullptr, 0}};
static const pk_nid_module k_spin = {PK_HLE_ABI_VERSION, "spin", k_spin_rows, 1};
static const pk_service_need k_spin_need = {PK_HLE_ABI_VERSION, &k_spin, PK_GUEST_SERVICE, 2u, (uint32_t)sizeof(pk_guest_ops), &g_spin_slot};
static void t_need_threads()
{
    const char* T = "need_threads";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    g_spin_runs = 0;
    g_spin_null = 0;
    CHECK(T, pk_nid_register_module(&k_spin, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_spin_need, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK);
    const int N = 4, want_ok = 2000;
    std::atomic<int> not_frozen{0}, other{0}, wrong{0}, ok{0};
    std::vector<std::thread> threads;
    for (int t = 0; t < N; t++)
        threads.emplace_back([&, t] {
            FakePort mine;
            pk_guest_ctx x{};
            x.port = &mine;
            int seen = 0;
            for (uint64_t i = 1; seen < want_ok; i++) {
                x.gpr[3] = (uint64_t)t << 32 | i;
                const int st = pk_hle_call(0x5F000010, &x);
                if (st == PK_HLE_NOT_FROZEN) {
                    not_frozen++;
                    if (x.gpr[3] != ((uint64_t)t << 32 | i)) wrong++; // nothing ran, the block untouched
                } else if (st == PK_HLE_OK) {
                    seen++;
                    ok++;
                    if (x.gpr[3] != ((uint64_t)t << 32 | i) + 1) wrong++;
                } else
                    other++;
            }
        });
    while (not_frozen.load() < 200) std::this_thread::yield();
    const int runs_before = g_spin_runs.load();
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    for (std::thread& th : threads) th.join();
    CHECK(T, runs_before == 0); // nothing ran before the freeze
    CHECK(T, not_frozen.load() >= 200 && ok.load() == N * want_ok && other.load() == 0 && wrong.load() == 0);
    CHECK(T, g_spin_runs.load() == N * want_ok && g_spin_null.load() == 0 && g_spin_slot == &k_guest_ops);
}

// ------------------------------------------------------------------------------- a need of an unnamed module
// A need names its module in messages, so a module without a name (NULL or empty) is refused at registration
// (PK_HLE_BAD), as an unnamed module is, and start fails. The reviewer's case: the unnamed module's need also clashes
// with an earlier need's slot, which must be refused the same way, not crash while the message is built.
static const void* g_unnamed_slot = nullptr;
static void t_need_module_unnamed()
{
    const char* T = "need_module_unnamed";
    static const pk_nid_module no_name = {PK_HLE_ABI_VERSION, nullptr, k_plain_rows, 1};
    static const pk_nid_module empty_name = {PK_HLE_ABI_VERSION, "", k_plain_rows, 1};
    static const pk_service_need need_null = {PK_HLE_ABI_VERSION, &no_name, PK_GUEST_SERVICE, 2u,
                                              (uint32_t)sizeof(pk_guest_ops), &g_unnamed_slot};
    static const pk_service_need need_empty = {PK_HLE_ABI_VERSION, &empty_name, PK_GUEST_SERVICE, 2u,
                                               (uint32_t)sizeof(pk_guest_ops), &g_unnamed_slot};
    for (const pk_service_need* n : {&need_null, &need_empty}) {
        FakePort p;
        pk_guest_ctx c;
        fresh(p, c);
        const char* tag = n == &need_null ? "NULL module name" : "empty module name";
        const int st = pk_service_need_register(n, g_err, sizeof g_err);
        check(T, st == PK_HLE_BAD, std::string(tag) + ": refused as bad (status " + pk_hle_status_name(st) + ")");
        check(T, std::strstr(g_err, "module has no name") != nullptr, std::string(tag) + ": message '" + g_err + "'");
        check(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_BAD, std::string(tag) + ": start fails");
    }
    // The clash: a named module's need of version 2, then the unnamed module's need of version 1 on the same slot.
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    static const pk_service_need named_v2 = {PK_HLE_ABI_VERSION, &k_sa, PK_GUEST_SERVICE, 2u,
                                             (uint32_t)sizeof(pk_guest_ops), &g_unnamed_slot};
    static const pk_service_need unnamed_v1 = {PK_HLE_ABI_VERSION, &no_name, PK_GUEST_SERVICE, 1u,
                                               (uint32_t)sizeof(pk_guest_ops), &g_unnamed_slot};
    CHECK(T, pk_service_need_register(&named_v2, g_err, sizeof g_err) == PK_HLE_OK);
    std::printf("note %s: registering the clashing unnamed need (a crash here fails the run)\n", T);
    const int st = pk_service_need_register(&unnamed_v1, g_err, sizeof g_err);
    check(T, st == PK_HLE_BAD, std::string("the clashing unnamed need is refused as bad (status ") + pk_hle_status_name(st) + ")");
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_BAD);
}

// ---------------------------------------------------------- arguments 0..7 and f1..f4 are the entry values too
// handler(callback, out): calls the callback, then writes its result through the second argument. The provider runs
// the callback on the caller's own registers and restores nothing (clobber_after_call), so the live r4 is what the
// callback left: a wrong but valid address. arg32(1) must still be the out pointer the handler was called with, and
// f(1), f(2) the entry f1, f2; r(4) stays the live register.
static const void* g_after_slot = nullptr;
static struct {
    uint32_t arg1;
    uint64_t r4_live, arg8;
    double f1, f2;
} g_after;
static void after_callback_then_out(pk_guest_ctx* c)
{
    const pk::hle::Guest g(g_after_slot, c);
    g.caller().call(g.arg32(0), {});
    g_after.arg1 = g.arg32(1);
    g_after.r4_live = g.r(4);
    g_after.f1 = g.f(1);
    g_after.f2 = g.f(2);
    g_after.arg8 = g.arg(8);
    g.mem().w32(g.arg32(1), 0x600DF00Du);
    g.ret(0);
}
enum : uint32_t { NID_AFTER = 0x5E000002 };
static const pk_nid_row k_after_rows[] = {{NID_AFTER, "after.CallbackThenOut", after_callback_then_out, nullptr, 0}};
static const pk_nid_module k_after = {PK_HLE_ABI_VERSION, "after", k_after_rows, 1};
static const pk_service_need k_need_after = {PK_HLE_ABI_VERSION, &k_after, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                             (uint32_t)sizeof(pk_guest_ops), &g_after_slot};
static void t_args_after_call()
{
    const char* T = "args_after_call";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    g_after = {};
    CHECK(T, pk_nid_register_module(&k_after, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_need_after, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    stack_frame(p, c, k_sp);
    put_be32(p, 0x3000, 0x00400000);
    c.gpr[3] = 0x3000;
    c.gpr[4] = 0x2000; // the out pointer
    c.fpr[1] = 1.5;
    c.fpr[2] = 2.5;
    p.funcs[0x00400000] = [](pk_guest_ctx*) { return uint64_t(7); };
    p.clobber_after_call = true;
    CHECK(T, pk_hle_call(NID_AFTER, &c) == PK_HLE_OK);
    CHECK(T, p.calls.size() == 1 && c.gpr[4] == 0x5040 && g_after.r4_live == 0x5040); // the premise: r4 was destroyed
    check(T, g_after.arg1 == 0x2000, "arg32(1) after the callback is the entry r4, not what the callback left");
    check(T, get_be32(p, 0x2000) == 0x600DF00Du, "the result went to the out pointer the handler was called with");
    check(T, get_be32(p, 0x5040) == 0, "nothing was written at the address the callback left in r4");
    check(T, g_after.f1 == 1.5 && g_after.f2 == 2.5, "f(1), f(2) after the callback are the entry f1, f2");
    CHECK(T, g_after.arg8 == k_arg8);
    CHECK(T, p.fatals.empty());
    // A view made after the call takes the registers as they are then.
    const pk::hle::Guest late(&k_guest_ops, &c);
    CHECK(T, late.arg32(1) == 0x5040 && late.f(1) == -100.0 && late.r(4) == 0x5040);
}

// ------------------------------------------------------------- a need whose module has no registered rows
// A need finds its module's rows by the descriptor's address. A need naming a descriptor no registered module uses
// would hold nothing back: the reviewer's case is a static const descriptor in a header included by two files, one
// copy registering the rows and the other the need. Then, with port.guest missing, the rows run with a NULL table.
// The freeze must refuse such a need (PK_HLE_BAD), naming the need and the module, and nothing may run.
static const void* g_twin_slot = nullptr;
static int g_twin_null = 0;
static void twin_row(pk_guest_ctx* c)
{
    if (!g_twin_slot) {
        g_twin_null++; // ran without its table
        return;
    }
    pk::hle::Guest(g_twin_slot, c).ret(1);
}
static const pk_nid_row k_twin_rows[] = {{0x5F000020, "twin.Call", twin_row, nullptr, 0}};
static const pk_nid_module k_twin_a = {PK_HLE_ABI_VERSION, "twin", k_twin_rows, 1}; // the copy that registers rows
static const pk_nid_module k_twin_b = {PK_HLE_ABI_VERSION, "twin", k_twin_rows, 1}; // the copy the need names
static const pk_nid_module k_ghost = {PK_HLE_ABI_VERSION, "ghost", k_twin_rows, 1}; // never registered
// Static: the registry keeps the need's address (and the test reset clears its slot through it).
static const pk_service_need k_need_twin_a = {PK_HLE_ABI_VERSION, &k_twin_a, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                              (uint32_t)sizeof(pk_guest_ops), &g_twin_slot};
static const pk_service_need k_need_twin_b = {PK_HLE_ABI_VERSION, &k_twin_b, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                              (uint32_t)sizeof(pk_guest_ops), &g_twin_slot};
static const pk_service_need k_need_ghost = {PK_HLE_ABI_VERSION, &k_ghost, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                             (uint32_t)sizeof(pk_guest_ops), &g_twin_slot};
static void t_need_module_unregistered()
{
    const char* T = "need_module_unregistered";
    struct Case {
        const pk_service_need* need;
        const char* text;
    };
    for (const Case& k : {Case{&k_need_twin_b, "another descriptor with the same name"}, Case{&k_need_ghost, "no module named"}}) {
        FakePort p;
        pk_guest_ctx c;
        fresh(p, c);
        g_twin_null = 0;
        const char* name = k.need->module->name;
        CHECK(T, pk_nid_register_module(&k_twin_a, g_err, sizeof g_err) == PK_HLE_OK &&
                     pk_service_need_register(k.need, g_err, sizeof g_err) == PK_HLE_OK); // port.guest missing
        const int st = pk_hle_freeze(g_err, sizeof g_err);
        const std::string err = g_err;
        check(T, st == PK_HLE_BAD, std::string("the freeze refuses a need of ") + name +
                                       " whose descriptor has no rows (status " + pk_hle_status_name(st) + ")");
        check(T, err.find(std::string("need of module ") + name + " for service port.guest") !=
                         std::string::npos && err.find("no registered rows") != std::string::npos &&
                     err.find(k.text) != std::string::npos,
              "the refusal names the need and its module: " + err);
        pk_hle_call(0x5F000020, &c);
        check(T, g_twin_null == 0, "no row ran without its table");
    }
    // The control: the need and the rows name one descriptor.
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    g_twin_null = 0;
    CHECK(T, pk_nid_register_module(&k_twin_a, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&k_need_twin_a, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_hle_call(0x5F000020, &c) == PK_HLE_UNIMPLEMENTED && g_twin_null == 0);
}

// ------------------------------------------------------------------------------- a need with table size 0
// A table size of 0 would match a service registered without a table and hand the need NULL as "met": refused at
// registration (PK_HLE_BAD), and start fails.
static void t_need_size_zero()
{
    const char* T = "need_size_zero";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    static const void* slot = nullptr;
    static const pk_service_desc no_table = {PK_HLE_ABI_VERSION, "bare.svc", 1, PK_SERVICE_NATIVE, nullptr, 0};
    static const pk_service_need need = {PK_HLE_ABI_VERSION, &k_plain, "bare.svc", 1, 0, &slot};
    CHECK(T, pk_nid_register_module(&k_plain, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_register(&no_table, g_err, sizeof g_err) == PK_HLE_OK);
    const int st = pk_service_need_register(&need, g_err, sizeof g_err);
    check(T, st == PK_HLE_BAD && std::strstr(g_err, "need of module plain for service bare.svc") &&
                 std::strstr(g_err, "table size of 0"),
          std::string("a need with table size 0 is refused as bad: ") + g_err);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_BAD);
}

// ------------------------------------------------------------------------------- put_str checks first
// put_str of a large field at a refused address must report the mem fatal without first making the field on the host:
// the peak resident size may not grow by the field's size. Runs first, while the peak is still low.
static long peak_kib()
{
    rusage u{};
    getrusage(RUSAGE_SELF, &u);
    return u.ru_maxrss;
}
static int r_mem_ok(pk_guest_ctx*, uint32_t, uint64_t) { return 0; }
static int r_mem_read(pk_guest_ctx* c, uint32_t, void*, uint64_t) { return f_fatal(c, PK_GUEST_FATAL_MEM, "refused"), 0; }
static int r_mem_write(pk_guest_ctx* c, uint32_t, const void*, uint64_t) { return f_fatal(c, PK_GUEST_FATAL_MEM, "refused"), 0; }
static const pk_guest_ops k_refusing_ops = {f_call, f_gpr, f_fpr, f_set_r3, f_set_f1, r_mem_ok, r_mem_read, r_mem_write,
                                            f_fatal};
static void t_put_str_checks_first()
{
    const char* T = "put_str_checks_first";
    FakePort p;
    pk_guest_ctx c{};
    c.port = &p;
    const pk::hle::GuestMem m(&k_refusing_ops, &c); // refuses every range, whatever the window's own check does
    const uint32_t cap = 256u << 20; // 256 MiB
    const long before = peak_kib();
    const bool null_ok = m.put_str(0, "x", cap);
    const bool outside_ok = m.put_str(0x8000, "x", cap);
    const long grew = peak_kib() - before;
    CHECK(T, !null_ok && !outside_ok && p.fatals_of(PK_GUEST_FATAL_MEM) == 2);
    check(T, grew < 64 * 1024, "the refused fields were not made on the host first (peak grew " + std::to_string(grew) + " KiB)");
    CHECK(T, pk::hle::GuestMem(&k_guest_ops, &c).put_str(0x100, "abc", 8) && std::memcmp(p.host.data() + 0x100, "abc\0\0\0\0\0", 8) == 0);
}

// The null page a provider may refuse whole (an optional check): [0, 4 KiB), and nothing above it.
static void t_null_page()
{
    const char* T = "null_page";
    CHECK(T, pk_guest_in_null_page(0) && pk_guest_in_null_page(0x10) && pk_guest_in_null_page(PK_GUEST_NULL_PAGE - 1));
    CHECK(T, !pk_guest_in_null_page(PK_GUEST_NULL_PAGE) && !pk_guest_in_null_page(0xFFFFFFFFu));
}

// The no-rows refusal is checked at each freeze, not kept: a port that registers the rows after a refused freeze, and
// freezes again, starts. A module registered with no rows, plus a need, is refused the same way.
static void t_need_rows_late()
{
    const char* T = "need_rows_late";
    FakePort p;
    pk_guest_ctx c;
    fresh(p, c);
    g_twin_null = 0;
    CHECK(T, pk_service_need_register(&k_need_twin_a, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_register(&k_guest_desc, g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_BAD && std::strstr(g_err, "no registered rows"));
    CHECK(T, pk_nid_register_module(&k_twin_a, g_err, sizeof g_err) == PK_HLE_OK);
    const int st = pk_hle_freeze(g_err, sizeof g_err);
    check(T, st == PK_HLE_OK, std::string("a freeze after the rows arrive starts (status ") + pk_hle_status_name(st) +
                                  (g_err[0] ? std::string(": ") + g_err : std::string()) + ")");
    check(T, pk_hle_call(0x5F000020, &c) == PK_HLE_OK && c.gpr[3] == 1 && g_twin_null == 0,
          "the row runs with its table");
    // A module with no rows plus a need: refused at the freeze.
    static const pk_nid_module empty = {PK_HLE_ABI_VERSION, "empty", nullptr, 0};
    static const pk_service_need empty_need = {PK_HLE_ABI_VERSION, &empty, PK_GUEST_SERVICE, PK_GUEST_VERSION,
                                               (uint32_t)sizeof(pk_guest_ops), &g_twin_slot};
    fresh(p, c);
    CHECK(T, pk_nid_register_module(&empty, g_err, sizeof g_err) == PK_HLE_OK &&
                 pk_service_need_register(&empty_need, g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_BAD && std::strstr(g_err, "need of module empty"));
}

int main(int argc, char** argv)
{
    std::setvbuf(stdout, nullptr, _IOLBF, 0); // every line out before a crash
    const char* outdir = argc > 1 ? argv[1] : nullptr;
    t_put_str_checks_first();
    t_static_need();
    t_window_bounds();
    t_mem_refused_whole();
    t_mem_overflow_refused();
    t_partial_fill();
    t_guest_mem_typed();
    t_args_and_results();
    t_call_through_opd();
    t_call_more_than_8();
    t_flip_request_check();
    t_sample_row(outdir);
    t_flip_status_live();
    t_need_missing(outdir);
    t_need_unimplemented();
    t_need_version();
    t_need_order();
    t_need_refusals();
    t_queue_full();
    t_queue_provider_contract();
    t_guest_mem_refuse();
    t_sample_out_params();
    t_stack_args();
    t_stack_args_control();
    t_stack_arg_refused();
    t_stack_arg_userdata();
    t_stack_arg_entry_r1();
    t_guest_v1_provider_v2_need();
    t_guest_v2_provider_v1_need();
    t_guest_v2_provider_v2_need();
    t_float_arg_slots();
    t_window_4gib_end();
    t_guestmem_no_wrap();
    t_mem_zero_length();
    t_need_shared_slot();
    t_need_threads();
    t_need_module_unnamed();
    t_args_after_call();
    t_need_module_unregistered();
    t_need_size_zero();
    t_null_page();
    t_need_rows_late();
    pk_hle_reset_for_tests();
    std::printf("GUEST checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
