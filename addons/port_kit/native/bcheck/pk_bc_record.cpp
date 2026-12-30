/* addons/port_kit/native/bcheck/pk_bc_record.cpp  (developer-only) */
#include "pk_bc_record.h"

#include "pk_bc_layout.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>

namespace pkbc {

namespace {

uint32_t le32(const uint8_t* p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
uint64_t le64(const uint8_t* p) { return (uint64_t)le32(p) | (uint64_t)le32(p + 4) << 32; }

bool fail(std::string& err, const std::string& what)
{
    err = what;
    return false;
}

std::string hex(uint64_t v)
{
    char b[24];
    std::snprintf(b, sizeof b, "0x%llX", (unsigned long long)v);
    return b;
}

/* Inside the window, tested without wrapping: ea below the end, and the size within what is left. */
bool in_window(uint64_t ea, uint64_t size) { return ea < kWindowEnd && size <= kWindowEnd - ea; }

bool seg_of(const pkdev::Blob& b, Seg& s, std::string& err)
{
    if (!in_window(b.ea, b.data.size()))
        return fail(err, b.name + " at " + hex(b.ea) + " (" + std::to_string(b.data.size()) + " bytes) reaches past the gate's window");
    s.ea = (uint32_t)b.ea;
    s.data = b.data;
    return true;
}

/* Several segments of one blob name may not overlap one another. */
bool no_overlap(const std::vector<Seg>& v, const std::string& name, std::string& err)
{
    std::set<uint32_t> seen;
    for (const Seg& s : v)
        for (size_t i = 0; i < s.data.size(); i++)
            if (!seen.insert(s.ea + (uint32_t)i).second) {
                char m[96];
                std::snprintf(m, sizeof m, "%s segments overlap at 0x%08X", name.c_str(), s.ea + (unsigned)i);
                return fail(err, m);
            }
    return true;
}

} // namespace

const char* host_kind_name(uint8_t kind)
{
    switch (kind) {
    case 1: return "syscall";
    case 2: return "import";
    case 3: return "native-bound";
    case 4: return "opaque";
    }
    return "unknown";
}

bool decode_fn_record(const pkdev::Record& r, FnRecord& o, std::string& err)
{
    o = FnRecord();
    o.path = r.path;
    o.unit = r.unit;
    {
        unsigned a = 0;
        char tail = 0;
        if (r.unit.size() != 13 || std::sscanf(r.unit.c_str(), "fn:0x%8X%c", &a, &tail) != 1)
            return fail(err, "unit " + r.unit + " is not fn:0x%08X");
        o.addr = a;
    }
    std::map<int, Host> hosts;
    std::set<std::string> once;
    for (const pkdev::Blob& b : r.blobs) {
        const std::string& n = b.name;
        const bool repeatable = n == "in.mem" || n == "out.mem" ||
                                (n.compare(0, 8, "in.host.") == 0 && (n.size() > 3 && (n.compare(n.size() - 3, 3, ".in") == 0 ||
                                                                                       n.compare(n.size() - 4, 4, ".out") == 0)));
        if (!repeatable && !once.insert(n).second) return fail(err, "blob " + n + " appears twice");
        if (n.compare(0, 7, "in.dev.") == 0) return fail(err, "unsupported in.dev (special-address events are a later step)");
        if (n == "meta.ctx_layout") {
            if (std::string(b.data.begin(), b.data.end()) != kCtxLayoutId)
                return fail(err, "meta.ctx_layout is not " + std::string(kCtxLayoutId));
        } else if (n == "meta.capture") {
            std::string t(b.data.begin(), b.data.end()), line;
            size_t at = 0;
            while (at < t.size()) {
                size_t e = t.find('\n', at);
                if (e == std::string::npos) e = t.size();
                line = t.substr(at, e - at);
                at = e + 1;
                if (line.empty()) continue;
                const size_t eq = line.find('=');
                if (eq == std::string::npos || eq == 0) return fail(err, "meta.capture line '" + line + "' is not key=value");
                o.capture[line.substr(0, eq)] = line.substr(eq + 1);
            }
        } else if (n == "meta.fpenv") {
            if (b.data.size() != 8) return fail(err, "meta.fpenv is " + std::to_string(b.data.size()) + " bytes, not 8");
            o.mxcsr_in = le32(b.data.data());
            o.mxcsr_out = le32(b.data.data() + 4);
        } else if (n == "meta.stack") {
            if (b.data.size() != 24) return fail(err, "meta.stack is " + std::to_string(b.data.size()) + " bytes, not 24");
            o.entry_r1 = le64(b.data.data());
            o.lowest_r1 = le64(b.data.data() + 8);
            o.lowest_addr = le64(b.data.data() + 16);
        } else if (n == "meta.trivial") {
            if (b.data.size() != 1 || b.data[0] > 1) return fail(err, "meta.trivial is not one byte 0 or 1");
            o.trivial = b.data[0] == 1;
        } else if (n == "in.ctx" || n == "out.ctx") {
            if (b.data.size() != kCtxSize)
                return fail(err, n + " is " + std::to_string(b.data.size()) + " bytes, not " + std::to_string(kCtxSize));
            (n == "in.ctx" ? o.ctx_in : o.ctx_out) = b.data;
        } else if (n == "in.mem" || n == "out.mem") {
            Seg s;
            if (!seg_of(b, s, err)) return false;
            (n == "in.mem" ? o.mem_in : o.mem_out).push_back(std::move(s));
        } else if (n == "in.mem.tag") {
            if (b.data.size() % 16) return fail(err, "in.mem.tag is not a whole number of 16-byte runs");
            for (size_t i = 0; i < b.data.size(); i += 16) {
                Tag t;
                t.ea = le32(&b.data[i]);
                t.len = le32(&b.data[i + 4]);
                t.cls = (char)b.data[i + 8];
                t.k = le32(&b.data[i + 12]);
                if (t.cls != 'U' && t.cls != 'W' && t.cls != 'R') return fail(err, "in.mem.tag run with class other than U, W, R");
                if (t.cls == 'W' && t.k) return fail(err, "in.mem.tag W run with k above 0");
                if (!t.len) return fail(err, "in.mem.tag run of length 0");
                if (!in_window(t.ea, t.len)) return fail(err, "in.mem.tag run at " + hex(t.ea) + " reaches past the gate's window");
                o.tags.push_back(t);
            }
        } else if (n == "in.tb") {
            if (b.data.size() % 8) return fail(err, "in.tb is not a whole number of u64 values");
            for (size_t i = 0; i < b.data.size(); i += 8) o.tb.push_back(le64(&b.data[i]));
        } else if (n == "out.pending") {
            if (b.data.size() != 16 || b.data[0] > 1) return fail(err, "out.pending is not {u8 has_target, pad, u64 target}");
            o.has_pending = b.data[0] == 1;
            o.pending = le64(&b.data[8]);
            if (!o.has_pending && o.pending) return fail(err, "out.pending has a target without has_target");
        } else if (n.compare(0, 8, "in.host.") == 0) {
            const char* p = n.c_str() + 8;
            char* end = nullptr;
            const long idx = std::strtol(p, &end, 10);
            if (end == p || idx < 0 || idx > 100000 || (end > p + 1 && *p == '0')) return fail(err, "blob " + n + " has no host number");
            Host& h = hosts[(int)idx];
            const std::string rest = end;
            if (rest.empty()) {
                if (b.data.size() != 16) return fail(err, n + " is not {u8 kind, pad, u64 target}");
                h.kind = b.data[0];
                h.target = le64(&b.data[8]);
                if (h.kind < 1 || h.kind > 4) return fail(err, n + " has kind " + std::to_string(h.kind));
            } else if (rest == ".ctx" || rest == ".ret") {
                if (b.data.size() != kCtxSize) return fail(err, n + " is not " + std::to_string(kCtxSize) + " bytes");
                (rest == ".ctx" ? h.ctx : h.ret) = b.data;
            } else if (rest == ".in" || rest == ".out") {
                Seg s;
                if (!seg_of(b, s, err)) return false;
                (rest == ".in" ? h.in : h.out).push_back(std::move(s));
            } else {
                return fail(err, "unknown blob " + n);
            }
        } else if (n.compare(0, 5, "meta.") == 0) {
            /* other notes are kept by the file and not read */
        } else {
            return fail(err, "unknown blob " + n);
        }
    }
    if (once.find("meta.ctx_layout") == once.end()) return fail(err, "no meta.ctx_layout");
    for (const char* need : {"in.ctx", "out.ctx", "meta.fpenv", "meta.stack", "out.pending"})
        if (once.find(need) == once.end()) return fail(err, std::string("no ") + need);
    int want = 0;
    for (auto& kv : hosts) {
        if (kv.first != want) return fail(err, "host blobs are not numbered from 0 without gaps (missing in.host." + std::to_string(want) + ")");
        want++;
        if (!kv.second.kind) return fail(err, "in.host." + std::to_string(kv.first) + " is missing");
        if (kv.second.ctx.empty() || kv.second.ret.empty())
            return fail(err, "in.host." + std::to_string(kv.first) + " lacks its .ctx or .ret");
        if (!no_overlap(kv.second.in, "in.host." + std::to_string(kv.first) + ".in", err) ||
            !no_overlap(kv.second.out, "in.host." + std::to_string(kv.first) + ".out", err))
            return false;
        o.hosts.push_back(std::move(kv.second));
    }
    if (!no_overlap(o.mem_in, "in.mem", err) || !no_overlap(o.mem_out, "out.mem", err)) return false;
    /* the tag runs cover every in.mem byte exactly once, and nothing else */
    std::map<uint32_t, int> cover;
    for (const Seg& s : o.mem_in)
        for (size_t i = 0; i < s.data.size(); i++) cover[s.ea + (uint32_t)i] = 0;
    for (const Tag& t : o.tags)
        for (uint32_t i = 0; i < t.len; i++) {
            auto it = cover.find(t.ea + i);
            char m[112];
            if (it == cover.end()) {
                std::snprintf(m, sizeof m, "in.mem.tag run at 0x%08X+%u reaches 0x%08X, outside in.mem", t.ea, t.len, t.ea + i);
                return fail(err, m);
            }
            if (++it->second > 1) {
                std::snprintf(m, sizeof m, "in.mem.tag runs cover 0x%08X twice", t.ea + i);
                return fail(err, m);
            }
        }
    for (const auto& kv : cover)
        if (!kv.second) {
            char m[80];
            std::snprintf(m, sizeof m, "in.mem byte 0x%08X has no tag", kv.first);
            return fail(err, m);
        }
    if (o.capture.count("fpmode")) {
        o.fpmode = o.capture["fpmode"];
        if (o.fpmode != "nearest" && o.fpmode != "zero") return fail(err, "meta.capture fpmode=" + o.fpmode + " is not nearest or zero");
    }
    /* the float mode is the MXCSR rounding control (bits 13-14) the record starts under */
    {
        static const char* rounds[] = {"to nearest", "down", "up", "toward zero"};
        const uint32_t rc = (o.mxcsr_in >> 13) & 3;
        if (rc != (o.fpmode == "zero" ? 3u : 0u))
            return fail(err, "meta.capture fpmode=" + o.fpmode + " but meta.fpenv's MXCSR at entry (" + hex(o.mxcsr_in) + ") rounds " + rounds[rc]);
    }
    /* meta.stack against the contexts, inside the window without wrapping */
    const CtxField* r1 = ctx_field("r1");
    const uint64_t in_r1 = le64(o.ctx_in.data() + r1->offset), end_r1 = le64(o.ctx_out.data() + r1->offset);
    if (!in_window(o.entry_r1, kFrameHeader))
        return fail(err, "meta.stack entry r1 " + hex(o.entry_r1) + " leaves no frame header inside the gate's window");
    if (o.entry_r1 != in_r1) return fail(err, "meta.stack entry r1 " + hex(o.entry_r1) + " is not in.ctx r1 " + hex(in_r1));
    if (o.lowest_r1 > o.entry_r1 || o.lowest_r1 > end_r1)
        return fail(err, "meta.stack lowest r1 " + hex(o.lowest_r1) + " lies above the entry r1 or out.ctx r1 " + hex(end_r1));
    if (o.lowest_addr > o.lowest_r1 || o.lowest_r1 - o.lowest_addr > kRedZone)
        return fail(err, "meta.stack lowest stack address " + hex(o.lowest_addr) + " is not within the " + std::to_string(kRedZone) +
                             "-byte zone below the lowest r1 " + hex(o.lowest_r1));
    if (o.entry_r1 - o.lowest_addr > kMaxStack)
        return fail(err, "meta.stack reaches " + hex(o.entry_r1 - o.lowest_addr) + " bytes below the entry r1, more than " + hex(kMaxStack));
    return true;
}

bool read_fn_record(const std::string& path, FnRecord& out, std::string& err)
{
    pkdev::Record r;
    if (!pkdev::read_record(path, r, &err)) return false;
    return decode_fn_record(r, out, err);
}

} // namespace pkbc
