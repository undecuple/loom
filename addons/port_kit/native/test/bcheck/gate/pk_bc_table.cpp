/* addons/port_kit/native/test/bcheck/gate/pk_bc_table.cpp  (developer-only) */
#include "pk_bc_table.h"

#include "pk_bc_layout.h"

#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>
#include <sstream>

namespace pkbc {

namespace {

bool fail(std::string& err, int line, const std::string& what)
{
    err = "line " + std::to_string(line) + ": " + what;
    return false;
}

std::vector<std::string> split(const std::string& s, char sep)
{
    std::vector<std::string> v;
    std::string cur;
    for (char c : s) {
        if (c == sep) {
            v.push_back(cur);
            cur.clear();
        } else {
            cur += c;
        }
    }
    v.push_back(cur);
    return v;
}

bool gpr(const std::string& s, int& r)
{
    if (s.size() < 2 || s.size() > 3 || s[0] != 'r') return false;
    for (size_t i = 1; i < s.size(); i++)
        if (s[i] < '0' || s[i] > '9') return false;
    if (s.size() == 3 && s[1] == '0') return false;
    r = std::atoi(s.c_str() + 1);
    return r < 32;
}

bool uint(const std::string& s, uint32_t& v, uint32_t max)
{
    if (s.empty() || s.size() > 10) return false;
    for (char c : s)
        if (c < '0' || c > '9') return false;
    const unsigned long long x = std::strtoull(s.c_str(), nullptr, 10);
    if (x > max) return false;
    v = (uint32_t)x;
    return true;
}

bool hex32(const std::string& s, uint32_t& v)
{
    if (s.size() != 10 || s.compare(0, 2, "0x")) return false;
    for (size_t i = 2; i < s.size(); i++)
        if (!std::isxdigit((unsigned char)s[i])) return false;
    v = (uint32_t)std::strtoul(s.c_str() + 2, nullptr, 16);
    return true;
}

bool field_name(const std::string& n)
{
    if (n.size() == 3 && n.compare(0, 2, "cr") == 0 && n[2] >= '0' && n[2] <= '7') return true;
    const CtxField* f = ctx_field(n.c_str());
    return f && f->cls != C_NEVER && n != "cr";
}

bool ranges(const std::string& s, std::vector<Range>& out)
{
    if (s == "-") return true;
    for (const std::string& part : split(s, ',')) {
        const std::vector<std::string> pl = split(part, ':');
        Range r;
        if (pl.size() != 2 || !gpr(pl[0], r.ptr)) return false;
        if (!gpr(pl[1], r.len_reg)) {
            r.len_reg = -1;
            if (!uint(pl[1], r.len, 0x100000) || !r.len) return false;
        }
        out.push_back(r);
    }
    return true;
}

} // namespace

const char* class_name(Class c) { return c == Class::gameplay ? "gameplay" : c == Class::presentation ? "presentation" : "render"; }
const char* exit_name(Exit e)
{
    return e == Exit::live ? "live" : e == Exit::abi ? "abi" : e == Exit::strict ? "strict" : "custom";
}

const Row* Table::row(uint32_t addr) const
{
    for (const Row& r : rows)
        if (r.addr == addr) return &r;
    return nullptr;
}
const Sig* Table::sig(const std::string& key) const
{
    auto it = sigs.find(key);
    return it == sigs.end() ? nullptr : &it->second;
}

bool parse_table(const std::string& text, Table& t, std::string& err)
{
    t = Table();
    std::istringstream in(text);
    std::string line;
    int no = 0;
    while (std::getline(in, line)) {
        no++;
        if (no == 1) {
            if (line != "loom.bcheck-rows/1") return fail(err, no, "not a loom.bcheck-rows/1 file");
            continue;
        }
        if (line.empty()) continue;
        std::vector<std::string> w = split(line, ' ');
        std::map<std::string, std::string> kv;
        for (size_t i = 1; i < w.size(); i++) {
            const size_t eq = w[i].find('=');
            if (eq == std::string::npos || eq == 0 || eq + 1 == w[i].size()) return fail(err, no, "word '" + w[i] + "' is not key=value");
            if (!kv.emplace(w[i].substr(0, eq), w[i].substr(eq + 1)).second) return fail(err, no, "key " + w[i].substr(0, eq) + " twice");
        }
        auto need = [&](const std::set<std::string>& keys) -> bool {
            for (const auto& k : kv)
                if (!keys.count(k.first)) return fail(err, no, "unknown key " + k.first);
            for (const std::string& k : keys)
                if (!kv.count(k)) return fail(err, no, "missing key " + k);
            return true;
        };
        if (w[0] == "row") {
            if (!need({"addr", "class", "exit", "slack", "writeset", "fpscr_status", "vscr_sat", "native", "returns", "custom"})) return false;
            Row r;
            if (!hex32(kv["addr"], r.addr)) return fail(err, no, "bad addr " + kv["addr"]);
            if (t.row(r.addr)) return fail(err, no, "duplicate row " + kv["addr"]);
            const std::string& c = kv["class"];
            if (c == "gameplay") r.cls = Class::gameplay;
            else if (c == "presentation") r.cls = Class::presentation;
            else if (c == "render") r.cls = Class::render;
            else return fail(err, no, "bad class " + c);
            const std::string& e = kv["exit"];
            if (e == "abi") r.exit = Exit::abi;
            else if (e == "strict") r.exit = Exit::strict;
            else if (e == "custom") r.exit = Exit::custom;
            else return fail(err, no, "bad exit " + e + " (live is a later step)");
            if (!uint(kv["slack"], r.slack, 1u << 20)) return fail(err, no, "bad slack " + kv["slack"]);
            if (kv["writeset"] != "final" && kv["writeset"] != "strict") return fail(err, no, "bad writeset " + kv["writeset"]);
            r.writeset_strict = kv["writeset"] == "strict";
            for (const char* b : {"fpscr_status", "vscr_sat"}) {
                if (kv[b] != "0" && kv[b] != "1") return fail(err, no, std::string("bad ") + b);
            }
            r.fpscr_status = kv["fpscr_status"] == "1";
            r.vscr_sat = kv["vscr_sat"] == "1";
            r.native = kv["native"];
            if (r.native.size() != 64 || r.native.find_first_not_of("0123456789abcdef") != std::string::npos)
                return fail(err, no, "bad native " + r.native);
            for (const std::string& x : split(kv["returns"], ','))
                if (x != "r3" && x != "r4" && x != "f1" && x != "f2" && x != "f3" && x != "f4" && x != "v2")
                    return fail(err, no, "bad returns entry " + x);
            r.returns = split(kv["returns"], ',');
            if (kv["custom"] != "-") {
                r.custom = split(kv["custom"], ',');
                for (const std::string& x : r.custom)
                    if (!field_name(x)) return fail(err, no, "bad custom field " + x);
            }
            if ((r.exit == Exit::custom) != !r.custom.empty()) return fail(err, no, "custom fields need exit=custom and the reverse");
            t.rows.push_back(r);
        } else if (w[0] == "tol") {
            if (!need({"addr", "where", "as", "ulps"})) return false;
            uint32_t a = 0;
            if (!hex32(kv["addr"], a)) return fail(err, no, "bad addr " + kv["addr"]);
            Row* r = nullptr;
            for (Row& x : t.rows)
                if (x.addr == a) r = &x;
            if (!r) return fail(err, no, "tolerance before its row " + kv["addr"]);
            if (r->cls != Class::presentation) return fail(err, no, "a tolerance on a row that is not presentation");
            Tol tl;
            tl.where = kv["where"];
            const CtxField* f = ctx_field(tl.where.c_str());
            if (!f || f->kind != K_FPR) return fail(err, no, "tolerance where " + tl.where + " is not an FPR");
            if (kv["as"] != "f64" && kv["as"] != "f32") return fail(err, no, "bad as " + kv["as"]);
            tl.f32 = kv["as"] == "f32";
            if (!uint(kv["ulps"], tl.ulps, 1u << 20)) return fail(err, no, "bad ulps " + kv["ulps"]);
            r->tol.push_back(tl);
        } else if (w[0] == "sig") {
            if (!need({"key", "args", "results", "in", "out", "exhaustive", "kind"})) return false;
            Sig s;
            s.key = kv["key"];
            unsigned v = 0;
            char tail = 0;
            const bool ok = (s.key.compare(0, 4, "sys:") == 0 && s.key.size() > 4 && s.key.find_first_not_of("0123456789", 4) == std::string::npos) ||
                            (s.key.size() == 14 && (s.key.compare(0, 4, "nid:") == 0) && std::sscanf(s.key.c_str() + 4, "0x%8X%c", &v, &tail) == 1) ||
                            (s.key.size() == 13 && (s.key.compare(0, 3, "fn:") == 0) && std::sscanf(s.key.c_str() + 3, "0x%8X%c", &v, &tail) == 1);
            if (!ok) return fail(err, no, "bad signature key " + s.key);
            if (t.sigs.count(s.key)) return fail(err, no, "duplicate signature " + s.key);
            if (kv["args"] != "-")
                for (const std::string& x : split(kv["args"], ',')) {
                    int r = 0;
                    if (!gpr(x, r)) return fail(err, no, "bad argument register " + x);
                    s.args.push_back(r);
                }
            if (kv["results"] != "-")
                for (const std::string& x : split(kv["results"], ',')) {
                    if (!field_name(x)) return fail(err, no, "bad result field " + x);
                    s.results.push_back(x);
                }
            if (!ranges(kv["in"], s.in)) return fail(err, no, "bad in ranges " + kv["in"]);
            if (!ranges(kv["out"], s.out)) return fail(err, no, "bad out ranges " + kv["out"]);
            if (kv["exhaustive"] != "0" && kv["exhaustive"] != "1") return fail(err, no, "bad exhaustive");
            s.exhaustive = kv["exhaustive"] == "1";
            s.kind = kv["kind"];
            const bool fn = s.key.compare(0, 3, "fn:") == 0;
            if (fn ? (s.kind != "host" && s.kind != "opaque") : s.kind != "-") return fail(err, no, "bad kind " + s.kind + " for " + s.key);
            t.sigs[s.key] = s;
        } else {
            return fail(err, no, "unknown line type " + w[0]);
        }
    }
    if (no == 0) return fail(err, 1, "empty file");
    return true;
}

bool read_table(const std::string& path, Table& t, std::string& err)
{
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) {
        err = "cannot open " + path;
        return false;
    }
    std::string text;
    char buf[4096];
    size_t n;
    while ((n = std::fread(buf, 1, sizeof buf, f)) > 0) text.append(buf, n);
    std::fclose(f);
    return parse_table(text, t, err);
}

} // namespace pkbc
