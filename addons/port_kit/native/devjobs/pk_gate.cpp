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

/* ---- the generic whole-job unit "job:<key>" ---- */
int run_job_unit(uint32_t key, const Record& rec, Mode mode, Actual& act, std::string& err)
{
    const Blob* params = rec.find("in.params");
    if (!params) {
        err = "record has no in.params";
        return 1;
    }
    uint32_t status = 0;
    MemIo mem;
    if (mode == Mode::Normal) {
        const pk_job_desc* d = pk_jobs_find(key);
        if (!d) {
            char hex[16];
            std::snprintf(hex, sizeof hex, "%02x:%06x", key >> 24, key & 0xFFFFFFu);
            err = std::string("no native body registered for key ") + hex;
            return 1;
        }
        for (const Blob* b : rec.all("in.mem")) mem.add_readable(b->ea, b->data.data(), b->data.size());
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
            mem.set_decrementer(std::move(reads), std::move(writes));
        }
        std::vector<uint8_t> scratch(d->scratch_size ? d->scratch_size : 1);
        pk_job_consts consts{nullptr, 0};
        const Blob* cb = rec.find("in.consts");
        if (cb) consts = pk_job_consts{cb->data.data(), (uint32_t)cb->data.size()};
        pk_job_args a;
        a.key = key;
        a.params = params->data.data();
        a.params_size = (uint32_t)params->data.size();
        a.consts = cb ? &consts : nullptr;
        a.scratch = scratch.data();
        a.scratch_size = (uint32_t)scratch.size();
        status = (uint32_t)pk_jobs_run(key, &a, mem.io());
        if (mem.misses()) {
            char m[96];
            std::snprintf(m, sizeof m, "read outside the recorded memory at 0x%llx", (unsigned long long)mem.first_miss());
            err = m;
            return 1;
        }
        const std::string dec = mem.decrementer_difference();
        if (!dec.empty()) {
            err = "decrementer: " + dec;
            return 1;
        }
    }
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
    return 0;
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

} // namespace

void register_adapter(const Adapter& a) { registry().push_back(a); }

const Adapter* find_adapter(const std::string& unit)
{
    for (const Adapter& a : registry())
        if (unit == a.unit) return &a;
    return nullptr;
}

const std::vector<Adapter>& adapters() { return registry(); }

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
 * cannot be written: a result that was asked for and is missing must not look like a pass. */
static int write_result(const std::string& dir, const std::string& unit, const std::string& control, bool pass,
                        int records, int exact, int diff, int error, int trivial, int detected)
{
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
                     "\"detected\": %d, \"utc\": \"%s\"}\n",
                     unit_json.c_str(), key.c_str(), control.empty() ? "" : "\"", control.empty() ? "null" : control.c_str(),
                     control.empty() ? "" : "\"", pass ? "true" : "false", records, exact, diff, error, trivial, detected, utc);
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
            write_result(result_dir, unit, control, pass, considered, exact, diff, error, trivial, detected))
            return 1;
        return pass ? 0 : 1;
    }
    const int n = exact + diff + error;
    const bool pass = n > 0 && diff == 0 && error == 0;
    if (!result_dir.empty() && write_result(result_dir, unit, control, pass, n, exact, diff, error, trivial, detected))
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
