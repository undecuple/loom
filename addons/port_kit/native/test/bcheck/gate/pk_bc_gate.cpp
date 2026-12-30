/* addons/port_kit/native/test/bcheck/gate/pk_bc_gate.cpp  (developer-only, Linux x86-64)
 *
 * The behaviour check's command line (README, "The behaviour check (gate)"):
 *
 *   bc_harness gate fn:0x%08X REC... --table ROWS --body twin|lifted|noop
 *              [--control flip|noop|lifted|poison|repeat] [--poison 00|ff|seed:N] [--deadline S] [--result-dir DIR]
 *
 * The gate process reads the table, checks the native object's hash against the row (twin bodies), and runs the
 * records in worker processes it starts with an empty environment ("bc_harness worker ..."): a worker that faults,
 * exits or stalls inside a record is replaced and the rest of the records go to the next one. Workers report over a
 * channel of their own, keyed by record, so every record gets exactly one verdict. The gate prints one line per
 * record, a FAIL line naming the check when the run fails, and one CHECK line; it writes loom.behaviour-check/1 when
 * --result-dir is given (a twin's result, or a control's). */
#include "pk_bc.h"
#include "pk_bc_compare.h"
#include "pk_bc_layout.h"
#include "pk_bc_run.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <csignal>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <map>
#include <poll.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/prctl.h>
#endif

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define PKBC_ASAN 1
/* Workers run with an empty environment, so the sanitizer's options are built in: the fault net handles SIGSEGV. */
extern "C" const char* __asan_default_options() { return "allow_user_segv_handler=1:handle_segv=0:detect_leaks=0"; }
#endif
#endif
#ifndef PKBC_ASAN
#define PKBC_ASAN 0
#endif

namespace pkbc {

namespace {

/* SHA-256 (FIPS 180-4) for the identities a result carries. */
struct Sha256 {
    uint32_t h[8] = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au, 0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
    uint8_t buf[64];
    size_t n = 0;
    uint64_t len = 0;
    static uint32_t rotr(uint32_t x, int r) { return (x >> r) | (x << (32 - r)); }
    void block(const uint8_t* p)
    {
        static const uint32_t k[64] = {
            0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
            0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
            0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
            0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
            0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
            0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
            0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
            0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u};
        uint32_t w[64];
        for (int i = 0; i < 16; i++)
            w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
        for (int i = 16; i < 64; i++) {
            const uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            const uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], x = h[7];
        for (int i = 0; i < 64; i++) {
            const uint32_t t1 = x + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + k[i] + w[i];
            const uint32_t t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
            x = g, g = f, f = e, e = d + t1, d = c, c = b, b = a, a = t1 + t2;
        }
        h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e, h[5] += f, h[6] += g, h[7] += x;
    }
    void update(const void* data, size_t size)
    {
        const uint8_t* p = (const uint8_t*)data;
        len += size;
        while (size) {
            const size_t t = std::min(size, sizeof buf - n);
            std::memcpy(buf + n, p, t);
            n += t, p += t, size -= t;
            if (n == sizeof buf) block(buf), n = 0;
        }
    }
    std::string hex()
    {
        const uint64_t bits = len * 8;
        const uint8_t one = 0x80, zero = 0;
        update(&one, 1);
        while (n != 56) update(&zero, 1);
        uint8_t l[8];
        for (int i = 0; i < 8; i++) l[i] = (uint8_t)(bits >> (56 - 8 * i));
        update(l, 8);
        std::string o;
        char b[4];
        for (uint32_t v : h)
            for (int i = 24; i >= 0; i -= 8) {
                std::snprintf(b, sizeof b, "%02x", (v >> i) & 0xFF);
                o += b;
            }
        return o;
    }
};

std::string file_sha256(const std::string& path)
{
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return "";
    Sha256 s;
    uint8_t b[1 << 16];
    size_t got;
    while ((got = std::fread(b, 1, sizeof b, f)) > 0) s.update(b, got);
    const bool bad = std::ferror(f) != 0;
    std::fclose(f);
    return bad ? "" : "sha256:" + s.hex();
}

/* As the devjobs gate: the SHA-256 of the records' sorted "sha256:<hex>" lines. */
std::string records_sha256(const std::vector<std::string>& files)
{
    std::vector<std::string> lines;
    for (const std::string& f : files) {
        const std::string d = file_sha256(f);
        lines.push_back(d.empty() ? "unreadable:" + f : d);
    }
    std::sort(lines.begin(), lines.end());
    Sha256 s;
    for (const std::string& l : lines) {
        s.update(l.data(), l.size());
        s.update("\n", 1);
    }
    return "sha256:" + s.hex();
}

bool is_dir(const std::string& p)
{
    struct stat st;
    return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

void collect(const std::string& arg, std::vector<std::string>& out)
{
    if (!is_dir(arg)) {
        out.push_back(arg);
        return;
    }
    std::vector<std::string> v;
    if (DIR* d = opendir(arg.c_str())) {
        while (dirent* e = readdir(d)) {
            const std::string n = e->d_name;
            if (n.size() > 5 && n.compare(n.size() - 5, 5, ".pkjr") == 0) v.push_back(arg + "/" + n);
        }
        closedir(d);
    }
    std::sort(v.begin(), v.end());
    out.insert(out.end(), v.begin(), v.end());
}

std::string json_str(const std::string& s)
{
    std::string o = "\"";
    for (char c : s) {
        if (c == '"' || c == '\\') o += '\\';
        if ((unsigned char)c >= 0x20) o += c;
    }
    return o + "\"";
}

const char* platform()
{
#if defined(__linux__) && defined(__x86_64__)
    return "linux-x86_64";
#elif defined(_WIN32)
    return "windows (unverified: no Windows run of the behaviour check yet)";
#else
    return "other (unverified)";
#endif
}

struct Args {
    std::string unit, table, body = "twin", control, poison = "seed:0", result_dir;
    int deadline = 10; /* seconds a worker may spend on one record */
    std::vector<std::string> files;
};

int usage()
{
    std::fprintf(stderr, "usage: bc_harness gate fn:0x%%08X REC... --table ROWS --body twin|lifted|noop "
                         "[--control flip|noop|lifted|poison|repeat] [--poison 00|ff|seed:N] [--deadline S] [--result-dir DIR]\n");
    return 2;
}

bool parse(int argc, char** argv, Args& a)
{
    if (argc < 4) return false;
    a.unit = argv[2];
    for (int i = 3; i < argc; i++) {
        const std::string s = argv[i];
        auto val = [&](std::string& dst) {
            if (i + 1 >= argc) return false;
            dst = argv[++i];
            return true;
        };
        if (s == "--table") {
            if (!val(a.table)) return false;
        } else if (s == "--body") {
            if (!val(a.body)) return false;
        } else if (s == "--control") {
            if (!val(a.control)) return false;
        } else if (s == "--poison") {
            if (!val(a.poison)) return false;
        } else if (s == "--result-dir") {
            if (!val(a.result_dir)) return false;
        } else if (s == "--deadline") {
            std::string d;
            if (!val(d)) return false;
            char* end = nullptr;
            const long v = std::strtol(d.c_str(), &end, 10);
            if (d.empty() || *end || v < 1 || v > 3600) return false;
            a.deadline = (int)v;
        } else if (s.compare(0, 2, "--") == 0) {
            return false;
        } else {
            collect(s, a.files);
        }
    }
    if (a.control == "lifted") a.body = "lifted";
    if (a.control == "noop") a.body = "noop";
    Poison p;
    return !a.table.empty() && (a.body == "twin" || a.body == "lifted" || a.body == "noop") &&
           (a.control.empty() || a.control == "flip" || a.control == "noop" || a.control == "lifted" || a.control == "poison" ||
            a.control == "repeat") &&
           Poison::parse(a.poison, p);
}

/* ---- the worker: one process, a batch of records ---- */

bool g_flip = false; /* the flip control: compare again against flipped copies of each record */

struct One {
    std::vector<Finding> found;
    std::vector<uint8_t> ctx;
    std::vector<std::pair<std::string, std::string>> out;
    bool ran = false;
};

std::string line_of(const Finding* f)
{
    if (!f) return "EXACT";
    return f->verdict + " " + f->check + " " + f->text;
}

void run_one(const FnRecord& rec, const Row& row, const Table& t, Arena& arena, const Poison& p, Body body, One& o)
{
    Run r;
    r.rec = &rec;
    r.row = &row;
    r.table = &t;
    r.arena = &arena;
    r.poison = p;
    r.body = body;
    r.unit = rec.addr;
    std::string err;
    o = One();
    uint32_t inside = 0;
    if (out_mem_in_stack(rec, row, inside)) {
        char m[128];
        std::snprintf(m, sizeof m, "out.mem lists 0x%08X, inside the stack window the compare skips", inside);
        o.found.push_back(Finding{"ERROR", "bcheck.record", "stack", "", "", m});
        return;
    }
    if (!run_record(r, o.ctx, err)) {
        o.found.push_back(Finding{"ERROR", "bcheck.arena", "commit", "", "", err});
        return;
    }
    o.ran = true;
    o.found = r.found;
    if (!r.stopped) compare(r, rec, o.ctx.data(), o.found);
    o.out = outcome(r, o.ctx.data(), o.found);
    /* the flip control reruns the compare against flipped copies of the record */
    if (!g_flip) return;
    const Finding* v = verdict_of(o.found);
    if (v && v->verdict != "TOLERANT") {
        o.found.insert(o.found.begin(), Finding{"ERROR", "bcheck.control.flip", "base", "", "", "the base run is not EXACT: " + line_of(v)});
        return;
    }
    size_t n = 0;
    for (const FlipLoc& loc : flip_locations(rec, row)) {
        FnRecord flipped = rec;
        apply_flip(flipped, loc);
        std::vector<Finding> f;
        compare(r, flipped, o.ctx.data(), f);
        bool named = false;
        for (const Finding& x : f) named |= x.where == loc.name && x.verdict != "TOLERANT";
        n++;
        if (!named) {
            o.found.insert(o.found.begin(), Finding{"DIFF", "bcheck.control.flip", loc.name, "", "",
                                                    "a flip at " + loc.name + " was not detected there (" + std::to_string(n) + " flips tried)"});
            return;
        }
    }
    o.found.insert(o.found.begin(), Finding{"FLIPS", "", "", "", "", std::to_string(n)});
}

/* The worker's channel to the gate (fd 3): one line per call, control characters in the text made '?'. */
FILE* g_chan = nullptr;
void chan(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
void chan(const char* fmt, ...)
{
    char b[4096];
    va_list ap;
    va_start(ap, fmt);
    int k = std::vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    if (k < 0) return;
    size_t n = std::min((size_t)k, sizeof b - 2);
    for (size_t i = 0; i < n; i++)
        if ((unsigned char)b[i] < 0x20 || b[i] == 0x7F) b[i] = '?';
    b[n] = '\n';
    std::fwrite(b, 1, n + 1, g_chan);
    std::fflush(g_chan);
}

int worker(const Args& a)
{
    g_chan = fdopen(3, "w");
    if (!g_chan) return 1;
    fault_net_install(3);
    Table t;
    std::string err;
    if (!read_table(a.table, t, err)) {
        chan("X - ERROR bcheck.table %s", err.c_str());
        return 1;
    }
    Arena arena;
    if (!arena.reserve()) {
        chan("X - ERROR bcheck.arena cannot reserve the window");
        return 1;
    }
    Poison poison;
    Poison::parse(a.poison, poison);
    g_flip = a.control == "flip";
    for (size_t i = 0; i < a.files.size(); i++) {
        const std::string& path = a.files[i];
        chan("S %zu", i);
        FnRecord rec;
        if (!read_fn_record(path, rec, err)) {
            chan("R %zu ERROR bcheck.record %s", i, err.c_str());
            continue;
        }
        rec.path = std::to_string(i); /* the fault net's label: the record's place in this worker's list */
        char want[16];
        std::snprintf(want, sizeof want, "fn:0x%08X", rec.addr);
        if (rec.unit != a.unit) {
            chan("R %zu ERROR bcheck.record record is for unit %s", i, rec.unit.c_str());
            continue;
        }
        const Row* row = t.row(rec.addr);
        const FnEntry* e = fn_by_addr(rec.addr);
        if (!row || !e) {
            chan("R %zu ERROR bcheck.table %s has no row or no function in the harness", i, want);
            continue;
        }
        Body body = a.body == "twin" ? e->twin : a.body == "lifted" ? e->lifted : pkbc_noop_body;
        if (!body) {
            chan("R %zu ERROR bcheck.table %s has no %s body in the harness", i, want, a.body.c_str());
            continue;
        }
        One o;
        if (a.control == "poison" || a.control == "repeat") {
            std::vector<Poison> ps;
            if (a.control == "poison") {
                for (const char* x : {"00", "ff", "seed:1"}) {
                    Poison q;
                    Poison::parse(x, q);
                    ps.push_back(q);
                }
            } else {
                ps = {poison, poison};
            }
            std::vector<One> runs(ps.size());
            for (size_t k = 0; k < ps.size(); k++) run_one(rec, *row, t, arena, ps[k], body, runs[k]);
            std::string bad;
            for (size_t k = 1; k < runs.size() && bad.empty(); k++) {
                const auto &x = runs[0].out, &y = runs[k].out;
                for (size_t m = 0; m < std::max(x.size(), y.size()); m++) {
                    const std::string kx = m < x.size() ? x[m].first + "=" + x[m].second : "(none)";
                    const std::string ky = m < y.size() ? y[m].first + "=" + y[m].second : "(none)";
                    if (kx != ky) {
                        bad = (a.control == "poison" ? "outputs differ between poison " + ps[0].name() + " and " + ps[k].name()
                                                     : std::string("outputs differ between two runs in one worker")) +
                              ": " + kx + " / " + ky;
                        break;
                    }
                }
            }
            const char* check = a.control == "poison" ? "bcheck.poison" : "bcheck.repeat";
            if (bad.empty())
                chan("C %zu OK %s", i, line_of(verdict_of(runs[0].found)).c_str());
            else
                chan("C %zu FAIL %s %s", i, check, bad.c_str());
            continue;
        }
        run_one(rec, *row, t, arena, poison, body, o);
        const Finding* v = verdict_of(o.found);
        if (a.control.empty()) {
            chan("R %zu %s", i, line_of(v).c_str());
            for (const Finding& f : o.found)
                if (&f != v) chan("L %zu %s %s %s", i, f.verdict.c_str(), f.check.c_str(), f.text.c_str());
            for (const Finding& f : o.found)
                chan("J %zu %s|%s|%s|%s", i, f.check.c_str(), f.where.c_str(), f.lifted.c_str(), f.native.c_str());
        } else if (a.control == "flip") {
            if (v && v->verdict == "FLIPS")
                chan("C %zu OK flips=%s", i, v->text.c_str());
            else
                chan("C %zu FAIL bcheck.control.flip %s", i, v ? v->text.c_str() : "no flips");
        } else if (a.control == "lifted") {
            if (!v)
                chan("C %zu OK EXACT", i);
            else
                chan("C %zu FAIL bcheck.control.lifted %s", i, line_of(v).c_str());
        } else if (a.control == "noop" && rec.trivial) {
            /* meta.trivial is a claim: the do-nothing body must match the record */
            if (!v)
                chan("C %zu TRIVIAL", i);
            else
                chan("C %zu FAIL bcheck.control.noop meta.trivial is set but the do-nothing body gives %s", i, line_of(v).c_str());
        } else if (a.control == "noop") {
            if (v && v->verdict == "DIFF")
                chan("C %zu OK %s", i, line_of(v).c_str());
            else
                chan("C %zu FAIL bcheck.control.noop the do-nothing body gives %s", i, line_of(v).c_str());
        }
    }
    return 0;
}

/* ---- the gate: workers, counts, the result ---- */

struct Tally {
    int records = 0, exact = 0, diff = 0, error = 0, tolerant = 0, trivial = 0, ok = 0, failed = 0;
    std::string first;           /* check of the first failure */
    std::string first_line;      /* its line */
    std::vector<std::string> jl; /* first_differences entries */
};

int write_result(const Args& a, const Row* row, const Tally& t, bool pass, const std::string& verdict, const std::string& lifter_pin,
                 const std::string& fpmode)
{
    const std::string build = file_sha256("/proc/self/exe");
    std::string file;
    for (char c : a.unit) file += (std::isalnum((unsigned char)c) || c == '.' || c == '-' || c == '_') ? c : '_';
    if (!a.control.empty()) file += "." + a.control;
    const std::string path = a.result_dir + "/" + file + ".json", tmp = path + ".tmp";
    char utc[32] = "";
    const std::time_t now = std::time(nullptr);
    std::tm tm{};
    if (gmtime_r(&now, &tm)) std::strftime(utc, sizeof utc, "%Y-%m-%dT%H:%M:%SZ", &tm);
    std::string tol = "[";
    std::string rowj = "null";
    if (row) {
        for (const Tol& x : row->tol)
            tol += std::string(tol.size() > 1 ? ", " : "") + "{\"where\": " + json_str(x.where) + ", \"as\": " + json_str(x.f32 ? "f32" : "f64") +
                   ", \"ulps\": " + std::to_string(x.ulps) + "}";
        char b[32];
        std::snprintf(b, sizeof b, "0x%08X", row->addr);
        rowj = std::string("{\"addr\": \"") + b + "\", \"class\": \"" + class_name(row->cls) + "\", \"exit\": \"" + exit_name(row->exit) + "\"}";
    }
    tol += "]";
    std::string fd = "[";
    for (size_t i = 0; i < t.jl.size() && i < 20; i++) {
        std::vector<std::string> p;
        size_t at = 0;
        for (int k = 0; k < 4; k++) {
            const size_t e = t.jl[i].find('|', at);
            p.push_back(t.jl[i].substr(at, e - at));
            at = e + 1;
        }
        p.push_back(t.jl[i].substr(at));
        fd += std::string(i ? ", " : "") + "{\"record\": " + json_str(p[4]) + ", \"check\": " + json_str(p[0]) + ", \"where\": " + json_str(p[1]) +
              ", \"lifted\": " + json_str(p[2]) + ", \"native\": " + json_str(p[3]) + "}";
    }
    fd += "]";
    /* a new file only: never through a link, never over a file left behind */
    const int ofd = open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
    FILE* f = ofd >= 0 ? fdopen(ofd, "wb") : nullptr;
    if (ofd >= 0 && !f) close(ofd);
    int rc = f ? 0 : -1;
    if (f) {
        std::fprintf(f,
                     "{\"schema\": \"loom.behaviour-check/1\", \"unit\": %s, \"body\": %s, \"control\": %s, \"pass\": %s, \"verdict\": %s, "
                     "\"records\": %d, \"exact\": %d, \"diff\": %d, \"error\": %d, \"tolerant\": %d, \"trivial\": %d, "
                     "\"detected\": %s, \"refused\": 0, \"refused_by_cause\": {}, \"utc\": \"%s\", \"build\": %s, "
                     "\"records_digest\": \"%s\", \"table_digest\": %s, \"row\": %s, \"lifter_pin\": %s, \"native_sha256\": %s, "
                     "\"switches\": %s, \"fpmode\": %s, \"platform\": %s, \"tolerances\": %s, \"label_coverage\": null, "
                     "\"first_differences\": %s}\n",
                     json_str(a.unit).c_str(), json_str(a.body).c_str(), a.control.empty() ? "null" : json_str(a.control).c_str(), pass ? "true" : "false",
                     json_str(verdict).c_str(), t.records, a.control.empty() ? t.exact : t.ok, a.control.empty() ? t.diff : t.failed,
                     t.error, t.tolerant, t.trivial,
                     a.control == "flip" || a.control == "noop" ? std::to_string(t.ok).c_str() : "null", utc,
                     build.empty() ? "null" : json_str(build).c_str(), records_sha256(a.files).c_str(), json_str(file_sha256(a.table)).c_str(),
                     rowj.c_str(), json_str(lifter_pin).c_str(), json_str(pkbc_native_sha256).c_str(), json_str(pkbc_lift_switches).c_str(),
                     json_str(fpmode).c_str(), json_str(platform()).c_str(), tol.c_str(), fd.c_str());
        if (std::ferror(f)) rc = -1;
        if (std::fclose(f) != 0) rc = -1;
        if (rc == 0 && std::rename(tmp.c_str(), path.c_str()) != 0) rc = -1;
        if (rc != 0) std::remove(tmp.c_str());
    }
    if (rc != 0)
        std::printf("CHECK %s FAIL cannot write the result to %s (a new %s, not a link or a file left behind)\n", a.unit.c_str(),
                    path.c_str(), tmp.c_str());
    return rc;
}

/* A record path as the gate prints it: one word (bytes up to space, DEL and '%' as %XX). */
std::string shown(const std::string& p)
{
    std::string o;
    char b[4];
    for (unsigned char c : p) {
        if (c <= 0x20 || c == 0x7F || c == '%') {
            std::snprintf(b, sizeof b, "%%%02X", c);
            o += b;
        } else {
            o += (char)c;
        }
    }
    return o;
}

/* One verdict: R (a twin or record line) or C (a control line), with the words after the record. */
void count_verdict(char type, const std::string& rest, const std::string& path, const Args& a, Tally& t)
{
    const size_t sp = rest.find(' ');
    const std::string v = rest.substr(0, sp);
    std::string check;
    if (sp != std::string::npos) {
        const size_t e = rest.find(' ', sp + 1);
        check = rest.substr(sp + 1, e == std::string::npos ? std::string::npos : e - sp - 1);
    }
    const std::string line = std::string(1, type) + " " + shown(path) + " " + rest;
    std::printf("%s\n", line.c_str());
    auto fail = [&](const std::string& c) {
        if (t.first.empty()) {
            t.first = c;
            t.first_line = line;
        }
    };
    if (type == 'R') {
        t.records++;
        if (v == "EXACT") t.exact++;
        else if (v == "TOLERANT") t.tolerant++;
        else if (v == "ERROR") t.error++, fail(check);
        else t.diff++, fail(check);
        if (!a.control.empty() && v != "EXACT") t.failed++;
    } else {
        if (v == "TRIVIAL") {
            t.trivial++;
            return;
        }
        t.records++;
        if (v == "OK") t.ok++;
        else t.failed++, fail(check);
    }
}

double now_s()
{
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
}

/* The limits a worker runs under (Linux): no core files, a CPU budget, and an address-space cap except under ASan,
 * whose shadow memory needs the whole space. It also dies with the gate. A Windows build would put each worker in a
 * job object with kill-on-close and the same limits (unverified: the gate is Linux x86-64 only). */
void worker_limits(pid_t gate, int deadline, size_t records)
{
#if defined(__linux__)
    prctl(PR_SET_PDEATHSIG, SIGKILL);
    if (getppid() != gate) _exit(1);
#endif
    rlimit core{0, 0};
    setrlimit(RLIMIT_CORE, &core);
    const rlim_t c = (rlim_t)worker_cpu_seconds(deadline, records);
    rlimit cpu{c, c + 10};
    setrlimit(RLIMIT_CPU, &cpu);
#if !PKBC_ASAN
    rlimit as{4ull << 30, 4ull << 30};
    setrlimit(RLIMIT_AS, &as);
#endif
}

/* Run the records in workers. A worker reports over its own channel (fd 3), never its stdout, one line at a time,
 * keyed by the record's place in its list: S i (record i starts), R i ... or C i ... (its one verdict), L i and J i
 * (its findings), X - ... (a table defect). Its stdout and stderr go to the gate's stderr. Every record gets exactly
 * one verdict: a worker that ends or stalls inside a record gets one here (bcheck.worker, bcheck.deadline), and the
 * next worker starts at the first record that has none. */
void spawn_all(const Args& a, Tally& t)
{
    const size_t n = a.files.size();
    std::vector<char> has(n, 0);
    size_t next = 0;
    auto give = [&](size_t g, const std::string& rest) {
        if (has[g]) return;
        has[g] = 1;
        count_verdict('R', rest, a.files[g], a, t);
    };
    while (next < n) {
        int fd[2];
        if (pipe2(fd, O_CLOEXEC)) {
            for (size_t g = next; g < n; g++) give(g, "ERROR bcheck.worker cannot start a worker");
            break;
        }
        std::vector<std::string> args = {"bc_harness", "worker", a.unit, "--table", a.table, "--body", a.body, "--poison", a.poison};
        if (!a.control.empty()) args.insert(args.end(), {"--control", a.control});
        for (size_t i = next; i < n; i++) args.push_back(a.files[i]);
        std::vector<char*> av;
        for (std::string& s : args) av.push_back(&s[0]);
        av.push_back(nullptr);
        std::fflush(stdout);
        const pid_t gate = getpid();
        const pid_t pid = fork();
        if (pid == 0) {
            worker_limits(gate, a.deadline, n - next);
            if (dup2(2, 1) < 0 || (fd[1] == 3 ? fcntl(3, F_SETFD, 0) : dup2(fd[1], 3)) < 0) _exit(126); /* fd 3 stays open across exec */
            char* envp[] = {nullptr};
            execve("/proc/self/exe", av.data(), envp);
            _exit(127);
        }
        close(fd[1]);
        if (pid < 0) {
            close(fd[0]);
            for (size_t g = next; g < n; g++) give(g, "ERROR bcheck.worker cannot start a worker");
            break;
        }
        std::string buf;
        bool open = false, killed = false, eof = false;
        size_t cur = next;   /* the record that starts next, or the open one */
        size_t last = n;     /* the record of the last verdict, for its L and J lines */
        double since = now_s();
        /* Stop the worker; the open record, or else the next one, gets `why` as its verdict. */
        auto stop_worker = [&](const std::string& why) {
            if (!killed) kill(pid, SIGKILL);
            killed = true;
            if (!why.empty() && cur < n) give(cur, why);
            open = false;
        };
        auto take = [&](const std::string& l) {
            /* TYPE INDEX REST */
            const size_t s1 = l.find(' ');
            const std::string type = l.substr(0, s1);
            const size_t s2 = s1 == std::string::npos ? std::string::npos : l.find(' ', s1 + 1);
            const std::string idx = s1 == std::string::npos ? "" : l.substr(s1 + 1, s2 == std::string::npos ? std::string::npos : s2 - s1 - 1);
            const std::string rest = s2 == std::string::npos ? "" : l.substr(s2 + 1);
            if (type == "X") { /* a defect of the whole run: every record left gets it */
                for (size_t g = next; g < n; g++) give(g, rest.empty() ? "ERROR bcheck.table the worker refused the table" : rest);
                open = false;
                stop_worker("");
                return;
            }
            char* end = nullptr;
            const unsigned long long i = std::strtoull(idx.c_str(), &end, 10);
            const bool num = !idx.empty() && end && *end == 0 && idx.size() < 12;
            const size_t g = num ? next + (size_t)i : n;
            auto bad = [&](const char* what) { stop_worker(std::string("ERROR bcheck.worker the worker's channel broke: ") + what); };
            if (!num || g >= n) return bad("a line names no record of the list");
            if (type == "S") {
                if (open || g != cur || has[g]) return bad("a record started out of order");
                open = true;
                since = now_s();
            } else if (type == "R" || type == "C") {
                if (!open || g != cur || rest.empty()) return bad("a verdict for a record that is not open");
                has[g] = 1;
                count_verdict(type[0], rest, a.files[g], a, t);
                open = false;
                last = g;
                cur = g + 1;
                since = now_s();
            } else if (type == "L") {
                if (g != last) return bad("a finding line for another record than the last verdict");
                std::printf("L %s %s\n", shown(a.files[g]).c_str(), rest.c_str());
            } else if (type == "J") {
                if (g != last) return bad("a finding line for another record than the last verdict");
                t.jl.push_back(rest + "|" + a.files[g]);
            } else {
                return bad("an unknown line");
            }
        };
        while (!eof) {
            const double left = a.deadline - (now_s() - since);
            if (left <= 0) {
                char m[160];
                std::snprintf(m, sizeof m, "ERROR bcheck.deadline the record ran past %d s; its worker was stopped", a.deadline);
                stop_worker(m); /* the open record, or the next one when the worker stalled before its start line */
                break;
            }
            pollfd p{fd[0], POLLIN, 0};
            const int pr = poll(&p, 1, (int)(left * 1000) + 1);
            if (pr < 0 && errno == EINTR) continue;
            if (pr <= 0) continue;
            char b[4096];
            const ssize_t got = read(fd[0], b, sizeof b);
            if (got < 0 && errno == EINTR) continue;
            if (got <= 0) {
                eof = true;
                break;
            }
            buf.append(b, (size_t)got);
            size_t e;
            while (!killed && (e = buf.find('\n')) != std::string::npos) {
                std::string l = buf.substr(0, e);
                buf.erase(0, e + 1);
                if (!l.empty() && l.back() == '\r') l.pop_back();
                take(l);
            }
            if (killed) break;
            if (buf.size() > (1u << 16)) {
                stop_worker("ERROR bcheck.worker the worker's channel broke: a line longer than 64 KiB");
                break;
            }
        }
        close(fd[0]);
        /* Reap the worker. A channel that closed with a record open ends the worker now (it may loop on with fd 3
         * closed); otherwise it gets the deadline to exit before it is killed. */
        const bool cut = open && !killed; /* the channel closed inside a record */
        if (cut) kill(pid, SIGKILL), killed = true;
        int st = 0;
        const double reap_from = now_s();
        for (;;) {
            const pid_t w = waitpid(pid, &st, killed ? 0 : WNOHANG);
            if (w == pid || (w < 0 && errno != EINTR)) break;
            if (w == 0 && now_s() - reap_from > a.deadline) kill(pid, SIGKILL), killed = true;
            else if (w == 0) usleep(10000);
        }
        if (cut && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL) { /* still running when its channel closed */
            give(cur, "ERROR bcheck.worker the worker closed its channel inside the record; it was stopped");
            open = false;
        }
        if (open) {
            char m[160];
            if (WIFSIGNALED(st))
                std::snprintf(m, sizeof m, "ERROR bcheck.worker the worker ended by signal %d inside the record", WTERMSIG(st));
            else
                std::snprintf(m, sizeof m, "ERROR bcheck.worker the worker exited %d inside the record", WEXITSTATUS(st));
            give(cur, m);
        }
        size_t first = next;
        while (first < n && has[first]) first++;
        if (first == next && first < n) { /* no progress: the worker ended before its first record */
            char m[160];
            std::snprintf(m, sizeof m, "ERROR bcheck.worker the worker ended before the record (status 0x%X)", (unsigned)st);
            give(first, m);
            first++;
        }
        next = first;
    }
}

} // namespace

int gate_main(int argc, char** argv)
{
    Args a;
    if (argc < 2 || (std::strcmp(argv[1], "gate") && std::strcmp(argv[1], "worker"))) return usage();
    if (!parse(argc, argv, a)) return usage();
    if (!std::strcmp(argv[1], "worker")) return worker(a);
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    if (!a.result_dir.empty() && a.body != "twin" && a.control.empty()) {
        std::printf("FAIL bcheck.usage --result-dir writes a twin's result or a control's: --body %s needs a --control\n", a.body.c_str());
        return 2;
    }
    Table tab;
    std::string err;
    Tally t;
    const Row* row = nullptr;
    unsigned addr = 0;
    char tail = 0;
    std::string lifter_pin, fpmode = "nearest";
    auto finish = [&](bool pass, const std::string& verdict) {
        if (!pass && !t.first.empty())
            std::printf("FAIL %s %s records=%d\n", a.control.empty() ? "bcheck.gate" : t.first.c_str(), a.unit.c_str(), t.records);
        if (!a.result_dir.empty() && write_result(a, row, t, pass, verdict, lifter_pin, fpmode)) return 1;
        return pass ? 0 : 1;
    };
    if (a.unit.size() != 13 || std::sscanf(a.unit.c_str(), "fn:0x%8X%c", &addr, &tail) != 1) return usage();
    if (!read_table(a.table, tab, err)) {
        std::printf("FAIL bcheck.table %s\nCHECK %s FAIL records=0 first=bcheck.table\n", err.c_str(), a.unit.c_str());
        t.first = "bcheck.table";
        return finish(false, "FAIL");
    }
    row = tab.row(addr);
    if (!row) {
        std::printf("FAIL bcheck.table no row for %s\nCHECK %s FAIL records=0 first=bcheck.table\n", a.unit.c_str(), a.unit.c_str());
        return finish(false, "FAIL");
    }
    if (a.body == "twin" && row->native != pkbc_native_sha256) {
        std::printf("FAIL bcheck.drift %s row native=%s linked=%s\nCHECK %s FAIL records=0 first=bcheck.drift\n", a.unit.c_str(),
                    row->native.c_str(), pkbc_native_sha256, a.unit.c_str());
        return finish(false, "FAIL");
    }
    /* the record set's lifter pin and float mode, for the result (every record must agree on the float mode) */
    for (const std::string& f : a.files) {
        FnRecord rec;
        if (!read_fn_record(f, rec, err)) continue;
        if (lifter_pin.empty() && rec.capture.count("lifter_pin")) lifter_pin = rec.capture["lifter_pin"];
        if (&f == &a.files[0]) fpmode = rec.fpmode;
        else if (rec.fpmode != fpmode) fpmode = "mixed";
    }
    if (fpmode == "mixed") {
        std::printf("FAIL bcheck.record the records do not share one fpmode\nCHECK %s FAIL records=0 first=bcheck.record\n", a.unit.c_str());
        return finish(false, "FAIL");
    }
    spawn_all(a, t);
    if (t.records + t.trivial != (int)a.files.size()) { /* one verdict per record file, or the run counts nothing */
        std::printf("FAIL bcheck.gate %d verdicts for %zu record files\n", t.records + t.trivial, a.files.size());
        t.error++;
        if (t.first.empty()) t.first = "bcheck.gate";
    }
    if (a.control.empty()) {
        const int n = t.exact + t.diff + t.error + t.tolerant;
        const bool pass = n > 0 && t.diff == 0 && t.error == 0;
        const std::string verdict = !pass ? "FAIL" : t.tolerant ? "PASS-TOLERANT" : "PASS";
        if (!pass && t.first.empty()) t.first = "bcheck.gate";
        std::printf("CHECK %s %s records=%d exact=%d diff=%d error=%d tolerant=%d trivial=%d%s%s\n", a.unit.c_str(), verdict.c_str(), n, t.exact,
                    t.diff, t.error, t.tolerant, t.trivial, pass ? "" : " first=", pass ? "" : t.first.c_str());
        return finish(pass, verdict);
    }
    const bool pass = t.records > 0 && t.failed == 0 && t.error == 0;
    if (!pass && t.first.empty()) t.first = "bcheck.control." + a.control;
    std::printf("CHECK %s %s control=%s records=%d ok=%d failed=%d trivial=%d%s%s\n", a.unit.c_str(), pass ? "PASS" : "FAIL", a.control.c_str(),
                t.records, t.ok, t.failed + t.error, t.trivial, pass ? "" : " first=", pass ? "" : t.first.c_str());
    return finish(pass, pass ? "PASS" : "FAIL");
}

} // namespace pkbc
