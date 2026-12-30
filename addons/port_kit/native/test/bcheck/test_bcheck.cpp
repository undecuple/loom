/* The behaviour check's unit tests (test only), on hand-made inputs: the arena (commit set and coalescing, poison
 * fill, an access to an uncommitted page named as an arena fault, a fault outside the arena reported as a host fault),
 * held bytes released by the right host call, the record reader (a good record, a cut one, a tag run past its segment,
 * in.dev, the fpmode field), the compare under every policy with every frame-header slot and the FPSCR fields, and the
 * table reader. Built against the lifter's emitted header with the check switches; no lifted function runs.
 * Prints "PASS <check> <what>" or "FAIL <check> <what>" per case and "UNITS PASS checks=N" or "UNITS FAIL n/N". */
#include "ppu_recomp.h"

#include "pk_bc.h"
#include "pk_bc_arena.h"
#include "pk_bc_compare.h"
#include "pk_bc_layout.h"
#include "pk_bc_record.h"
#include "pk_bc_run.h"
#include "pk_bc_table.h"

#include <csignal>
#include <cstdio>
#include <cstring>
#include <functional>
#include <string>
#include <sys/wait.h>
#include <unistd.h>

using namespace pkbc;

/* What a harness links in beside the gate: here one entry and no lifted code. */
static void no_body(void*) {}
const FnEntry pkbc_fn_table[] = {{0x00010000u, (void*)no_body, FN_LIFTED, no_body, no_body}};
const size_t pkbc_fn_count = 1;
const Body pkbc_noop_body = no_body;
extern "C" const char pkbc_native_sha256[] = "unused in these tests";
extern "C" const char* const pkbc_lift_switches = "check";

static int checks = 0, fails = 0;
static void ok(bool good, const char* check, const std::string& what)
{
    checks++;
    if (!good) fails++;
    std::printf("%s %s %s\n", good ? "PASS" : "FAIL", check, what.c_str());
}

/* Run fn in a child with its stdout captured; returns the wait status. */
static int in_child(const std::function<void()>& fn, std::string& out)
{
    int fd[2];
    if (pipe(fd)) return -1;
    std::fflush(stdout);
    const pid_t pid = fork();
    if (pid == 0) {
        dup2(fd[1], 1);
        close(fd[0]);
        close(fd[1]);
        fn();
        _exit(0);
    }
    close(fd[1]);
    char b[512];
    ssize_t n;
    out.clear();
    while ((n = read(fd[0], b, sizeof b)) > 0) out.append(b, (size_t)n);
    close(fd[0]);
    int st = 0;
    waitpid(pid, &st, 0);
    return st;
}

static std::string ranges_text(const Ranges& v)
{
    std::string s;
    char b[40];
    for (const auto& r : v) {
        std::snprintf(b, sizeof b, "%s[0x%X,0x%X)", s.empty() ? "" : " ", r.first, r.second);
        s += b;
    }
    return s;
}

static void test_arena()
{
    const Ranges got = commit_set({{0x20004, 0x20010}, {0x20FF0, 0x21004}, {0x22000, 0x22001}, {0x30000, 0x30001}});
    const Ranges want = {{0x20000, 0x23000}, {0x30000, 0x31000}};
    ok(got == want, "bcheck.arena", "commit set: whole pages, adjacent pages coalesced: " + ranges_text(got));

    Arena a;
    ok(a.reserve(), "bcheck.arena", "the window is reserved");
    Poison p;
    bool fill = true;
    for (const char* name : {"00", "ff", "seed:7"}) {
        Poison::parse(name, p);
        a.commit(commit_set({{0x20010, 0x20011}}), p);
        for (uint32_t ea = 0x20000; ea < 0x21000; ea++) fill &= a.base()[ea] == p.at(ea);
    }
    bool varied = false;
    for (uint32_t ea = 0x20000; ea < 0x20010; ea++) varied |= p.at(ea) != p.at(0x20000);
    ok(fill && varied && p.at(5) == p.at(5) && Poison{Poison::ZERO, 0}.at(5) == 0 && Poison{Poison::ONES, 0}.at(5) == 0xFF, "bcheck.arena",
       "every committed byte holds the poison (00, ff, a seeded pattern)");
    ok(a.committed(0x20FFF) && !a.committed(0x21000) && !a.committed(0x1F000), "bcheck.arena", "only the commit set is committed");

    std::string out;
    int st = in_child(
        [&] {
            fault_net_install();
            fault_net_arm(a.base(), a.size(), "guard");
            (void)*(volatile uint8_t*)(a.base() + 0x21000);
        },
        out);
    ok(WIFEXITED(st) && WEXITSTATUS(st) == 3 && out.find("R guard DIFF bcheck.arena 0x00021000") != std::string::npos, "bcheck.arena",
       "an access to an uncommitted page is named as an arena fault: " + out.substr(0, out.find('\n')));
    st = in_child(
        [&] {
            fault_net_install();
            fault_net_arm(a.base(), a.size(), "host");
            volatile uintptr_t zero = 0;
            (void)*(volatile int*)zero;
        },
        out);
    ok(WIFSIGNALED(st) && WTERMSIG(st) == SIGSEGV && out.find("R host ERROR bcheck.arena host fault") != std::string::npos, "bcheck.arena",
       "a fault outside the arena is a host fault that ends the worker: " + out.substr(0, out.find('\n')));
}

static std::vector<uint8_t> ctx_bytes(const ppu_context& c) { return std::vector<uint8_t>((const uint8_t*)&c, (const uint8_t*)&c + sizeof c); }

static const char* kTable =
    "loom.bcheck-rows/1\n"
    "row addr=0x00010000 class=gameplay exit=abi slack=4096 writeset=final fpscr_status=0 vscr_sat=0 "
    "native=@ returns=r3 custom=-\n"
    "row addr=0x00010100 class=gameplay exit=strict slack=4096 writeset=final fpscr_status=0 vscr_sat=0 "
    "native=@ returns=r3 custom=-\n"
    "row addr=0x00010200 class=gameplay exit=custom slack=4096 writeset=final fpscr_status=0 vscr_sat=0 "
    "native=@ returns=r3 custom=r5,cr6\n"
    "row addr=0x00010300 class=gameplay exit=abi slack=4096 writeset=final fpscr_status=1 vscr_sat=0 "
    "native=@ returns=r3 custom=-\n"
    "sig key=sys:1 args=- results=r3 in=- out=- exhaustive=0 kind=-\n"
    "sig key=sys:2 args=r3 results=r3 in=r4:r5 out=r6:16 exhaustive=1 kind=-\n";

/* kTable with every "native=@" given the all-zero hash (written out here, it would look like a key to the scrub) */
static std::string table_text()
{
    std::string t = kTable;
    for (size_t at; (at = t.find("native=@")) != std::string::npos;) t.replace(at + 7, 1, std::string(64, '0'));
    return t;
}

static FnRecord base_record(uint32_t addr)
{
    FnRecord r;
    r.unit = "fn:0x00010000";
    r.addr = addr;
    r.path = "hand-made";
    ppu_context c;
    std::memset(&c, 0, sizeof c);
    c.gpr[1] = 0x7FF00;
    c.lr = 0x1FFF0;
    r.ctx_in = r.ctx_out = ctx_bytes(c);
    r.entry_r1 = r.lowest_r1 = r.lowest_addr = 0x7FF00;
    r.mxcsr_in = r.mxcsr_out = mxcsr_get();
    return r;
}

/* The held byte at 0x30000 is the value seen after two host calls (k = 2). */
static void body_read_after_one(void* p)
{
    ppu_context* c = (ppu_context*)p;
    c->gpr[11] = 1;
    lv2_syscall(c);
    c->gpr[3] = vm_read8(0x30000);
    c->gpr[11] = 1;
    lv2_syscall(c);
}
static void body_read_after_two(void* p)
{
    ppu_context* c = (ppu_context*)p;
    c->gpr[11] = 1;
    lv2_syscall(c);
    c->gpr[11] = 1;
    lv2_syscall(c);
    c->gpr[3] = vm_read8(0x30000);
}

static void test_held(Arena& arena, const Table& t)
{
    FnRecord rec = base_record(0x10000);
    rec.mem_in.push_back(Seg{0x30000, {0xAB}});
    rec.tags.push_back(Tag{0x30000, 1, 2, 'U'});
    for (int i = 0; i < 2; i++) {
        Host h;
        h.kind = 1;
        h.target = 1;
        h.ctx = h.ret = rec.ctx_in;
        rec.hosts.push_back(h);
    }
    for (Body body : {body_read_after_one, body_read_after_two}) {
        Run r;
        r.rec = &rec;
        r.row = t.row(0x10000);
        r.table = &t;
        r.arena = &arena;
        Poison::parse("seed:0", r.poison);
        r.body = body;
        r.unit = 0x10000;
        std::vector<uint8_t> out;
        std::string err;
        const bool ran = run_record(r, out, err);
        const Finding* v = verdict_of(r.found);
        if (body == body_read_after_one)
            ok(ran && v && v->check == "bcheck.early" && v->text.find("first read after host #2") != std::string::npos, "bcheck.early",
               "a byte held until call 2 returns is an early read after call 1: " + (v ? v->check + " " + v->text : std::string("EXACT")));
        else
            ok(ran && !v && out[24] == 0xAB, "bcheck.early", "the held byte has its recorded value once call 2 has returned");
    }
}

static pkdev::Record good_blobs()
{
    pkdev::Record r;
    r.unit = "fn:0x00010000";
    ppu_context c;
    std::memset(&c, 0, sizeof c);
    c.gpr[1] = 0x7FF00;
    auto put = [&](const char* n, const void* d, size_t s, uint64_t ea = 0) { r.add(n, d, s, ea); };
    put("meta.ctx_layout", "loom.ppu-ctx/1", 14);
    uint32_t fp[2] = {0x1F80, 0x1F80};
    put("meta.fpenv", fp, 8);
    uint64_t st[3] = {0x7FF00, 0x7FF00, 0x7FF00};
    put("meta.stack", st, 24);
    put("in.ctx", &c, sizeof c);
    put("out.ctx", &c, sizeof c);
    uint8_t pend[16] = {0};
    put("out.pending", pend, 16);
    const uint8_t mem[4] = {1, 2, 3, 4};
    put("in.mem", mem, 4, 0x20000);
    uint8_t tag[16] = {0};
    const uint32_t ea = 0x20000, len = 4;
    std::memcpy(tag, &ea, 4);
    std::memcpy(tag + 4, &len, 4);
    tag[8] = 'U';
    put("in.mem.tag", tag, 16);
    return r;
}

static void test_record()
{
    FnRecord f;
    std::string err;
    pkdev::Record r = good_blobs();
    ok(decode_fn_record(r, f, err) && f.mem_in.size() == 1 && f.fpmode == "nearest", "bcheck.record",
       "a good record decodes; fpmode defaults to nearest " + err);
    r = good_blobs();
    r.find("in.ctx")->data.pop_back();
    ok(!decode_fn_record(r, f, err) && err.find("in.ctx is 1103 bytes") != std::string::npos, "bcheck.record", "a cut in.ctx is refused: " + err);
    r = good_blobs();
    r.find("in.mem.tag")->data[4] = 5;
    ok(!decode_fn_record(r, f, err) && err.find("outside in.mem") != std::string::npos, "bcheck.record",
       "a tag run longer than its segment is refused: " + err);
    r = good_blobs();
    r.add("in.dev.0", "x", 1);
    ok(!decode_fn_record(r, f, err) && err.find("unsupported in.dev") != std::string::npos, "bcheck.record", "in.dev is refused: " + err);
    r = good_blobs();
    r.add("meta.capture", "source=ref\nfpmode=zero\n", std::strlen("source=ref\nfpmode=zero\n"));
    {
        uint32_t fp[2] = {0x7F80, 0x7F80}; /* MXCSR RC=11: round toward zero */
        std::memcpy(r.find("meta.fpenv")->data.data(), fp, 8);
    }
    ok(decode_fn_record(r, f, err) && f.fpmode == "zero", "bcheck.record", "fpmode=zero with MXCSR RC=11 is carried " + err);
    r = good_blobs();
    r.add("meta.capture", "fpmode=zero\n", std::strlen("fpmode=zero\n"));
    ok(!decode_fn_record(r, f, err) && err.find("MXCSR") != std::string::npos, "bcheck.record",
       "fpmode=zero with MXCSR rounding to nearest is refused: " + err);
    r = good_blobs();
    {
        uint32_t fp[2] = {0x7F80, 0x1F80};
        std::memcpy(r.find("meta.fpenv")->data.data(), fp, 8);
    }
    ok(!decode_fn_record(r, f, err) && err.find("MXCSR") != std::string::npos, "bcheck.record",
       "no fpmode (nearest) with MXCSR rounding toward zero is refused: " + err);
    /* meta.stack against the context, and every address against the window without wrapping */
    auto stack = [&](uint64_t entry, uint64_t lowest_r1, uint64_t lowest_addr, uint64_t ctx_r1) {
        pkdev::Record x = good_blobs();
        uint64_t st[3] = {entry, lowest_r1, lowest_addr};
        std::memcpy(x.find("meta.stack")->data.data(), st, 24);
        std::memcpy(x.find("in.ctx")->data.data() + 8, &ctx_r1, 8);
        std::memcpy(x.find("out.ctx")->data.data() + 8, &ctx_r1, 8);
        return x;
    };
    r = stack(0x7FF00, 0x7FF00, 0x7FF00 - 288, 0x7FF00);
    ok(decode_fn_record(r, f, err), "bcheck.record", "a lowest stack address in the 288-byte zone below the lowest r1 decodes " + err);
    r = stack(0x7FF00, 0x7FF00, 0x7FF00, 0x7FE00);
    ok(!decode_fn_record(r, f, err) && err.find("in.ctx r1") != std::string::npos, "bcheck.record",
       "an entry r1 other than in.ctx's r1 is refused: " + err);
    r = stack(0x7FF00, 0x7FF00, 0x10000, 0x7FF00);
    ok(!decode_fn_record(r, f, err) && err.find("lowest stack address") != std::string::npos, "bcheck.record",
       "a lowest stack address far below the lowest r1 is refused: " + err);
    r = stack(0x7FF00, 0x7FF00, 0x7FF00, 0x7FF00);
    {
        const uint64_t end_r1 = 0x7FE00;
        std::memcpy(r.find("out.ctx")->data.data() + 8, &end_r1, 8);
    }
    ok(!decode_fn_record(r, f, err) && err.find("lowest r1") != std::string::npos, "bcheck.record",
       "a lowest r1 above out.ctx's r1 is refused: " + err);
    const uint64_t top = ~0ull - 0x7FF;
    r = stack(top, top, top, top);
    ok(!decode_fn_record(r, f, err) && err.find("window") != std::string::npos, "bcheck.record",
       "an entry r1 whose frame wraps past 2^64 is refused: " + err);
    r = good_blobs();
    r.add("out.mem", "0123456789abcdef", 16, ~0ull - 7);
    ok(!decode_fn_record(r, f, err) && err.find("window") != std::string::npos, "bcheck.record",
       "an out.mem segment that wraps past 2^64 is refused: " + err);
    r = good_blobs();
    r.add("out.mem", "0123", 4, 0x0FFFFFFE);
    ok(!decode_fn_record(r, f, err) && err.find("window") != std::string::npos, "bcheck.record",
       "an out.mem segment across the window's end is refused: " + err);
    r = good_blobs();
    r.add("meta.capture", "fpmode=up\n", std::strlen("fpmode=up\n"));
    ok(!decode_fn_record(r, f, err) && err.find("fpmode=up") != std::string::npos, "bcheck.record", "an unknown fpmode is refused: " + err);
}

/* One compare of a hand-made end state: the first finding as "check where", or "" when it matches. */
static std::string first_diff(Arena& arena, const Table& t, uint32_t row, const std::function<void(ppu_context&)>& ctx,
                              const std::function<void(uint8_t*)>& mem = nullptr, uint32_t mxcsr_xor = 0)
{
    FnRecord rec = base_record(row);
    Run r;
    r.rec = &rec;
    r.row = t.row(row);
    r.table = &t;
    r.arena = &arena;
    Poison::parse("00", r.poison);
    arena.commit(commit_set({{0x7FF00 - 4096, 0x7FF00 + 112}}), r.poison);
    r.mxcsr_end = rec.mxcsr_out ^ mxcsr_xor;
    ppu_context fin;
    std::memcpy(&fin, rec.ctx_out.data(), sizeof fin);
    ctx(fin);
    if (mem) mem(arena.base());
    std::vector<Finding> out;
    compare(r, rec, (const uint8_t*)&fin, out);
    const Finding* v = verdict_of(out);
    return v ? v->check + " " + v->where : "";
}

static void test_compare(Arena& a, const Table& t)
{
    const uint32_t abi = 0x10000, strict = 0x10100, custom = 0x10200, status = 0x10300;
    auto expect = [&](const char* what, const std::string& got, const std::string& want) {
        ok(got == want, want.empty() ? "bcheck.regs" : want.substr(0, want.find(' ')).c_str(),
           std::string(what) + ": " + (got.empty() ? "match" : got));
    };
    auto none = [](ppu_context&) {};
    expect("abi: r5 is volatile", first_diff(a, t, abi, [](ppu_context& c) { c.gpr[5]++; }), "");
    expect("abi: r31 is preserved", first_diff(a, t, abi, [](ppu_context& c) { c.gpr[31]++; }), "bcheck.regs r31");
    expect("abi: r3 is returned", first_diff(a, t, abi, [](ppu_context& c) { c.gpr[3]++; }), "bcheck.regs r3");
    expect("abi: r4 is not returned by this row", first_diff(a, t, abi, [](ppu_context& c) { c.gpr[4]++; }), "");
    expect("abi: f14 is preserved", first_diff(a, t, abi, [](ppu_context& c) { c.fpr[14] = 1; }), "bcheck.regs f14");
    expect("abi: v20 is preserved", first_diff(a, t, abi, [](ppu_context& c) { c.vr[20].w[0] = 1; }), "bcheck.regs v20");
    expect("abi: lr is preserved", first_diff(a, t, abi, [](ppu_context& c) { c.lr += 4; }), "bcheck.regs lr");
    expect("abi: cr3 is preserved", first_diff(a, t, abi, [](ppu_context& c) { c.cr ^= cr_mask(3); }), "bcheck.regs cr3");
    expect("abi: cr6 is volatile", first_diff(a, t, abi, [](ppu_context& c) { c.cr ^= cr_mask(6); }), "");
    expect("abi: ctr is volatile", first_diff(a, t, abi, [](ppu_context& c) { c.ctr = 9; }), "");
    expect("abi: fpscr.rn always", first_diff(a, t, abi, [](ppu_context& c) { c.fpscr ^= kFpscrRn; }), "bcheck.regs fpscr.rn");
    expect("abi: fpscr.ni always", first_diff(a, t, abi, [](ppu_context& c) { c.fpscr ^= kFpscrNi; }), "bcheck.regs fpscr.ni");
    expect("abi: fpscr.enables always", first_diff(a, t, abi, [](ppu_context& c) { c.fpscr ^= 0x80; }), "bcheck.regs fpscr.enables");
    expect("abi: fpscr status not observable", first_diff(a, t, abi, [](ppu_context& c) { c.fpscr ^= 0x80000000u; }), "");
    expect("fpscr status observable", first_diff(a, t, status, [](ppu_context& c) { c.fpscr ^= 0x80000000u; }), "bcheck.regs fpscr.status");
    expect("abi: vscr.nj always", first_diff(a, t, abi, [](ppu_context& c) { c.vscr ^= kVscrNj; }), "bcheck.regs vscr.nj");
    expect("abi: vscr.sat not observable", first_diff(a, t, abi, [](ppu_context& c) { c.vscr ^= kVscrSat; }), "");
    expect("strict: r5", first_diff(a, t, strict, [](ppu_context& c) { c.gpr[5]++; }), "bcheck.regs r5");
    expect("strict: xer.ca", first_diff(a, t, strict, [](ppu_context& c) { c.xer ^= kXerCa; }), "bcheck.regs xer.ca");
    expect("strict: cia is never compared", first_diff(a, t, strict, [](ppu_context& c) { c.cia = 4; }), "");
    expect("strict: reserve_valid is never compared", first_diff(a, t, strict, [](ppu_context& c) { c.reserve_valid = 1; }), "");
    expect("custom: a listed field", first_diff(a, t, custom, [](ppu_context& c) { c.gpr[5]++; }), "bcheck.regs r5");
    expect("custom: a listed CR field", first_diff(a, t, custom, [](ppu_context& c) { c.cr ^= cr_mask(6); }), "bcheck.regs cr6");
    expect("custom: an unlisted field", first_diff(a, t, custom, [](ppu_context& c) { c.gpr[31]++; }), "");
    /* the frame header of the caller's frame, 8(r1) to 112(r1) above the entry r1 */
    const uint32_t e = 0x7FF00;
    ok(frame_slot(e + 8, e) && !std::strcmp(frame_slot(e + 8, e), "cr-save") && !std::strcmp(frame_slot(e + 16, e), "lr-save") &&
           !std::strcmp(frame_slot(e + 40, e), "toc") && !std::strcmp(frame_slot(e + 48, e), "param-save") &&
           !std::strcmp(frame_slot(e + 111, e), "param-save") && !frame_slot(e + 112, e) && !frame_slot(e + 24, e) && !frame_slot(e, e),
       "bcheck.frame", "the frame-header slots by offset");
    struct Slot {
        const char* name;
        uint32_t off;
    };
    for (Slot s : {Slot{"cr-save", 8}, Slot{"lr-save", 16}, Slot{"param-save", 48}}) {
        auto poke = [&](uint8_t* m) { m[e + s.off] = 1; };
        expect((std::string("abi: ") + s.name + " is scratch").c_str(), first_diff(a, t, abi, none, poke), "");
        char want[40];
        std::snprintf(want, sizeof want, "bcheck.frame 0x%08X", e + s.off);
        expect((std::string("strict: ") + s.name).c_str(), first_diff(a, t, strict, none, poke), want);
    }
    char want[40];
    std::snprintf(want, sizeof want, "bcheck.frame 0x%08X", e + 40);
    expect("abi: the TOC slot always", first_diff(a, t, abi, none, [&](uint8_t* m) { m[e + 40] = 1; }), want);
    std::snprintf(want, sizeof want, "bcheck.mem 0x%08X", e + 24);
    expect("abi: 24(r1) is no slot", first_diff(a, t, abi, none, [&](uint8_t* m) { m[e + 24] = 1; }), want);
    expect("abi: the stack below the entry r1", first_diff(a, t, abi, none, [&](uint8_t* m) { m[e - 8] = 1; }), "");
    expect("abi: MXCSR at the end", first_diff(a, t, abi, none, nullptr, 0x8000), "bcheck.fpenv mxcsr");
}

/* A record whose out.mem lists a byte the compare would skip (the stack below the entry r1) is refused. */
static void test_stack_window(const Table& t)
{
    FnRecord rec = base_record(0x10000);
    const Row* row = t.row(0x10000);
    uint32_t at = 0;
    rec.mem_out.push_back(Seg{0x7FF00 - 64, {1, 2, 3, 4}});
    ok(out_mem_in_stack(rec, *row, at) && at == 0x7FF00 - 64, "bcheck.record", "an out.mem byte inside the stack window is refused");
    rec.mem_out[0].ea = 0x7FF00 + 8;
    ok(!out_mem_in_stack(rec, *row, at), "bcheck.record", "an out.mem byte in the caller's frame header is not in the stack window");
    rec.mem_out[0].ea = 0x7FF00 - 0x3000;
    ok(!out_mem_in_stack(rec, *row, at), "bcheck.record", "an out.mem byte below the window (lowest address minus the slack) is kept");
}

/* A worker's CPU limit never ends a batch the per-record deadline allows. */
static void test_worker_limits()
{
    bool ok_all = true;
    for (int d : {1, 10, 3600})
        for (size_t n : {(size_t)1, (size_t)6, (size_t)1000})
            ok_all &= worker_cpu_seconds(d, n) >= (uint64_t)d * n + 10;
    ok(ok_all, "bcheck.limits", "the CPU limit covers the deadline times the batch's records, plus a margin: (3600 s, 1000 records) gives " +
                                     std::to_string(worker_cpu_seconds(3600, 1000)) + " s");
}

static void test_table()
{
    Table t;
    std::string err;
    ok(parse_table(table_text(), t, err) && t.rows.size() == 4 && t.sig("sys:2") && t.sig("sys:2")->in.size() == 1 &&
           t.sig("sys:2")->in[0].len_reg == 5 && t.sig("sys:2")->out[0].len == 16 && t.sig("sys:2")->exhaustive &&
           t.row(0x10200)->custom.size() == 2,
       "bcheck.table", "a compiled table reads " + err);
    ok(!parse_table(table_text() + "row addr=0x00010400 color=red\n", t, err) && err.find("line 8") != std::string::npos, "bcheck.table",
       "an unknown key is refused: " + err);
    std::string bad = table_text();
    bad.replace(bad.find("exit=abi"), 8, "exit=sideways");
    ok(!parse_table(bad, t, err) && err.find("line 2") != std::string::npos, "bcheck.table", "a bad value is refused: " + err);
}

int main()
{
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    test_arena();
    Table t;
    std::string err;
    if (!parse_table(table_text(), t, err)) {
        std::printf("FAIL bcheck.table the test's own table: %s\nUNITS FAIL 1/1\n", err.c_str());
        return 1;
    }
    Arena arena;
    arena.reserve();
    test_held(arena, t);
    test_record();
    test_compare(arena, t);
    test_stack_window(t);
    test_worker_limits();
    test_table();
    if (fails) {
        std::printf("UNITS FAIL %d/%d\n", fails, checks);
        return 1;
    }
    std::printf("UNITS PASS checks=%d\n", checks);
    return 0;
}
