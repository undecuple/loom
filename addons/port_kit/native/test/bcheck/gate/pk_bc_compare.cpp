/* addons/port_kit/native/test/bcheck/gate/pk_bc_compare.cpp  (developer-only) */
#include "pk_bc_compare.h"

#include "pk_bc_layout.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <set>
#include <unordered_map>

namespace pkbc {

namespace {

std::string hex8(uint32_t v)
{
    char b[16];
    std::snprintf(b, sizeof b, "0x%08X", v);
    return b;
}
std::string hexbytes(const uint8_t* p, size_t n)
{
    std::string s;
    char b[4];
    for (size_t i = 0; i < n; i++) {
        std::snprintf(b, sizeof b, "%02x", p[i]);
        s += b;
    }
    return s;
}
uint32_t u32(const uint8_t* p)
{
    uint32_t v;
    std::memcpy(&v, p, 4);
    return v;
}
uint64_t u64(const uint8_t* p)
{
    uint64_t v;
    std::memcpy(&v, p, 8);
    return v;
}
/* the value of a field as the result line prints it: the number for a scalar, the bytes for a vector */
std::string value(const Cmp& c, const uint8_t* ctx)
{
    char b[40];
    if (c.mask) std::snprintf(b, sizeof b, "0x%X", u32(ctx + c.offset) & c.mask);
    else if (c.size == 8) std::snprintf(b, sizeof b, "0x%016llX", (unsigned long long)u64(ctx + c.offset));
    else if (c.size == 4) std::snprintf(b, sizeof b, "0x%08X", u32(ctx + c.offset));
    else return hexbytes(ctx + c.offset, c.size);
    return b;
}
int64_t ordered(uint64_t bits) { return (int64_t)bits < 0 ? (int64_t)(0x8000000000000000ull - bits) : (int64_t)bits; }
int64_t ordered32(uint32_t bits) { return (int32_t)bits < 0 ? (int64_t)(0x80000000ull - bits) : (int64_t)bits; }

Finding mk(const char* verdict, const char* check, const std::string& where, const std::string& lifted, const std::string& native,
           const std::string& text)
{
    return Finding{verdict, check, where, lifted, native, text};
}

uint32_t window_lo(const FnRecord& rec, const Row& row)
{
    const uint64_t lo = rec.lowest_addr > row.slack ? rec.lowest_addr - row.slack : 0;
    return (uint32_t)(lo / kPage * kPage);
}

/* The stack below the entry r1 that the compare skips (with a pending target, only below the end r1). */
bool in_stack(const FnRecord& rec, const Row& row, uint32_t ea)
{
    const uint32_t entry = (uint32_t)rec.entry_r1, end_r1 = (uint32_t)u64(rec.ctx_out.data() + 8);
    return ea >= window_lo(rec, row) && ea < entry && !(rec.has_pending && ea >= end_r1);
}

/* The ULP distance of two float bit patterns as a tolerance reads them; -1 when either is a NaN. */
int64_t ulps_apart(const Tol& tol, uint64_t lb, uint64_t nb)
{
    double ld, nd;
    std::memcpy(&ld, &lb, 8);
    std::memcpy(&nd, &nb, 8);
    if (std::isnan(ld) || std::isnan(nd)) return -1;
    int64_t d;
    if (tol.f32) {
        const float lf = (float)ld, nf = (float)nd;
        uint32_t a, b;
        std::memcpy(&a, &lf, 4);
        std::memcpy(&b, &nf, 4);
        d = ordered32(a) - ordered32(b);
    } else {
        d = ordered(lb) - ordered(nb);
    }
    return d < 0 ? -d : d;
}

} // namespace

bool out_mem_in_stack(const FnRecord& rec, const Row& row, uint32_t& at)
{
    for (const Seg& s : rec.mem_out)
        for (size_t i = 0; i < s.data.size(); i++)
            if (in_stack(rec, row, s.ea + (uint32_t)i)) {
                at = s.ea + (uint32_t)i;
                return true;
            }
    return false;
}

const char* frame_slot(uint32_t ea, uint32_t entry)
{
    if (ea < entry) return nullptr;
    const uint32_t off = ea - entry;
    if (off >= 8 && off < 16) return "cr-save";
    if (off >= 16 && off < 24) return "lr-save";
    if (off >= 40 && off < 48) return "toc";
    if (off >= 48 && off < 112) return "param-save";
    return nullptr;
}

std::vector<Cmp> compared_fields(const Row& row, bool strict)
{
    const Exit ex = strict ? Exit::strict : row.exit;
    auto listed = [&](const std::string& n) { return std::find(row.custom.begin(), row.custom.end(), n) != row.custom.end(); };
    auto returned = [&](const std::string& n) { return std::find(row.returns.begin(), row.returns.end(), n) != row.returns.end(); };
    std::vector<Cmp> v;
    const CtxLayout& L = ppu_ctx_layout();
    for (size_t i = 0; i < L.count; i++) {
        const CtxField& f = L.fields[i];
        const std::string n = f.name;
        if (f.cls == C_NEVER) continue;
        auto whole = [&] { v.push_back(Cmp{n, f.offset, f.size, 0, f.kind}); };
        if (f.kind == K_CR) {
            for (int k = 0; k < 8; k++) {
                const std::string cn = "cr" + std::to_string(k);
                if (ex == Exit::strict || (ex == Exit::abi && cr_preserved(k)) || (ex == Exit::custom && listed(cn)))
                    v.push_back(Cmp{cn, f.offset, 4, cr_mask(k), f.kind});
            }
        } else if (n == "xer") {
            if (ex == Exit::strict || (ex == Exit::custom && listed("xer"))) {
                v.push_back(Cmp{"xer.so", f.offset, 4, kXerSo, f.kind});
                v.push_back(Cmp{"xer.ov", f.offset, 4, kXerOv, f.kind});
                v.push_back(Cmp{"xer.ca", f.offset, 4, kXerCa, f.kind});
                v.push_back(Cmp{"xer.count", f.offset, 4, kXerCount, f.kind});
            }
        } else if (f.kind == K_FPSCR) { /* the control fields always; status only when something reads it */
            v.push_back(Cmp{"fpscr.rn", f.offset, 4, kFpscrRn, f.kind});
            v.push_back(Cmp{"fpscr.ni", f.offset, 4, kFpscrNi, f.kind});
            v.push_back(Cmp{"fpscr.enables", f.offset, 4, kFpscrEnables, f.kind});
            if (row.fpscr_status) v.push_back(Cmp{"fpscr.status", f.offset, 4, kFpscrStatus, f.kind});
        } else if (f.kind == K_VSCR) {
            v.push_back(Cmp{"vscr.nj", f.offset, 4, kVscrNj, f.kind});
            if (row.vscr_sat) v.push_back(Cmp{"vscr.sat", f.offset, 4, kVscrSat, f.kind});
        } else if (ex == Exit::strict) {
            whole();
        } else if (ex == Exit::abi) {
            if (f.cls == C_PRESERVED || (f.cls == C_RESULT && returned(n))) whole();
        } else if (listed(n)) {
            whole();
        }
    }
    return v;
}

const Finding* verdict_of(const std::vector<Finding>& f)
{
    for (const Finding& x : f)
        if (x.verdict != "TOLERANT") return &x;
    return f.empty() ? nullptr : &f[0];
}

void compare(const Run& r, const FnRecord& ref, const uint8_t* fin, std::vector<Finding>& out)
{
    const Row& row = *r.row;
    const bool pend = ref.has_pending;
    const bool strict = row.exit == Exit::strict || pend;
    const uint32_t entry = (uint32_t)ref.entry_r1;
    std::unordered_map<uint32_t, uint8_t> want, untouched;
    std::set<uint32_t> outset;
    for (const Seg& s : ref.mem_in)
        for (size_t i = 0; i < s.data.size(); i++) want[s.ea + (uint32_t)i] = untouched[s.ea + (uint32_t)i] = s.data[i];
    for (const Seg& s : ref.mem_out)
        for (size_t i = 0; i < s.data.size(); i++) {
            want[s.ea + (uint32_t)i] = s.data[i];
            outset.insert(s.ea + (uint32_t)i);
        }
    const uint8_t* base = r.arena->base();
    auto expected = [&](uint32_t ea) {
        auto it = want.find(ea);
        return it != want.end() ? it->second : r.poison.at(ea);
    };
    auto stack = [&](uint32_t ea) { return in_stack(ref, row, ea); };
    auto skipped = [&](uint32_t ea) { return stack(ea) || frame_slot(ea, entry) != nullptr; };

    /* 2. memory: final values, sorted by address */
    std::vector<uint32_t> diffs;
    for (const auto& pg : r.arena->pages())
        for (uint32_t ea = pg.first; ea < pg.second; ea++) { /* every byte of every committed page */
            if (skipped(ea)) continue;
            if (base[ea] != expected(ea)) diffs.push_back(ea);
        }
    if (!diffs.empty()) {
        const uint32_t a = diffs[0];
        size_t run = 1;
        while (run < diffs.size() && diffs[run] == a + run) run++;
        uint8_t l[8], n[8];
        const size_t show = std::min<size_t>(run, 8);
        for (size_t i = 0; i < show; i++) {
            l[i] = expected(a + (uint32_t)i);
            n[i] = base[a + i];
        }
        char t[128];
        std::snprintf(t, sizeof t, "%s lifted=%s native=%s run=%zu bytes", hex8(a).c_str(), hexbytes(l, show).c_str(), hexbytes(n, show).c_str(), run);
        out.push_back(mk("DIFF", "bcheck.mem", hex8(a), hexbytes(l, show), hexbytes(n, show), t));
    }
    if (row.writeset_strict) {
        std::set<uint32_t> mine;
        for (uint32_t ea : r.written)
            if (!skipped(ea)) mine.insert(ea);
        for (const auto& pg : r.arena->pages())
            for (uint32_t ea = pg.first; ea < pg.second; ea++) {
                if (skipped(ea)) continue;
                auto u = untouched.find(ea);
                if (base[ea] != (u != untouched.end() ? u->second : r.poison.at(ea))) mine.insert(ea);
            }
        std::set<uint32_t> theirs;
        for (uint32_t ea : outset)
            if (!skipped(ea)) theirs.insert(ea);
        for (uint32_t ea : theirs)
            if (!mine.count(ea)) {
                out.push_back(mk("DIFF", "bcheck.mem.writeset", hex8(ea), "", "", hex8(ea) + " written by the lifted body only"));
                break;
            }
        for (uint32_t ea : mine)
            if (!theirs.count(ea)) {
                out.push_back(mk("DIFF", "bcheck.mem.writeset", hex8(ea), "", "", hex8(ea) + " written by the native body only"));
                break;
            }
    }
    /* 3. the pending target */
    if (pend != r.has_pending || (pend && ref.pending != r.pending)) {
        const std::string l = pend ? hex8((uint32_t)ref.pending) : "none", n = r.has_pending ? hex8(r.pending) : "none";
        out.push_back(mk("DIFF", "bcheck.pending", "pending", l, n, "lifted=" + l + " native=" + n));
    }
    /* 4. the context under the row's policy */
    const uint8_t* rc = ref.ctx_out.data();
    for (const Cmp& c : compared_fields(row, strict)) {
        bool same;
        if (c.mask) same = (u32(rc + c.offset) & c.mask) == (u32(fin + c.offset) & c.mask);
        else same = std::memcmp(rc + c.offset, fin + c.offset, c.size) == 0;
        if (same) continue;
        const std::string l = value(c, rc), n = value(c, fin);
        if (c.kind == K_FPR) {
            const uint64_t lb = u64(rc + c.offset), nb = u64(fin + c.offset);
            double ld, nd;
            std::memcpy(&ld, &lb, 8);
            std::memcpy(&nd, &nb, 8);
            const Tol* tol = nullptr;
            for (const Tol& t : row.tol)
                if (t.where == c.name) tol = &t;
            if (std::isnan(ld) || std::isnan(nd)) {
                out.push_back(mk("DIFF", "bcheck.float", c.name, l, n, c.name + " NaN payload: lifted=" + l + " native=" + n));
                continue;
            }
            if (tol) {
                const int64_t d = ulps_apart(*tol, lb, nb);
                char t[96];
                if ((uint64_t)d <= tol->ulps) {
                    std::snprintf(t, sizeof t, "%s ulps=%lld", c.name.c_str(), (long long)d);
                    out.push_back(mk("TOLERANT", "bcheck.float", c.name, l, n, t));
                } else {
                    std::snprintf(t, sizeof t, "%s ulps=%lld outside the tolerance of %u: lifted=%s native=%s", c.name.c_str(), (long long)d,
                                  tol->ulps, l.c_str(), n.c_str());
                    out.push_back(mk("DIFF", "bcheck.float", c.name, l, n, t));
                }
                continue;
            }
        }
        out.push_back(mk("DIFF", "bcheck.regs", c.name, l, n,
                         c.name + " lifted=" + l + " native=" + n + " (policy " + (strict ? "strict" : exit_name(row.exit)) + ")"));
    }
    /* 5. the frame header: the TOC slot always, the CR and LR save slots and the parameter save area under strict */
    for (const char* slot : {"cr-save", "lr-save", "toc", "param-save"}) {
        if (!strict && std::strcmp(slot, "toc")) continue;
        for (uint32_t ea = entry + 8; ea < entry + 112; ea++) {
            const char* s = frame_slot(ea, entry);
            if (!s || std::strcmp(s, slot) || !r.arena->committed(ea)) continue;
            if (base[ea] != expected(ea)) {
                char t[128];
                std::snprintf(t, sizeof t, "%s %u(r1) at %s lifted=%02x native=%02x", slot, ea - entry, hex8(ea).c_str(), expected(ea), base[ea]);
                uint8_t l = expected(ea), n = base[ea];
                out.push_back(mk("DIFF", "bcheck.frame", hex8(ea), hexbytes(&l, 1), hexbytes(&n, 1), t));
                break;
            }
        }
    }
    /* 6. the FP environment at the end */
    if (r.mxcsr_end != ref.mxcsr_out) {
        char l[16], n[16];
        std::snprintf(l, sizeof l, "0x%04X", ref.mxcsr_out);
        std::snprintf(n, sizeof n, "0x%04X", r.mxcsr_end);
        out.push_back(mk("DIFF", "bcheck.fpenv", "mxcsr", l, n, std::string("mxcsr lifted=") + l + " native=" + n));
    }
}

std::vector<FlipLoc> flip_locations(const FnRecord& rec, const Row& row)
{
    std::vector<FlipLoc> v;
    const bool strict = row.exit == Exit::strict || rec.has_pending;
    const uint32_t entry = (uint32_t)rec.entry_r1;
    for (const Seg& s : rec.mem_out)
        for (size_t i = 0; i < s.data.size(); i++) {
            const uint32_t ea = s.ea + (uint32_t)i;
            if (in_stack(rec, row, ea)) continue;
            const char* slot = frame_slot(ea, entry);
            if (slot && !strict && std::strcmp(slot, "toc")) continue;
            v.push_back(FlipLoc{FlipLoc::MEM, ea, 0, hex8(ea)});
        }
    for (const Cmp& c : compared_fields(row, strict)) {
        const Tol* tol = nullptr;
        if (c.kind == K_FPR)
            for (const Tol& t : row.tol)
                if (t.where == c.name) tol = &t;
        for (uint32_t b = 0; b < c.size; b++) {
            uint32_t m = c.mask ? (c.mask >> (8 * b)) & 0xFF : 0xFF;
            int bit = -1;
            for (int k = 0; k < 8 && bit < 0; k++) {
                if (!(m & (1u << k))) continue;
                /* a toleranced float: the lowest bit whose flip lies outside the tolerance (a flip inside it is no
                 * difference by design, so that byte has no location) */
                if (tol) {
                    const uint64_t was = u64(rec.ctx_out.data() + c.offset), now = was ^ (1ull << (8 * b + k));
                    const int64_t d = ulps_apart(*tol, was, now);
                    if (d >= 0 && (uint64_t)d <= tol->ulps) continue;
                }
                bit = k;
            }
            if (bit >= 0) v.push_back(FlipLoc{FlipLoc::CTX, c.offset + b, (uint8_t)bit, c.name});
        }
    }
    /* every location above is compared */
    if (rec.has_pending) v.push_back(FlipLoc{FlipLoc::PENDING, 0, 2, "pending"});
    v.push_back(FlipLoc{FlipLoc::FPENV, 0, 15, "mxcsr"});
    return v;
}

void apply_flip(FnRecord& rec, const FlipLoc& f)
{
    switch (f.what) {
    case FlipLoc::MEM:
        for (Seg& s : rec.mem_out)
            if (f.at >= s.ea && f.at < s.ea + s.data.size()) s.data[f.at - s.ea] ^= (uint8_t)(1u << f.bit);
        break;
    case FlipLoc::CTX: rec.ctx_out[f.at] ^= (uint8_t)(1u << f.bit); break;
    case FlipLoc::PENDING: rec.pending ^= 1ull << f.bit; break;
    case FlipLoc::FPENV: rec.mxcsr_out ^= 1u << f.bit; break;
    }
}

std::vector<std::pair<std::string, std::string>> outcome(const Run& r, const uint8_t* ctx, const std::vector<Finding>& found)
{
    std::vector<std::pair<std::string, std::string>> o;
    const Finding* v = verdict_of(found);
    o.emplace_back("verdict", v ? v->verdict + " " + v->check + " " + v->text : "EXACT");
    const CtxLayout& L = ppu_ctx_layout();
    for (size_t i = 0; i < L.count; i++) o.emplace_back(L.fields[i].name, hexbytes(ctx + L.fields[i].offset, L.fields[i].size));
    std::set<uint32_t> rec_bytes;
    for (const Seg& s : r.rec->mem_out)
        for (size_t i = 0; i < s.data.size(); i++) rec_bytes.insert(s.ea + (uint32_t)i);
    for (const Host& h : r.rec->hosts)
        for (const Seg& s : h.out)
            for (size_t i = 0; i < s.data.size(); i++) rec_bytes.insert(s.ea + (uint32_t)i);
    const uint32_t entry = (uint32_t)r.rec->entry_r1, wlo = window_lo(*r.rec, *r.row);
    const uint8_t* base = r.arena->base();
    for (const auto& pg : r.arena->pages())
        for (uint32_t ea = pg.first; ea < pg.second; ea++) {
            if (ea >= wlo && ea < entry) continue;
            if (r.start.count(ea) || rec_bytes.count(ea) || base[ea] != r.poison.at(ea)) o.emplace_back("m " + hex8(ea), hexbytes(base + ea, 1));
        }
    o.emplace_back("host calls", std::to_string(r.host_n));
    o.emplace_back("timebase reads", std::to_string(r.tb_n));
    o.emplace_back("pending", r.has_pending ? hex8(r.pending) : "none");
    o.emplace_back("mxcsr", std::to_string(r.mxcsr_end));
    return o;
}

} // namespace pkbc
