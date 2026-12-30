/* addons/port_kit/native/devjobs/pk_gate.cpp  (developer-only)
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT. */
#include "pk_gate.h"

#include "../spurs/pk_job_registry.h"
#include "../spu_rt/pk_be.h"
#include "../spu_rt/pk_spu_float.h"
#include "pk_memio.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <map>
#include <sys/stat.h>

namespace pkdev {

namespace {

std::vector<Adapter>& registry()
{
    static std::vector<Adapter> v;
    return v;
}

std::string hexbyte(int v)
{
    char b[8];
    std::snprintf(b, sizeof b, "%02x", v & 0xFF);
    return b;
}

/* the run's outputs in the record's vocabulary */
void job_outputs(const MemIo& mem, uint32_t status, Actual& act)
{
    uint8_t st[4];
    pk_put_be32(st, status);
    act.add("out.status", st, 4);
    std::vector<uint8_t> ev;
    for (const auto& e : mem.events()) {
        uint8_t q[10];
        pk_put_be64(q, e.first);
        pk_put_be16(q + 8, e.second);
        ev.insert(ev.end(), q, q + 10);
    }
    act.add("out.events", ev.data(), ev.size());
    for (const auto& s : mem.write_segments()) act.add("out.mem", s.second.data(), s.second.size(), s.first);
}

/* ---- the generic whole-job unit "job:<key>" ---- */
int run_job_unit(uint32_t key, const Record& rec, Mode mode, Actual& act, std::string& err)
{
    if (!rec.find("in.params")) {
        err = "record has no in.params";
        return 1;
    }
    if (mode == Mode::Noop) {
        const MemIo mem;
        job_outputs(mem, 0, act);
        return 0;
    }
    JobCall call;
    if (prepare_job_call(key, rec, call, err)) return 1;
    const uint32_t status = (uint32_t)pk_jobs_run(key, &call.args, call.mem.io());
    return finish_job_call(call, status, act, err);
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

int run_unit(const std::string& unit, const Record& rec, Mode mode, Actual& act, std::string& err)
{
    if (unit.compare(0, 4, "job:") == 0) {
        char* end = nullptr;
        const unsigned long k = std::strtoul(unit.c_str() + 4, &end, 0);
        if (!end || *end) {
            err = "bad job unit " + unit;
            return 1;
        }
        return run_job_unit((uint32_t)k, rec, mode, act, err);
    }
    const Adapter* a = find_adapter(unit);
    if (!a) {
        err = "no adapter for unit " + unit;
        return 1;
    }
    return a->fn(rec, mode, act, err);
}

/* flip one bit of the first non-empty reference output (position from the record path, so it is stable) */
bool flip_one(Record& r)
{
    size_t h = 1469598103u;
    for (char c : r.path) h = (h ^ (unsigned char)c) * 16777619u;
    for (Blob& b : r.blobs)
        if (b.name == "out.mem" && !b.data.empty()) {
            b.data[h % b.data.size()] ^= (uint8_t)(1u << (h >> 8) % 8);
            return true;
        }
    for (Blob& b : r.blobs)
        if (b.name.compare(0, 4, "out.") == 0 && !b.data.empty()) {
            b.data[h % b.data.size()] ^= (uint8_t)(1u << (h >> 8) % 8);
            return true;
        }
    return false;
}

/* SHA-256 (FIPS 180-4), for the identities a gate result carries: the executable that ran the job body and the
 * record set it ran on. */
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
            x = g;
            g = f;
            f = e;
            e = d + t1;
            d = c;
            c = b;
            b = a;
            a = t1 + t2;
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
        for (uint32_t v : h)
            for (int i = 24; i >= 0; i -= 8) o += hexbyte((int)(v >> i));
        return o;
    }
};

/* "sha256:<hex>" of a file's bytes, or "" when it cannot be read. */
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

/* The record set's identity: the SHA-256 of its files' own "sha256:<hex>" lines, sorted, each ending in a newline.
 * It depends on the records' bytes only (not their names, folders or order), so the plain run and both controls over
 * the same records agree, and any added, removed or changed record changes it. */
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

} // namespace

void collect_records(const std::string& arg, std::vector<std::string>& out) { collect(arg, out); }
std::string sha256_file(const std::string& path) { return file_sha256(path); }
std::string sha256_records(const std::vector<std::string>& files) { return records_sha256(files); }

void register_adapter(const Adapter& a) { registry().push_back(a); }

const Adapter* find_adapter(const std::string& unit)
{
    for (const Adapter& a : registry())
        if (unit == a.unit) return &a;
    return nullptr;
}

const std::vector<Adapter>& adapters() { return registry(); }

int prepare_job_call(uint32_t key, const Record& rec, JobCall& call, std::string& err)
{
    const Blob* params = rec.find("in.params");
    if (!params) {
        err = "record has no in.params";
        return 1;
    }
    const pk_job_desc* d = pk_jobs_find(key);
    if (!d) {
        char hex[16];
        std::snprintf(hex, sizeof hex, "%02x:%06x", key >> 24, key & 0xFFFFFFu);
        err = std::string("no native body registered for key ") + hex;
        return 1;
    }
    call.desc = d;
    for (const Blob* b : rec.all("in.mem")) call.mem.add_readable(b->ea, b->data.data(), b->data.size());
    if (const Blob* dec = rec.find("in.dec")) { /* the captured decrementer (stopgap bodies; see pk_memio.h) */
        const Blob* dw = rec.find("meta.dec_writes");
        if (dec->data.size() % 4 || (dw && dw->data.size() % 8)) {
            err = "in.dec or meta.dec_writes is not a whole number of u32 values";
            return 1;
        }
        auto le = [](const uint8_t* p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; };
        std::vector<uint32_t> reads;
        for (size_t i = 0; i < dec->data.size(); i += 4) reads.push_back(le(dec->data.data() + i));
        std::vector<std::pair<uint32_t, uint32_t>> writes;
        if (dw)
            for (size_t i = 0; i < dw->data.size(); i += 8) writes.emplace_back(le(dw->data.data() + i), le(dw->data.data() + i + 4));
        call.mem.set_decrementer(std::move(reads), std::move(writes));
    }
    call.scratch.assign(d->scratch_size ? d->scratch_size : 1, 0);
    const Blob* cb = rec.find("in.consts");
    if (cb) call.consts = pk_job_consts{cb->data.data(), (uint32_t)cb->data.size()};
    call.args = pk_job_args{};
    call.args.key = key;
    call.args.params = params->data.data();
    call.args.params_size = (uint32_t)params->data.size();
    call.args.consts = cb ? &call.consts : nullptr;
    call.args.scratch = call.scratch.data();
    call.args.scratch_size = (uint32_t)call.scratch.size();
    return 0;
}

int finish_job_call(const JobCall& call, uint32_t status, Actual& act, std::string& err)
{
    if (call.mem.misses()) {
        char m[96];
        std::snprintf(m, sizeof m, "read outside the recorded memory at 0x%llx", (unsigned long long)call.mem.first_miss());
        err = m;
        return 1;
    }
    const std::string dec = call.mem.decrementer_difference();
    if (!dec.empty()) {
        err = "decrementer: " + dec;
        return 1;
    }
    job_outputs(call.mem, status, act);
    return 0;
}

std::string compare(const Record& rec, const Actual& act)
{
    /* guest memory: every expected byte written with its value, nothing else written */
    std::map<uint64_t, uint8_t> want, got;
    for (const Blob* b : rec.all("out.mem"))
        for (size_t i = 0; i < b->data.size(); i++) want[b->ea + i] = b->data[i];
    for (const Blob& b : act.outs)
        if (b.name == "out.mem")
            for (size_t i = 0; i < b.data.size(); i++) got[b.ea + i] = b.data[i];
    for (const auto& kv : want) {
        auto g = got.find(kv.first);
        char m[128];
        if (g == got.end()) {
            std::snprintf(m, sizeof m, "out.mem: not written at 0x%llx (want %s)", (unsigned long long)kv.first,
                          hexbyte(kv.second).c_str());
            return m;
        }
        if (g->second != kv.second) {
            std::snprintf(m, sizeof m, "out.mem: at 0x%llx want %s got %s", (unsigned long long)kv.first,
                          hexbyte(kv.second).c_str(), hexbyte(g->second).c_str());
            return m;
        }
    }
    for (const auto& kv : got)
        if (!want.count(kv.first)) {
            char m[96];
            std::snprintf(m, sizeof m, "out.mem: extra write at 0x%llx", (unsigned long long)kv.first);
            return m;
        }
    /* named outputs: a missing blob equals an empty one */
    std::map<std::string, const Blob*> w, g;
    for (const Blob& b : rec.blobs)
        if (b.name.compare(0, 4, "out.") == 0 && b.name != "out.mem") w[b.name] = &b;
    for (const Blob& b : act.outs)
        if (b.name != "out.mem") g[b.name] = &b;
    static const std::vector<uint8_t> empty;
    std::map<std::string, int> names;
    for (const auto& kv : w) names[kv.first] = 1;
    for (const auto& kv : g) names[kv.first] = 1;
    for (const auto& kv : names) {
        const std::vector<uint8_t>& a = w.count(kv.first) ? w[kv.first]->data : empty;
        const std::vector<uint8_t>& b = g.count(kv.first) ? g[kv.first]->data : empty;
        if (a.size() != b.size()) return kv.first + ": size want " + std::to_string(a.size()) + " got " + std::to_string(b.size());
        for (size_t i = 0; i < a.size(); i++)
            if (a[i] != b[i])
                return kv.first + ": at +" + std::to_string(i) + " want " + hexbyte(a[i]) + " got " + hexbyte(b[i]);
    }
    return "";
}

/* One JSON result per gate or control run ("loom.gate-result/1"), for lift/spu/job_status.py: DIR/<unit>.json, or
 * DIR/<unit>.<control>.json, with the unit's characters outside [A-Za-z0-9._-] as '_'. Non-zero (and a message) when it
 * cannot be written: a result that was asked for and is missing must not look like a pass.
 * Two identities bind a plain run and its controls into one set (job_status.py counts a gate only when all three
 * match): "build", the SHA-256 of the executable the gate ran in, which holds the compiled job body (null when it
 * cannot be read: /proc/self/exe is Linux's), and "records_digest", the record set's identity (records_sha256). */
static int write_result(const std::string& dir, const std::string& unit, const std::string& control, bool pass,
                        int records, int exact, int diff, int error, int trivial, int detected,
                        const std::string& records_digest)
{
    const std::string build = file_sha256("/proc/self/exe");
    std::string file;
    for (char c : unit) file += (std::isalnum((unsigned char)c) || c == '.' || c == '-' || c == '_') ? c : '_';
    if (!control.empty()) file += "." + control;
    const std::string path = dir + "/" + file + ".json", tmp = path + ".tmp";
    char utc[32] = "";
    const std::time_t t = std::time(nullptr);
    std::tm tm{};
    if (gmtime_r(&t, &tm)) std::strftime(utc, sizeof utc, "%Y-%m-%dT%H:%M:%SZ", &tm);
    std::string key = "null";
    if (unit.compare(0, 4, "job:") == 0) {
        char* end = nullptr;
        const unsigned long k = std::strtoul(unit.c_str() + 4, &end, 0);
        if (end && !*end) {
            char b[24];
            std::snprintf(b, sizeof b, "\"%02lx:%06lx\"", (k >> 24) & 0xFFul, k & 0xFFFFFFul);
            key = b;
        }
    }
    std::string unit_json;
    for (char c : unit) {
        if (c == '"' || c == '\\') unit_json += '\\';
        if ((unsigned char)c >= 0x20) unit_json += c;
    }
    FILE* f = std::fopen(tmp.c_str(), "wb");
    int rc = f ? 0 : -1;
    if (f) {
        std::fprintf(f,
                     "{\"schema\": \"loom.gate-result/1\", \"unit\": \"%s\", \"key\": %s, \"control\": %s%s%s, "
                     "\"pass\": %s, \"records\": %d, \"exact\": %d, \"diff\": %d, \"error\": %d, \"trivial\": %d, "
                     "\"detected\": %d, \"build\": %s%s%s, \"records_digest\": \"%s\", \"utc\": \"%s\"}\n",
                     unit_json.c_str(), key.c_str(), control.empty() ? "" : "\"", control.empty() ? "null" : control.c_str(),
                     control.empty() ? "" : "\"", pass ? "true" : "false", records, exact, diff, error, trivial, detected,
                     build.empty() ? "" : "\"", build.empty() ? "null" : build.c_str(), build.empty() ? "" : "\"",
                     records_digest.c_str(), utc);
        if (std::ferror(f)) rc = -1;
        if (std::fclose(f) != 0) rc = -1;
        if (rc == 0 && std::rename(tmp.c_str(), path.c_str()) != 0) rc = -1;
        if (rc != 0) std::remove(tmp.c_str());
    }
    if (rc != 0) std::printf("GATE %s FAIL: cannot write the result to %s\n", unit.c_str(), path.c_str());
    return rc;
}

int gate_main(int argc, char** argv)
{
    if (argc >= 2 && !std::strcmp(argv[1], "list")) {
        std::printf("job:<key>  whole native bodies over recorded guest memory (registered keys:");
        for (size_t i = 0; i < pk_jobs_count(); i++)
            std::printf(" %u (%02x:%06x)=%s", pk_jobs_at(i)->key, pk_jobs_at(i)->key >> 24, pk_jobs_at(i)->key & 0xFFFFFFu,
                        pk_jobs_at(i)->name);
        std::printf(")\n");
        for (const Adapter& a : adapters()) std::printf("%s  %s\n", a.unit, a.about);
        return 0;
    }
    if (argc == 3 && !std::strcmp(argv[1], "manifest")) { /* the registry for lift/spu/job_status.py */
        if (pk_jobs_write_manifest(argv[2])) {
            std::fprintf(stderr, "devjobs: cannot write the job manifest to %s\n", argv[2]);
            return 1;
        }
        std::printf("MANIFEST jobs=%zu %s\n", pk_jobs_count(), argv[2]);
        return 0;
    }
    if (argc < 4 || std::strcmp(argv[1], "gate")) {
        std::fprintf(stderr, "usage: devjobs list | devjobs manifest <file.json> | devjobs gate <unit> <file.pkjr|dir>... "
                             "[--control flip|noop] [--quiet] [--result-dir DIR]\n");
        return 2;
    }
    if (!pk_spu_fpenv_ok()) {
        std::printf("GATE %s FAIL: the thread's float environment is not round-to-nearest without FTZ/DAZ\n", argv[2]);
        return 1;
    }
    const std::string unit = argv[2];
    std::string control, result_dir;
    bool quiet = false;
    std::vector<std::string> files;
    for (int i = 3; i < argc; i++) {
        if (!std::strcmp(argv[i], "--control") && i + 1 < argc)
            control = argv[++i];
        else if (!std::strcmp(argv[i], "--quiet"))
            quiet = true;
        else if (!std::strcmp(argv[i], "--result-dir") && i + 1 < argc)
            result_dir = argv[++i];
        else
            collect(argv[i], files);
    }
    if (!control.empty() && control != "flip" && control != "noop") {
        std::fprintf(stderr, "unknown control %s\n", control.c_str());
        return 2;
    }
    const std::string digest = result_dir.empty() ? std::string() : records_sha256(files);
    int exact = 0, diff = 0, error = 0, trivial = 0, detected = 0, considered = 0;
    for (const std::string& f : files) {
        Record rec;
        std::string err;
        if (!read_record(f, rec, &err)) {
            std::printf("R %s ERROR %s\n", f.c_str(), err.c_str());
            error++;
            continue;
        }
        if (rec.unit != unit) {
            std::printf("R %s ERROR record is for unit %s\n", f.c_str(), rec.unit.c_str());
            error++;
            continue;
        }
        if (control == "flip" && !flip_one(rec)) {
            std::printf("R %s ERROR no reference output to flip\n", f.c_str());
            error++;
            considered++;
            continue;
        }
        const bool is_trivial = rec.meta("trivial") == "1";
        if (control == "noop" && is_trivial) {
            trivial++;
            continue;
        }
        Actual act;
        if (run_unit(unit, rec, control == "noop" ? Mode::Noop : Mode::Normal, act, err)) {
            std::printf("R %s ERROR %s\n", f.c_str(), err.c_str());
            error++;
            if (!control.empty()) considered++;
            continue;
        }
        const std::string d = compare(rec, act);
        if (d.empty()) {
            exact++;
            if (!quiet || !control.empty()) std::printf("R %s EXACT\n", f.c_str());
        } else {
            diff++;
            if (!quiet || control.empty()) std::printf("R %s DIFF %s\n", f.c_str(), d.c_str());
        }
        if (!control.empty()) {
            considered++;
            if (!d.empty()) detected++;
        }
    }
    if (!control.empty()) {
        const bool pass = considered > 0 && detected == considered && error == 0;
        std::printf("CONTROL %s %s %s detected=%d/%d trivial=%d\n", control.c_str(), unit.c_str(), pass ? "PASS" : "FAIL",
                    detected, considered, trivial);
        if (!result_dir.empty() &&
            write_result(result_dir, unit, control, pass, considered, exact, diff, error, trivial, detected, digest))
            return 1;
        return pass ? 0 : 1;
    }
    const int n = exact + diff + error;
    const bool pass = n > 0 && diff == 0 && error == 0;
    if (!result_dir.empty() && write_result(result_dir, unit, control, pass, n, exact, diff, error, trivial, detected, digest))
        return 1;
    if (pass) {
        std::printf("GATE %s PASS records=%d\n", unit.c_str(), n);
        return 0;
    }
    std::printf("GATE %s FAIL records=%d exact=%d diff=%d error=%d%s\n", unit.c_str(), n, exact, diff, error,
                n == 0 ? " (no records: nothing proven)" : "");
    return 1;
}

} // namespace pkdev
