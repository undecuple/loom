/* addons/port_kit/native/test/bcheck/gate/pk_bc_rt.cpp  (developer-only)
 *
 * The gate runtime the lifted code links against, over the sparse arena: vm_base; the out-of-line accessors
 * (big-endian, every byte checked against the run's byte states: a held byte or a host output not yet applied is an
 * early read, an unrecorded byte a miss); the store-conditionals (the unit runs alone: compare and store); the
 * timebase from in.tb; the trampoline slot and the drain; indirect calls through the harness's function table; system
 * calls, imports and native-bound or opaque callees as playback of the record's host calls; every other symbol the
 * preamble declares as a named stop. Compiled against the lift's emitted ppu_recomp.h. */
#include "ppu_recomp.h"

#include "pk_bc_layout.h"
#include "pk_bc_run.h"

#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <map>

#undef vm_read8
#undef vm_read16
#undef vm_read32
#undef vm_read64
#undef vm_write8
#undef vm_write16
#undef vm_write32
#undef vm_write64

static_assert(sizeof(ppu_context) == pkbc::kCtxSize, "loom.ppu-ctx/1 is the 1,104-byte ppu_context");

/* The globals the lifter's preamble reads. The production switch set's inline accessors run on the arena too: they
 * cover [0x10000, ppu_vm_size), and a byte they reach outside the record's pages faults into the fault net. */
extern "C" {
uint8_t* vm_base = nullptr;
int vm_inline_ok = 0, vm_inline_st_ok = 0;
uint32_t ppu_vm_size = pkbc::kVmSize, ppu_hle_inject_base = 0, g_barrier_sync_watch = 0, g_null_sweep_hi = 0;
const unsigned char* g_spu_coh_bits = nullptr;
unsigned char g_ppu_vm_page[65536];
int ppu_cost_on = 0;
unsigned long long ppu_acc_slow_ld = 0, ppu_acc_slow_st = 0, ppu_acc_coh_st = 0;
PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*) = nullptr;
}

namespace pkbc {

Run* g_run = nullptr;

namespace {

std::string vfmt(const char* fmt, va_list ap)
{
    char b[512];
    std::vsnprintf(b, sizeof b, fmt, ap);
    return b;
}

std::string hex8(uint32_t v)
{
    char b[16];
    std::snprintf(b, sizeof b, "0x%08X", v);
    return b;
}

ppu_context* C(void* p) { return (ppu_context*)p; }

uint8_t rd(uint32_t ea)
{
    Run& r = *g_run;
    if (!r.arena->committed(ea)) stop("DIFF", "bcheck.miss", hex8(ea).c_str(), "0x%08X read outside the record's pages (through the accessors)", ea);
    auto h = r.held.find(ea);
    if (h != r.held.end()) stop("DIFF", "bcheck.early", hex8(ea).c_str(), "0x%08X (first read after host #%u)", ea, h->second);
    auto p = r.hpend.find(ea);
    if (p != r.hpend.end())
        stop("DIFF", "bcheck.early", hex8(ea).c_str(), "0x%08X is host #%u's output, read before that call", ea, p->second);
    if (!r.known.count(ea)) stop("DIFF", "bcheck.miss", hex8(ea).c_str(), "0x%08X read through the accessors is not in the record", ea);
    return vm_base[ea];
}

void wr(uint32_t ea, uint8_t v)
{
    Run& r = *g_run;
    if (!r.arena->committed(ea)) stop("DIFF", "bcheck.mem", hex8(ea).c_str(), "0x%08X write outside the record's pages (through the accessors)", ea);
    vm_base[ea] = v;
    r.known.insert(ea);
    r.written.insert(ea);
    r.held.erase(ea);
}

std::string host_key(uint8_t kind, uint64_t target)
{
    char b[32];
    if (kind == 1) std::snprintf(b, sizeof b, "sys:%llu", (unsigned long long)target);
    else if (kind == 2) std::snprintf(b, sizeof b, "nid:0x%08X", (unsigned)target);
    else std::snprintf(b, sizeof b, "fn:0x%08X", (unsigned)target);
    return b;
}

/* The n-th host or opaque call: check it against in.host.<n>, then play its results back. */
void playback(uint8_t kind, uint64_t target, ppu_context* ctx)
{
    Run& r = *g_run;
    const size_t n = r.host_n;
    const std::string key = host_key(kind, target);
    const auto& hosts = r.rec->hosts;
    if (n >= hosts.size())
        stop("DIFF", "bcheck.host", "extra", "extra: call #%zu (%s %s) past the %zu recorded", n, host_kind_name(kind), key.c_str(), hosts.size());
    const Host& H = hosts[n];
    if (H.kind != kind || H.target != target) {
        for (size_t m = n + 1; m < hosts.size(); m++)
            if (hosts[m].kind == kind && hosts[m].target == target)
                stop("DIFF", "bcheck.host", "order", "order: call #%zu is %s, recorded as call #%zu (#%zu was %s)", n, key.c_str(), m, n,
                     host_key(H.kind, H.target).c_str());
        stop("DIFF", "bcheck.host", "target", "target differs at call #%zu: %s, recorded %s", n, key.c_str(), host_key(H.kind, H.target).c_str());
    }
    const Sig* sig = r.table->sig(key);
    if (!sig) stop("ERROR", "bcheck.host", "signature", "no signature for %s (call #%zu)", key.c_str(), n);
    ppu_context at, ret;
    std::memcpy(&at, H.ctx.data(), sizeof at);
    std::memcpy(&ret, H.ret.data(), sizeof ret);
    char where[16];
    for (int a : sig->args)
        if (ctx->gpr[a] != at.gpr[a]) {
            std::snprintf(where, sizeof where, "r%d", a);
            stop("DIFF", "bcheck.host", where, "argument r%d at call #%zu (%s): lifted=0x%016llX native=0x%016llX", a, n, key.c_str(),
                 (unsigned long long)at.gpr[a], (unsigned long long)ctx->gpr[a]);
        }
    /* the float environment is no result of a call: FPSCR's control fields and VSCR NJ at the call must be the lifted
     * body's, or the copy of .ret below would hide a change made before it */
    const uint32_t fctl = kFpscrRn | kFpscrNi | kFpscrEnables;
    if ((ctx->fpscr & fctl) != (at.fpscr & fctl))
        stop("DIFF", "bcheck.host", "fpscr", "FPSCR control (RN, NI, enables) at call #%zu (%s): lifted=0x%02X native=0x%02X", n, key.c_str(),
             at.fpscr & fctl, ctx->fpscr & fctl);
    if ((ctx->vscr & kVscrNj) != (at.vscr & kVscrNj))
        stop("DIFF", "bcheck.host", "vscr.nj", "VSCR NJ at call #%zu (%s): lifted=%u native=%u", n, key.c_str(), (at.vscr & kVscrNj) ? 1u : 0u,
             (ctx->vscr & kVscrNj) ? 1u : 0u);
    for (int a : sig->args) {
        bool covered = false;
        for (const Range& g : sig->in) covered |= g.ptr == a;
        for (const Range& g : sig->out) covered |= g.ptr == a;
        const uint64_t v = ctx->gpr[a];
        if (!covered && v >> 32 == 0 && v >= 0x10000 && v < r.arena->size()) {
            std::snprintf(where, sizeof where, "r%d", a);
            stop("ERROR", "bcheck.host", where, "r%d points into guest memory; declare its range (call #%zu, %s)", a, n, key.c_str());
        }
    }
    std::map<uint32_t, uint8_t> rin;
    for (const Seg& s : H.in)
        for (size_t i = 0; i < s.data.size(); i++) rin[s.ea + (uint32_t)i] = s.data[i];
    auto check_in = [&](uint32_t ea) {
        auto it = rin.find(ea);
        if (it == rin.end()) stop("ERROR", "bcheck.record", hex8(ea).c_str(), "in.host.%zu.in lacks declared byte 0x%08X", n, ea);
        const bool ok = r.arena->committed(ea) && vm_base[ea] == it->second && !r.held.count(ea) && !r.hpend.count(ea);
        if (!ok)
            stop("DIFF", "bcheck.host", hex8(ea).c_str(), "input memory differs at 0x%08X (call #%zu, %s) lifted=%02x native=%02x", ea, n,
                 key.c_str(), it->second, r.arena->committed(ea) ? vm_base[ea] : 0);
    };
    for (const Range& g : sig->in) {
        const uint64_t len = g.len_reg >= 0 ? ctx->gpr[g.len_reg] : g.len;
        if (len > 0x100000) stop("ERROR", "bcheck.host", "length", "declared in range of %llu bytes at call #%zu", (unsigned long long)len, n);
        for (uint64_t i = 0; i < len; i++) check_in((uint32_t)(ctx->gpr[g.ptr] + i));
    }
    for (const auto& kv : rin) check_in(kv.first);
    /* results: every result and volatile field from .ret; the run's own preserved fields stay */
    const CtxLayout& L = ppu_ctx_layout();
    uint8_t* cb = (uint8_t*)ctx;
    const uint8_t* rb = (const uint8_t*)&ret;
    for (size_t i = 0; i < L.count; i++) {
        const CtxField& f = L.fields[i];
        if (f.cls == C_RESULT || f.cls == C_VOLATILE) std::memcpy(cb + f.offset, rb + f.offset, f.size);
    }
    uint32_t keep = 0;
    for (int i = 0; i < 8; i++)
        if (cr_preserved(i)) keep |= cr_mask(i);
    ctx->cr = (ctx->cr & keep) | (ret.cr & ~keep);
    for (const std::string& res : sig->results) {
        const CtxField* f = ctx_field(res.c_str());
        if (f) std::memcpy(cb + f->offset, rb + f->offset, f->size);
    }
    for (const Seg& s : H.out)
        for (size_t i = 0; i < s.data.size(); i++) {
            const uint32_t ea = s.ea + (uint32_t)i;
            if (!r.arena->committed(ea)) stop("ERROR", "bcheck.record", hex8(ea).c_str(), "in.host.%zu.out byte 0x%08X outside the arena", n, ea);
            vm_base[ea] = s.data[i];
            r.known.insert(ea);
            r.written.insert(ea);
            r.hpend.erase(ea);
            r.held.erase(ea);
        }
    for (auto it = r.held.begin(); it != r.held.end();) {
        if (it->second == n + 1) {
            vm_base[it->first] = r.start.at(it->first);
            it = r.held.erase(it);
        } else {
            ++it;
        }
    }
    r.host_n++;
}

void indirect_to(ppu_context* ctx, uint32_t target)
{
    const FnEntry* e = fn_by_addr(target);
    if (!e) stop("ERROR", "bcheck.stop", "indirect", "indirect 0x%08X is no function of the table", target);
    ((void (*)(ppu_context*))e->sym)(ctx);
}

[[noreturn]] void named_stop(const char* sym) { stop("ERROR", "bcheck.stop", sym, "%s", sym); }

} // namespace

void stop(const char* verdict, const char* check, const char* where, const char* fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    Finding f{verdict, check, where, "", "", vfmt(fmt, ap)};
    va_end(ap);
    g_run->found.push_back(std::move(f));
    g_run->stopped = true;
    throw StopRun{};
}

void note(const char* verdict, const char* check, const char* where, const char* fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    Finding f{verdict, check, where, "", "", vfmt(fmt, ap)};
    va_end(ap);
    g_run->found.push_back(std::move(f));
}

const FnEntry* fn_by_addr(uint32_t addr)
{
    for (size_t i = 0; i < pkbc_fn_count; i++)
        if (pkbc_fn_table[i].addr == addr) return &pkbc_fn_table[i];
    return nullptr;
}

const FnEntry* fn_by_sym(const void* sym)
{
    for (size_t i = 0; i < pkbc_fn_count; i++)
        if (pkbc_fn_table[i].sym == sym) return &pkbc_fn_table[i];
    return nullptr;
}

void bound_call(uint32_t addr, void* ctx)
{
    Run* r = g_run;
    if (r && addr == r->unit) {
        r->body(ctx);
        return;
    }
    const FnEntry* e = fn_by_addr(addr);
    if (!e) stop("ERROR", "bcheck.stop", "binding", "binding 0x%08X is no function of the table", addr);
    if (e->cls == FN_HOST || e->cls == FN_OPAQUE)
        playback(e->cls == FN_HOST ? 3 : 4, addr, C(ctx));
    else if (e->lifted)
        e->lifted(ctx);
    else
        stop("ERROR", "bcheck.stop", "binding", "0x%08X has no lifted body", addr);
}

bool run_record(Run& r, std::vector<uint8_t>& ctx_out, std::string& err)
{
    const FnRecord& rec = *r.rec;
    vm_inline_ok = vm_inline_st_ok = std::strcmp(pkbc_lift_switches, "production") == 0;
    /* the commit set: every record byte, and the stack window from the lowest stack address minus the slack up to
     * the entry r1's frame header */
    Ranges bytes;
    auto add = [&](const std::vector<Seg>& v) {
        for (const Seg& s : v) bytes.emplace_back(s.ea, s.ea + (uint32_t)s.data.size());
    };
    add(rec.mem_in);
    add(rec.mem_out);
    for (const Host& h : rec.hosts) {
        add(h.in);
        add(h.out);
    }
    const uint64_t lo = rec.lowest_addr > r.row->slack ? rec.lowest_addr - r.row->slack : 0;
    bytes.emplace_back((uint32_t)lo, (uint32_t)(rec.entry_r1 + 112));
    if (!r.arena->commit(commit_set(bytes), r.poison)) {
        err = "cannot commit the record's pages";
        return false;
    }
    vm_base = r.arena->base();
    r.held.clear();
    r.hpend.clear();
    r.start.clear();
    r.known.clear();
    r.written.clear();
    r.found.clear();
    r.host_n = r.tb_n = 0;
    r.has_pending = r.stopped = false;
    r.pending = 0;
    std::map<uint32_t, uint8_t> in;
    for (const Seg& s : rec.mem_in)
        for (size_t i = 0; i < s.data.size(); i++) in[s.ea + (uint32_t)i] = s.data[i];
    for (const Tag& t : rec.tags)
        for (uint32_t i = 0; i < t.len; i++) {
            const uint32_t ea = t.ea + i;
            if (!r.arena->committed(ea)) {
                char m[96];
                std::snprintf(m, sizeof m, "in.mem.tag byte 0x%08X is outside the committed pages", ea);
                err = m;
                return false;
            }
            const uint8_t v = in.at(ea);
            r.start[ea] = v;
            r.known.insert(ea);
            if (t.cls == 'W' || t.k == 0)
                vm_base[ea] = v;
            else
                r.held[ea] = t.k;
        }
    for (size_t n = 0; n < rec.hosts.size(); n++)
        for (const Seg& s : rec.hosts[n].out)
            for (size_t i = 0; i < s.data.size(); i++) {
                const uint32_t ea = s.ea + (uint32_t)i;
                if (!r.start.count(ea) && !r.hpend.count(ea)) r.hpend[ea] = (uint32_t)n;
            }
    static ppu_context ctx;
    std::memcpy(&ctx, rec.ctx_in.data(), sizeof ctx);
    r.ctx = &ctx;
    g_trampoline_fn = nullptr;
    g_run = &r;
    const uint32_t own = mxcsr_get();
    fault_net_arm(r.arena->base(), r.arena->size(), rec.path.c_str());
    mxcsr_set(rec.mxcsr_in);
    try {
        r.body(&ctx);
        while (g_trampoline_fn) {
            void (*f)(void*) = g_trampoline_fn;
            const FnEntry* e = fn_by_sym((const void*)f);
            if (!e) stop("ERROR", "bcheck.stop", "slot", "the trampoline slot holds %p, no function of the table", (void*)f);
            if (e->cls != FN_LIFTED) { /* a host or opaque target ends the unit, pending */
                r.has_pending = true;
                r.pending = e->addr;
                g_trampoline_fn = nullptr;
                break;
            }
            g_trampoline_fn = nullptr;
            f(&ctx);
        }
    } catch (const StopRun&) {
        /* the finding is recorded */
    }
    r.mxcsr_end = mxcsr_get();
    mxcsr_set(own);
    fault_net_disarm();
    g_trampoline_fn = nullptr;
    if (!r.stopped) {
        if (r.host_n < rec.hosts.size())
            note("DIFF", "bcheck.host", "unused", "unused: %zu recorded calls not made (next is call #%zu, %s)", rec.hosts.size() - r.host_n,
                 r.host_n, host_key(rec.hosts[r.host_n].kind, rec.hosts[r.host_n].target).c_str());
        if (r.tb_n < rec.tb.size())
            note("DIFF", "bcheck.time", "unused", "%zu recorded timebase reads left unused (%zu of %zu read)", rec.tb.size() - r.tb_n, r.tb_n,
                 rec.tb.size());
    }
    ctx_out.assign((const uint8_t*)&ctx, (const uint8_t*)&ctx + sizeof ctx);
    g_run = nullptr;
    return true;
}

} // namespace pkbc

using pkbc::g_run;
using pkbc::stop;

extern "C" {

uint8_t vm_read8(uint64_t a) { return pkbc::rd((uint32_t)a); }
uint16_t vm_read16(uint64_t a)
{
    const uint32_t ea = (uint32_t)a;
    return (uint16_t)(pkbc::rd(ea) << 8 | pkbc::rd(ea + 1));
}
uint32_t vm_read32(uint64_t a)
{
    const uint32_t ea = (uint32_t)a;
    return (uint32_t)pkbc::rd(ea) << 24 | (uint32_t)pkbc::rd(ea + 1) << 16 | (uint32_t)pkbc::rd(ea + 2) << 8 | pkbc::rd(ea + 3);
}
uint64_t vm_read64(uint64_t a)
{
    const uint32_t ea = (uint32_t)a;
    return (uint64_t)vm_read32(ea) << 32 | vm_read32(ea + 4);
}
void vm_write8(uint64_t a, uint8_t v) { pkbc::wr((uint32_t)a, v); }
void vm_write16(uint64_t a, uint16_t v)
{
    const uint32_t ea = (uint32_t)a;
    pkbc::wr(ea, (uint8_t)(v >> 8));
    pkbc::wr(ea + 1, (uint8_t)v);
}
void vm_write32(uint64_t a, uint32_t v)
{
    const uint32_t ea = (uint32_t)a;
    for (int i = 0; i < 4; i++) pkbc::wr(ea + i, (uint8_t)(v >> (24 - 8 * i)));
}
void vm_write64(uint64_t a, uint64_t v)
{
    vm_write32(a, (uint32_t)(v >> 32));
    vm_write32((uint32_t)a + 4, (uint32_t)v);
}
int ppu_stwcx32(uint64_t addr, uint32_t expected, uint32_t val)
{
    if (vm_read32(addr) != expected) return 0;
    vm_write32(addr, val);
    return 1;
}
int ppu_stdcx64(uint64_t addr, uint64_t expected, uint64_t val)
{
    if (vm_read64(addr) != expected) return 0;
    vm_write64(addr, val);
    return 1;
}
uint64_t ppu_timebase_now(void)
{
    pkbc::Run& r = *g_run;
    if (r.tb_n >= r.rec->tb.size())
        stop("DIFF", "bcheck.time", "extra", "timebase read #%zu past the %zu recorded", r.tb_n, r.rec->tb.size());
    return r.rec->tb[r.tb_n++];
}
void ps3_indirect_call(ppu_context* ctx) { pkbc::indirect_to(ctx, (uint32_t)ctx->ctr); }
void ps3_indirect_call_to(ppu_context* ctx, uint32_t target) { pkbc::indirect_to(ctx, target); }
void lv2_syscall(ppu_context* ctx) { pkbc::playback(1, ctx->gpr[11], ctx); }
void ps3_hle_call(unsigned int nid, ppu_context* ctx) { pkbc::playback(2, nid, ctx); }
/* The SPU reservation query of a raw store: the unit runs alone, so no line is reserved. */
int spu_coh_is_reserved(uint32_t) { return 0; }
void ppu_st_coh(uint32_t, const void*, uint32_t) { pkbc::named_stop("ppu_st_coh"); }
void ppu_store_note(uint32_t, uint32_t) { pkbc::named_stop("ppu_store_note"); }

} // extern "C"
