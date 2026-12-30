/* addons/port_kit/native/devjobs/pk_bench.cpp  (developer-only: never in player builds)
 *
 * The job bench (pk_bench.h): times registered whole-job bodies over their recorded inputs and holds each job's median
 * against a baseline run under the port's own bar. */
#include "pk_bench.h"

#include "../spu_rt/pk_spu_float.h"
#include "../spurs/pk_job_registry.h"
#include "pk_gate.h"
#include "pk_jrec.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <map>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

namespace pkdev {

namespace {

/* ---- a small JSON reader, for baselines and bars files ---------------------------------------------------------- */
struct Json {
    enum Type { Null, Bool, Num, Str, Arr, Obj } type = Null;
    bool b = false;
    double num = 0;
    bool integer = false; /* a number written without fraction or exponent */
    unsigned long long u = 0;
    std::string str;
    std::vector<Json> arr;
    std::vector<std::pair<std::string, Json>> obj;

    const Json* get(const char* key) const
    {
        if (type != Obj) return nullptr;
        for (const auto& kv : obj)
            if (kv.first == key) return &kv.second;
        return nullptr;
    }
};

class JsonReader {
  public:
    explicit JsonReader(const std::string& text) : t_(text) {}
    bool parse(Json& out, std::string& err)
    {
        if (!value(out, 0) || (ws(), i_ != t_.size())) {
            err = "not valid JSON near byte " + std::to_string(i_);
            return false;
        }
        return true;
    }

  private:
    void ws()
    {
        while (i_ < t_.size() && (t_[i_] == ' ' || t_[i_] == '\t' || t_[i_] == '\n' || t_[i_] == '\r')) i_++;
    }
    bool lit(const char* w)
    {
        const size_t n = std::strlen(w);
        if (t_.compare(i_, n, w) != 0) return false;
        i_ += n;
        return true;
    }
    bool string(std::string& s)
    {
        if (i_ >= t_.size() || t_[i_] != '"') return false;
        i_++;
        while (i_ < t_.size() && t_[i_] != '"') {
            const unsigned char c = (unsigned char)t_[i_++];
            if (c < 0x20) return false;
            if (c != '\\') {
                s += (char)c;
                continue;
            }
            if (i_ >= t_.size()) return false;
            const char e = t_[i_++];
            switch (e) {
            case '"': s += '"'; break;
            case '\\': s += '\\'; break;
            case '/': s += '/'; break;
            case 'b': s += '\b'; break;
            case 'f': s += '\f'; break;
            case 'n': s += '\n'; break;
            case 'r': s += '\r'; break;
            case 't': s += '\t'; break;
            case 'u': {
                if (i_ + 4 > t_.size()) return false;
                unsigned v = 0;
                for (int k = 0; k < 4; k++) {
                    const char h = t_[i_++];
                    v <<= 4;
                    if (h >= '0' && h <= '9') v |= (unsigned)(h - '0');
                    else if (h >= 'a' && h <= 'f') v |= (unsigned)(h - 'a' + 10);
                    else if (h >= 'A' && h <= 'F') v |= (unsigned)(h - 'A' + 10);
                    else return false;
                }
                if (v < 0x80) s += (char)v;
                else if (v < 0x800) s += (char)(0xC0 | v >> 6), s += (char)(0x80 | (v & 0x3F));
                else s += (char)(0xE0 | v >> 12), s += (char)(0x80 | (v >> 6 & 0x3F)), s += (char)(0x80 | (v & 0x3F));
                break;
            }
            default: return false;
            }
        }
        if (i_ >= t_.size()) return false;
        i_++;
        return true;
    }
    bool number(Json& v)
    {
        const size_t s = i_;
        if (i_ < t_.size() && t_[i_] == '-') i_++;
        const size_t digits = i_;
        while (i_ < t_.size() && t_[i_] >= '0' && t_[i_] <= '9') i_++;
        if (i_ == digits) return false;
        bool integer = true;
        if (i_ < t_.size() && t_[i_] == '.') {
            integer = false;
            i_++;
            const size_t f = i_;
            while (i_ < t_.size() && t_[i_] >= '0' && t_[i_] <= '9') i_++;
            if (i_ == f) return false;
        }
        if (i_ < t_.size() && (t_[i_] == 'e' || t_[i_] == 'E')) {
            integer = false;
            i_++;
            if (i_ < t_.size() && (t_[i_] == '+' || t_[i_] == '-')) i_++;
            const size_t x = i_;
            while (i_ < t_.size() && t_[i_] >= '0' && t_[i_] <= '9') i_++;
            if (i_ == x) return false;
        }
        const std::string tok = t_.substr(s, i_ - s);
        v.type = Json::Num;
        v.num = std::strtod(tok.c_str(), nullptr);
        v.integer = integer && tok[0] != '-';
        if (v.integer) v.u = std::strtoull(tok.c_str(), nullptr, 10);
        return true;
    }
    bool value(Json& v, int depth)
    {
        if (depth > 32) return false;
        ws();
        if (i_ >= t_.size()) return false;
        const char c = t_[i_];
        if (c == '{') {
            v.type = Json::Obj;
            i_++;
            ws();
            if (i_ < t_.size() && t_[i_] == '}') return i_++, true;
            for (;;) {
                ws();
                std::string k;
                if (!string(k)) return false;
                ws();
                if (i_ >= t_.size() || t_[i_++] != ':') return false;
                Json e;
                if (!value(e, depth + 1)) return false;
                v.obj.emplace_back(std::move(k), std::move(e));
                ws();
                if (i_ >= t_.size()) return false;
                if (t_[i_] == ',') { i_++; continue; }
                if (t_[i_] == '}') return i_++, true;
                return false;
            }
        }
        if (c == '[') {
            v.type = Json::Arr;
            i_++;
            ws();
            if (i_ < t_.size() && t_[i_] == ']') return i_++, true;
            for (;;) {
                Json e;
                if (!value(e, depth + 1)) return false;
                v.arr.push_back(std::move(e));
                ws();
                if (i_ >= t_.size()) return false;
                if (t_[i_] == ',') { i_++; continue; }
                if (t_[i_] == ']') return i_++, true;
                return false;
            }
        }
        if (c == '"') return v.type = Json::Str, string(v.str);
        if (lit("true")) return v.type = Json::Bool, v.b = true, true;
        if (lit("false")) return v.type = Json::Bool, v.b = false, true;
        if (lit("null")) return v.type = Json::Null, true;
        return number(v);
    }

    const std::string& t_;
    size_t i_ = 0;
};

bool read_json_file(const std::string& path, Json& out, std::string& err)
{
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) {
        err = "cannot be read";
        return false;
    }
    std::string text;
    char b[1 << 14];
    size_t got;
    while ((got = std::fread(b, 1, sizeof b, f)) > 0) text.append(b, got);
    const bool bad = std::ferror(f) != 0;
    std::fclose(f);
    if (bad) {
        err = "cannot be read";
        return false;
    }
    return JsonReader(text).parse(out, err);
}

std::string json_str(const std::string& s)
{
    std::string o = "\"";
    for (char ch : s) {
        const unsigned char c = (unsigned char)ch;
        if (c == '"' || c == '\\') o += '\\', o += ch;
        else if (c < 0x20) {
            char u[8];
            std::snprintf(u, sizeof u, "\\u%04x", c);
            o += u;
        } else o += ch;
    }
    return o + "\"";
}

std::string key_text(uint32_t key)
{
    char b[16];
    std::snprintf(b, sizeof b, "%02x:%06x", key >> 24, key & 0xFFFFFFu);
    return b;
}

/* "tt:llllll" (hex), or a whole number in C notation (12, 0x1000003). */
bool parse_key(const std::string& s, uint32_t& key)
{
    if (s.size() == 9 && s[2] == ':') {
        uint32_t v = 0;
        for (size_t i = 0; i < 9; i++) {
            if (i == 2) continue;
            const char h = s[i];
            v <<= 4;
            if (h >= '0' && h <= '9') v |= (uint32_t)(h - '0');
            else if (h >= 'a' && h <= 'f') v |= (uint32_t)(h - 'a' + 10);
            else if (h >= 'A' && h <= 'F') v |= (uint32_t)(h - 'A' + 10);
            else return false;
        }
        key = v;
        return true;
    }
    if (s.empty() || s[0] == '-' || s[0] == '+' || s[0] == ' ') return false;
    char* end = nullptr;
    const unsigned long long v = std::strtoull(s.c_str(), &end, 0);
    if (!end || *end || v > 0xFFFFFFFFull) return false;
    key = (uint32_t)v;
    return true;
}

bool parse_count(const char* s, long lo, long hi, long& out)
{
    char* end = nullptr;
    const long v = std::strtol(s, &end, 10);
    if (!*s || !end || *end || v < lo || v > hi) return false;
    out = v;
    return true;
}

bool parse_bar(const Json* j, double& out)
{
    if (!j || j->type != Json::Num || !std::isfinite(j->num) || j->num <= 0) return false;
    out = j->num;
    return true;
}

std::string fmt_ratio(double r, const char* f)
{
    char b[40];
    std::snprintf(b, sizeof b, f, r);
    return b;
}

uint64_t steady_now(void*)
{
    return (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

/* UTC "YYYY-MM-DDTHH:MM:SSZ" from the system clock, by the civil-from-days arithmetic: std::chrono only, with no
 * platform time calls, so the same code builds with clang and clang-cl. */
std::string utc_now()
{
    const long long s =
        (long long)std::chrono::duration_cast<std::chrono::seconds>(std::chrono::system_clock::now().time_since_epoch()).count();
    long long z = s >= 0 ? s / 86400 : (s - 86399) / 86400;
    const long long sod = s - z * 86400;
    z += 719468;
    const long long era = (z >= 0 ? z : z - 146096) / 146097;
    const unsigned doe = (unsigned)(z - era * 146097);
    const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const unsigned mp = (5 * doy + 2) / 153;
    const unsigned d = doy - (153 * mp + 2) / 5 + 1;
    const unsigned m = mp < 10 ? mp + 3 : mp - 9;
    const long long y = (long long)yoe + era * 400 + (m <= 2);
    char b[40];
    std::snprintf(b, sizeof b, "%04lld-%02u-%02uT%02lld:%02lld:%02lldZ", y, m, d, sod / 3600, sod / 60 % 60, sod % 60);
    return b;
}

/* ---- flat guest memory for the timed calls ---------------------------------------------------------------------- */
/* The timed calls run over this, not over MemIo: MemIo keeps every write as a map entry per byte, which costs far
 * more than most bodies and would hide them. FlatIo lays the record's in.mem and out.mem ranges out once, as sorted
 * segments of one contiguous buffer; reset() copies the recorded bytes back before each call, outside the timed
 * span, and get, put and the CAS forms are a bounds check and a copy. A body is proven exact on MemIo first; FlatIo
 * only times it, and a call that leaves the laid-out memory or returns another status is not timed. */
class FlatIo {
  public:
    explicit FlatIo(const Record& rec)
    {
        std::vector<std::pair<uint64_t, uint64_t>> r; /* [ea, end) */
        for (const Blob& b : rec.blobs)
            if ((b.name == "in.mem" || b.name == "out.mem") && !b.data.empty() && b.ea + b.data.size() > b.ea)
                r.emplace_back(b.ea, b.ea + b.data.size());
        std::sort(r.begin(), r.end());
        size_t off = 0;
        for (const auto& x : r) {
            if (!segs_.empty() && x.first <= segs_.back().end) {
                if (x.second > segs_.back().end) off += (size_t)(x.second - segs_.back().end), segs_.back().end = x.second;
                continue;
            }
            segs_.push_back(Seg{x.first, x.second, off});
            off += (size_t)(x.second - x.first);
        }
        image_.assign(off ? off : 1, 0);
        /* the recorded inputs, the first in.mem blob winning where they overlap (as MemIo reads them) */
        const std::vector<const Blob*> in = rec.all("in.mem");
        for (size_t i = in.size(); i-- > 0;)
            if (!in[i]->data.empty())
                if (uint8_t* p = at(in[i]->ea, (uint32_t)in[i]->data.size(), image_))
                    std::memcpy(p, in[i]->data.data(), in[i]->data.size());
        mem_ = image_;
        if (const Blob* dec = rec.find("in.dec"))
            for (size_t i = 0; i + 4 <= dec->data.size(); i += 4) {
                const uint8_t* q = dec->data.data() + i;
                dec_.push_back((uint32_t)q[0] | (uint32_t)q[1] << 8 | (uint32_t)q[2] << 16 | (uint32_t)q[3] << 24);
            }
        io_.user = this;
        io_.get = s_get;
        io_.put = s_put;
        io_.atomic_cas_be32 = s_cas;
        io_.event_flag_set = s_event;
        io_.submit = nullptr;
        io_.log = s_log;
        io_.atomic_cas_be64 = s_cas64;
        io_.dec_read = rec.find("in.dec") ? s_dec_read : nullptr;
        io_.dec_write = rec.find("in.dec") ? s_dec_write : nullptr;
    }
    FlatIo(const FlatIo&) = delete;
    FlatIo& operator=(const FlatIo&) = delete;
    /* outside the timed span: the recorded bytes back, the decrementer rewound */
    void reset()
    {
        std::memcpy(mem_.data(), image_.data(), image_.size());
        dec_n_ = 0;
        faults_ = 0;
    }
    const pk_job_io* io() const { return &io_; }
    int faults() const { return faults_; }

  private:
    struct Seg {
        uint64_t ea, end;
        size_t off;
    };
    uint8_t* at(uint64_t ea, uint32_t size, std::vector<uint8_t>& buf)
    {
        auto it = std::upper_bound(segs_.begin(), segs_.end(), ea, [](uint64_t e, const Seg& g) { return e < g.ea; });
        if (it == segs_.begin()) return nullptr;
        --it;
        if (ea >= it->end || size > it->end - ea) return nullptr;
        return buf.data() + it->off + (size_t)(ea - it->ea);
    }
    uint8_t* mem(uint64_t ea, uint32_t size)
    {
        uint8_t* p = at(ea, size, mem_);
        if (!p) faults_++;
        return p;
    }
    static int s_get(void* u, void* dst, uint64_t ea, uint32_t size)
    {
        if (!size) return 0;
        const uint8_t* p = ((FlatIo*)u)->mem(ea, size);
        if (!p) return 1;
        std::memcpy(dst, p, size);
        return 0;
    }
    static int s_put(void* u, uint64_t ea, const void* src, uint32_t size)
    {
        if (!size) return 0;
        uint8_t* p = ((FlatIo*)u)->mem(ea, size);
        if (!p) return 1;
        std::memcpy(p, src, size);
        return 0;
    }
    static int s_cas(void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old)
    {
        uint8_t* p = ((FlatIo*)u)->mem(ea, 4);
        if (!p) return 1;
        const uint32_t cur = (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
        *old = cur;
        if (cur == expect)
            for (int i = 0; i < 4; i++) p[i] = (uint8_t)(desired >> (24 - 8 * i));
        return 0;
    }
    static int s_cas64(void* u, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old)
    {
        uint8_t* p = ((FlatIo*)u)->mem(ea, 8);
        if (!p) return 1;
        uint64_t cur = 0;
        for (int i = 0; i < 8; i++) cur = cur << 8 | p[i];
        *old = cur;
        if (cur == expect)
            for (int i = 0; i < 8; i++) p[i] = (uint8_t)(desired >> (56 - 8 * i));
        return 0;
    }
    static int s_event(void*, uint64_t, uint16_t) { return 0; }
    static void s_log(void*, const char*) {}
    static int s_dec_read(void* u, uint32_t* v)
    {
        FlatIo* f = (FlatIo*)u;
        if (f->dec_n_ >= f->dec_.size()) return 1;
        *v = f->dec_[f->dec_n_++];
        return 0;
    }
    static int s_dec_write(void*, uint32_t) { return 0; }

    std::vector<Seg> segs_;
    std::vector<uint8_t> image_, mem_;
    std::vector<uint32_t> dec_;
    size_t dec_n_ = 0;
    int faults_ = 0;
    pk_job_io io_{};
};

struct JobRun {
    uint32_t key = 0;
    const pk_job_desc* desc = nullptr;
    std::vector<Record> records;
    std::vector<std::string> files; /* the records' paths, for the job's records digest */
    std::string digest;
    int exact = 0, diff = 0, error = 0;
    std::vector<uint64_t> samples; /* sorted after timing */
    bool timed = false;
    bool have_base = false;
    uint64_t base_median = 0;
    bool have_bar = false;
    double bar = 0;
    bool have_ratio = false;
    double ratio = 0;
    bool pass = false;
    std::string reason;
    uint64_t min() const { return samples.front(); }
    uint64_t median() const { return samples[(samples.size() - 1) / 2]; }
    uint64_t p95() const { return samples[(95 * samples.size() + 99) / 100 - 1]; }
};

int usage(const char* msg = nullptr)
{
    if (msg) std::fprintf(stderr, "devjobs bench: %s\n", msg);
    std::fprintf(stderr, "usage: devjobs bench <file.pkjr | dir>... [--job KEY]... [--warmup N] [--iterations N] [--name NAME]\n"
                         "                     [--baseline FILE.json] [--max-ratio R | --bars FILE.json] [--out FILE.json] [--quiet]\n");
    return 2;
}

} // namespace

const BenchClock& steady_bench_clock()
{
    static const BenchClock c = {"std::chrono::steady_clock", steady_now, nullptr};
    return c;
}

int bench_main(int argc, char** argv, const BenchClock* clock)
{
    if (!clock) clock = &steady_bench_clock();
    std::vector<std::string> files;
    std::vector<uint32_t> select;
    long warmup = 3, iterations = 20;
    std::string name = "bench", baseline_path, bars_path, out_path;
    bool quiet = false, have_max = false, any_arg = false;
    double max_ratio = 0;
    for (int i = 2; i < argc; i++) {
        const std::string a = argv[i];
        const bool has_value = i + 1 < argc;
        if (a == "--job" && has_value) {
            uint32_t k = 0;
            if (!parse_key(argv[++i], k)) return usage(("bad job key " + std::string(argv[i])).c_str());
            select.push_back(k);
        } else if (a == "--warmup" && has_value) {
            if (!parse_count(argv[++i], 0, 1000000, warmup)) return usage("--warmup takes 0 to 1000000");
        } else if (a == "--iterations" && has_value) {
            if (!parse_count(argv[++i], 1, 1000000, iterations)) return usage("--iterations takes 1 to 1000000");
        } else if (a == "--name" && has_value) {
            name = argv[++i];
        } else if (a == "--baseline" && has_value) {
            baseline_path = argv[++i];
        } else if (a == "--max-ratio" && has_value) {
            Json j;
            std::string e;
            if (!JsonReader(argv[++i]).parse(j, e) || !parse_bar(&j, max_ratio))
                return usage("--max-ratio takes a number above 0");
            have_max = true;
        } else if (a == "--bars" && has_value) {
            bars_path = argv[++i];
        } else if (a == "--out" && has_value) {
            out_path = argv[++i];
        } else if (a == "--quiet") {
            quiet = true;
        } else if (a.compare(0, 2, "--") == 0) {
            return usage(("unknown or incomplete option " + a).c_str());
        } else {
            any_arg = true;
            collect_records(a, files);
        }
    }
    if (!any_arg) return usage("no record files or folders named");
    if (have_max && !bars_path.empty()) return usage("give --max-ratio or --bars, not both");
    if ((have_max || !bars_path.empty()) && baseline_path.empty()) return usage("a bar needs a --baseline to compare with");

    /* the baseline: an earlier run of the same clock */
    struct BaseJob {
        bool timed;
        uint64_t median;
        std::string digest;
    };
    std::map<uint32_t, BaseJob> base;
    std::string base_name;
    if (!baseline_path.empty()) {
        Json j;
        std::string e;
        if (!read_json_file(baseline_path, j, e)) return usage(("baseline " + baseline_path + ": " + e).c_str());
        const Json* schema = j.get("schema");
        const Json* bclock = j.get("clock");
        const Json* jobs = j.get("jobs");
        const Json* bname = j.get("name");
        if (!schema || schema->type != Json::Str || schema->str != "loom.job-bench/1" || !bclock ||
            bclock->type != Json::Str || !jobs || jobs->type != Json::Arr || !bname || bname->type != Json::Str)
            return usage(("baseline " + baseline_path + ": not a loom.job-bench/1 result").c_str());
        if (bclock->str != clock->name)
            return usage(("the baseline " + baseline_path + " was timed with another clock (" + bclock->str +
                          "; this run: " + clock->name + ")")
                             .c_str());
        for (const Json& r : jobs->arr) {
            const Json* k = r.get("key");
            const Json* m = r.get("median_ns");
            const Json* dg = r.get("records_digest");
            uint32_t key = 0;
            if (!k || k->type != Json::Str || !parse_key(k->str, key) || !m || (m->type != Json::Null && !(m->type == Json::Num && m->integer)) ||
                !dg || dg->type != Json::Str)
                return usage(("baseline " + baseline_path + ": a job without a key, a whole median_ns or a records_digest").c_str());
            base[key] = BaseJob{m->type == Json::Num, m->type == Json::Num ? (uint64_t)m->u : 0, dg->str};
        }
        base_name = bname->str;
    }

    /* the port's bars */
    bool have_default = have_max;
    double default_bar = max_ratio;
    std::map<uint32_t, double> bars;
    if (!bars_path.empty()) {
        Json j;
        std::string e;
        if (!read_json_file(bars_path, j, e)) return usage(("bars " + bars_path + ": " + e).c_str());
        const Json* schema = j.get("schema");
        if (!schema || schema->type != Json::Str || schema->str != "loom.job-bench-bars/1")
            return usage(("bars " + bars_path + ": not a loom.job-bench-bars/1 file").c_str());
        for (const auto& kv : j.obj)
            if (kv.first != "schema" && kv.first != "default" && kv.first != "jobs")
                return usage(("bars " + bars_path + ": unknown field " + kv.first).c_str());
        const Json* d = j.get("default");
        if (d && d->type != Json::Null) {
            if (!parse_bar(d, default_bar)) return usage(("bars " + bars_path + ": default is not a number above 0").c_str());
            have_default = true;
        }
        const Json* jobs = j.get("jobs");
        if (jobs && jobs->type != Json::Obj) return usage(("bars " + bars_path + ": jobs is not an object").c_str());
        if (jobs)
            for (const auto& kv : jobs->obj) {
                uint32_t key = 0;
                double v;
                if (!parse_key(kv.first, key) || !parse_bar(&kv.second, v))
                    return usage(("bars " + bars_path + ": bad entry " + kv.first + " (a key tt:llllll and a number above 0)").c_str());
                bars[key] = v;
            }
    }

    /* read and select the records */
    std::map<uint32_t, JobRun> runs;
    for (uint32_t k : select) runs[k].key = k;
    int unreadable = 0, skipped = 0, selected = 0;
    for (const std::string& f : files) {
        Record rec;
        std::string err;
        if (!read_record(f, rec, &err)) {
            std::printf("R %s ERROR %s\n", f.c_str(), err.c_str());
            unreadable++;
            continue;
        }
        uint32_t key = 0;
        const bool is_job = rec.unit.compare(0, 4, "job:") == 0 && parse_key(rec.unit.substr(4), key);
        if (!is_job || (!select.empty() && !runs.count(key))) {
            skipped++;
            continue;
        }
        JobRun& r = runs[key];
        r.key = key;
        r.files.push_back(f);
        r.records.push_back(std::move(rec));
        selected++;
    }
    /* a job the bars file names is benched (and fails without records), unless --job left it out */
    if (select.empty())
        for (const auto& kv : bars) runs[kv.first].key = kv.first;
    /* each job's records digest; a baseline timed on another record set for a job is refused */
    for (auto& kv : runs) kv.second.digest = sha256_records(kv.second.files);
    for (const auto& kv : runs) {
        auto b = base.find(kv.first);
        if (b != base.end() && b->second.digest != kv.second.digest)
            return usage(("the baseline " + baseline_path + " timed " + key_text(kv.first) + " on another record set (" +
                          b->second.digest + "; this run: " + kv.second.digest + ")")
                             .c_str());
    }

    const bool fpenv = pk_spu_fpenv_ok() != 0;
    long long calls = 0;
    int failed = 0;
    std::string first_reason;
    if (fpenv) {
        for (auto& kv : runs) {
            JobRun& r = kv.second;
            r.desc = pk_jobs_find(r.key);
            /* 1. every record once, compared */
            for (const Record& rec : r.records) {
                std::string err;
                Actual act;
                JobCall c;
                if (prepare_job_call(r.key, rec, c, err) == 0 &&
                    finish_job_call(c, (uint32_t)pk_jobs_run(r.key, &c.args, c.mem.io()), act, err) == 0) {
                    const std::string d = compare(rec, act);
                    if (d.empty()) {
                        r.exact++;
                        if (!quiet) std::printf("R %s EXACT\n", rec.path.c_str());
                    } else {
                        r.diff++;
                        std::printf("R %s DIFF %s\n", rec.path.c_str(), d.c_str());
                    }
                } else {
                    r.error++;
                    std::printf("R %s ERROR %s\n", rec.path.c_str(), err.c_str());
                }
            }
            if (r.records.empty()) r.reason = "no records";
            else if (!r.desc) r.reason = "no native body registered";
            else if (r.exact != (int)r.records.size())
                r.reason = "not exact (diff=" + std::to_string(r.diff) + " error=" + std::to_string(r.error) + " of " +
                           std::to_string(r.records.size()) + "): not timed";
            if (!r.reason.empty()) continue;
            /* 2. warm-up and timed calls over flat memory (FlatIo), reset outside the timed span */
            r.samples.reserve(r.records.size() * (size_t)iterations);
            for (const Record& rec : r.records) {
                std::string err;
                JobCall c; /* params, consts and scratch; its MemIo is not used here */
                if (prepare_job_call(r.key, rec, c, err) != 0) {
                    r.reason = "cannot set up a timed call: " + err;
                    break;
                }
                FlatIo flat(rec);
                const Blob* sb = rec.find("out.status");
                const bool have_status = sb && sb->data.size() == 4;
                const uint32_t want = have_status ? (uint32_t)sb->data[0] << 24 | (uint32_t)sb->data[1] << 16 |
                                                        (uint32_t)sb->data[2] << 8 | sb->data[3]
                                                  : 0;
                for (long n = 0; n < warmup + iterations; n++) {
                    flat.reset();
                    std::fill(c.scratch.begin(), c.scratch.end(), (uint8_t)0);
                    const uint64_t t0 = clock->now_ns(clock->user);
                    const uint32_t st = (uint32_t)pk_jobs_run(r.key, &c.args, flat.io());
                    const uint64_t t1 = clock->now_ns(clock->user);
                    if (flat.faults()) {
                        r.reason = "a timed call left the record's memory: not timed";
                        break;
                    }
                    if (have_status && st != want) {
                        r.reason = "a timed call returned status " + std::to_string(st) + ", the record " +
                                   std::to_string(want) + ": not timed";
                        break;
                    }
                    if (n >= warmup) r.samples.push_back(t1 - t0);
                }
                if (!r.reason.empty()) break;
            }
            if (!r.reason.empty()) r.samples.clear();
            std::sort(r.samples.begin(), r.samples.end());
            r.timed = !r.samples.empty();
            calls += (long long)r.samples.size();
        }
    }
    /* 3. ratios and bars */
    for (auto& kv : runs) {
        JobRun& r = kv.second;
        auto b = base.find(r.key);
        if (b != base.end() && b->second.timed) {
            r.have_base = true;
            r.base_median = b->second.median;
        }
        if (r.timed && r.have_base && r.base_median > 0) {
            r.have_ratio = true;
            r.ratio = (double)r.median() / (double)r.base_median;
        }
        auto e = bars.find(r.key);
        if (e != bars.end()) r.have_bar = true, r.bar = e->second;
        else if (have_default) r.have_bar = true, r.bar = default_bar;
        if (r.reason.empty() && !fpenv) r.reason = "not run";
        if (r.reason.empty() && r.have_bar) {
            if (!r.have_ratio) r.reason = "no baseline for this job to hold to the bar";
            else if (!(r.ratio <= r.bar))
                r.reason = "ratio " + fmt_ratio(r.ratio, "%.3f") + " over the bar " + fmt_ratio(r.bar, "%.3f");
        }
        r.pass = r.reason.empty();
        if (!r.pass) {
            failed++;
            if (first_reason.empty()) first_reason = key_text(r.key) + ": " + r.reason;
        }
        std::string line = "B " + key_text(r.key) + " " + (r.desc ? r.desc->name : "-") + " records=" +
                           std::to_string(r.records.size()) + " calls=" + std::to_string(r.samples.size());
        if (r.timed)
            line += " min_ns=" + std::to_string(r.min()) + " median_ns=" + std::to_string(r.median()) +
                    " p95_ns=" + std::to_string(r.p95());
        else
            line += " min_ns=- median_ns=- p95_ns=-";
        if (r.have_base) line += " baseline_ns=" + std::to_string(r.base_median);
        if (r.have_ratio) line += " ratio=" + fmt_ratio(r.ratio, "%.3f");
        if (r.have_bar) line += " bar=" + fmt_ratio(r.bar, "%.3f");
        line += r.pass ? " PASS" : " FAIL " + r.reason;
        std::printf("%s\n", line.c_str());
    }

    /* the verdict */
    std::string why;
    if (!fpenv) why = "the thread's float environment is not round-to-nearest without FTZ/DAZ";
    else if (files.empty()) why = "no records: nothing timed";
    else if (unreadable) why = std::to_string(unreadable) + " record file(s) unreadable";
    else if (selected == 0) why = "empty selection: no record of a selected job";
    else if (runs.empty()) why = "no jobs";
    else why = first_reason;
    const bool pass = why.empty();
    std::string verdict = std::string(pass ? "BENCH PASS" : "BENCH FAIL") + " jobs=" + std::to_string(runs.size());
    if (!pass) verdict += " failed=" + std::to_string(failed);
    verdict += " calls=" + std::to_string(calls) + " clock=" + clock->name;
    if (!pass) verdict += " (" + why + ")";

    if (!out_path.empty()) {
        const std::string build = sha256_file("/proc/self/exe");
        const std::string utc = utc_now();
        std::string j = "{\"schema\": \"loom.job-bench/1\", \"name\": " + json_str(name) + ", \"clock\": " +
                        json_str(clock->name) + ", \"warmup\": " + std::to_string(warmup) +
                        ", \"iterations\": " + std::to_string(iterations) + ", \"build\": " +
                        (build.empty() ? "null" : json_str(build)) + ", \"records_digest\": " +
                        json_str(sha256_records(files)) + ", \"baseline\": " +
                        (baseline_path.empty() ? "null" : json_str(base_name)) + ", \"bars\": " +
                        (have_max ? "\"max-ratio\"" : bars_path.empty() ? "null" : "\"file\"") +
                        ", \"records\": " + std::to_string(selected) + ", \"skipped\": " + std::to_string(skipped) +
                        ", \"unreadable\": " + std::to_string(unreadable) + ", \"jobs\": [";
        bool first = true;
        for (const auto& kv : runs) {
            const JobRun& r = kv.second;
            auto num = [](bool have, uint64_t v) { return have ? std::to_string(v) : std::string("null"); };
            j += std::string(first ? "\n  " : ",\n  ") + "{\"key\": " + json_str(key_text(r.key)) + ", \"name\": " +
                 (r.desc ? json_str(r.desc->name) : "null") + ", \"records\": " + std::to_string(r.records.size()) +
                 ", \"records_digest\": " + json_str(r.digest) + ", \"exact\": " + std::to_string(r.exact) + ", \"diff\": " + std::to_string(r.diff) +
                 ", \"error\": " + std::to_string(r.error) + ", \"calls\": " + std::to_string(r.samples.size()) +
                 ", \"min_ns\": " + num(r.timed, r.timed ? r.min() : 0) +
                 ", \"median_ns\": " + num(r.timed, r.timed ? r.median() : 0) +
                 ", \"p95_ns\": " + num(r.timed, r.timed ? r.p95() : 0) +
                 ", \"baseline_median_ns\": " + num(r.have_base, r.base_median) +
                 ", \"ratio\": " + (r.have_ratio ? fmt_ratio(r.ratio, "%.17g") : "null") +
                 ", \"max_ratio\": " + (r.have_bar ? fmt_ratio(r.bar, "%.17g") : "null") +
                 ", \"pass\": " + (r.pass ? "true" : "false") +
                 ", \"reason\": " + (r.pass ? "null" : json_str(r.reason)) + "}";
            first = false;
        }
        j += std::string(runs.empty() ? "" : "\n") + "], \"pass\": " + (pass ? "true" : "false") +
             ", \"verdict\": " + json_str(verdict) + ", \"utc\": " + json_str(utc) + "}\n";
        const std::string tmp = out_path + ".tmp";
        FILE* f = std::fopen(tmp.c_str(), "wb");
        int rc = f ? 0 : -1;
        if (f) {
            if (std::fwrite(j.data(), 1, j.size(), f) != j.size()) rc = -1;
            if (std::fclose(f) != 0) rc = -1;
            std::error_code ec;
            if (rc == 0) std::filesystem::rename(tmp, out_path, ec); /* replaces an older file (std::rename may not) */
            if (ec) rc = -1;
            if (rc != 0) std::remove(tmp.c_str());
        }
        if (rc != 0) {
            if (!pass) std::printf("%s\n", verdict.c_str()); /* never a BENCH PASS line for a run that fails */
            std::printf("BENCH FAIL: cannot write the result to %s\n", out_path.c_str());
            return 1;
        }
    }
    std::printf("%s\n", verdict.c_str());
    return pass ? 0 : 1;
}

} // namespace pkdev
