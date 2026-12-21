/* addons/port_kit/native/spurs/pk_job_registry.cpp
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * Native job registry (see pk_job_registry.h) and the shared completion helpers of pk_job.h. A sorted fixed array:
 * registration takes a mutex and inserts in key order; after pk_jobs_freeze the array never changes, so lookups are a
 * lock-free binary search (the frozen flag is published with release/acquire ordering).
 *
 * The job profiler (pk_jobprof_*, off by default) keeps one slot of relaxed atomic counters per registry position,
 * valid once the registry is frozen (positions no longer move). A profiled call runs its body through a counting copy
 * of the io table; pk_jobprof_frame_end moves the slots' counts into a bounded frame history under its own mutex. */
#include "pk_job_registry.h"

#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <mutex>
#include <string>
#include <vector>

namespace {

const pk_job_desc* g_descs[PK_JOBS_MAX];
size_t g_n = 0;
std::mutex g_mu;
std::atomic<int> g_frozen{0};

size_t lower_bound_key(uint32_t key)
{
    size_t lo = 0, hi = g_n;
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2;
        if (g_descs[mid]->key < key)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

const pk_job_desc* find_unlocked(uint32_t key)
{
    const size_t i = lower_bound_key(key);
    return (i < g_n && g_descs[i]->key == key) ? g_descs[i] : nullptr;
}

int run_checked(const pk_job_desc* d, const pk_job_args* a, const pk_job_io* io)
{
    if (d->params_size && (a->params_size != d->params_size || !a->params)) {
        pk_job_logf(io, "%s: parameter block %u bytes, expected %u", d->name, a->params_size, d->params_size);
        return PK_JOB_EINVAL;
    }
    if (d->consts_size && (!a->consts || !a->consts->data || a->consts->size != d->consts_size)) {
        pk_job_logf(io, "%s: constant blob missing or not %u bytes", d->name, d->consts_size);
        return PK_JOB_EINVAL;
    }
    if (d->scratch_size && (!a->scratch || a->scratch_size < d->scratch_size)) {
        pk_job_logf(io, "%s: scratch %u bytes, needs %u", d->name, a->scratch_size, d->scratch_size);
        return PK_JOB_EINVAL;
    }
    return d->body(a, io);
}

// ---- The job profiler ----------------------------------------------------------------------------------------------

struct ProfSlot { // the open frame's counters for one registry position
    std::atomic<uint64_t> calls{0}, time_ns{0}, max_ns{0}, bytes_in{0}, bytes_out{0}, atomics{0}, wait_ns{0},
        errors{0};
};

struct ProfFrame {
    uint64_t number;
    std::vector<pk_jobprof_row> rows; // in key order
};

ProfSlot g_prof[PK_JOBS_MAX];
std::atomic<int> g_prof_on{0};
std::mutex g_prof_mu; // the history below
std::deque<ProfFrame> g_frames;
size_t g_max_frames = PK_JOBPROF_DEFAULT_FRAMES;
uint64_t g_next_frame = 1, g_dropped = 0;

uint64_t now_ns()
{
    return (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

void clear_slots()
{
    for (auto& s : g_prof)
        for (auto* c : {&s.calls, &s.time_ns, &s.max_ns, &s.bytes_in, &s.bytes_out, &s.atomics, &s.wait_ns, &s.errors})
            c->store(0, std::memory_order_relaxed);
}

// The body's io, counted: every member of the caller's table is forwarded, and a NULL member stays NULL (bodies test
// for submit and atomic_cas_be64).
struct CountingIo {
    const pk_job_io* inner;
    uint64_t in = 0, out = 0, atomics = 0;
};

int count_get(void* u, void* dst, uint64_t ea, uint32_t size)
{
    auto* c = (CountingIo*)u;
    const int r = c->inner->get(c->inner->user, dst, ea, size);
    if (!r) c->in += size;
    return r;
}
int count_put(void* u, uint64_t ea, const void* src, uint32_t size)
{
    auto* c = (CountingIo*)u;
    const int r = c->inner->put(c->inner->user, ea, src, size);
    if (!r) c->out += size;
    return r;
}
int count_cas32(void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old)
{
    auto* c = (CountingIo*)u;
    c->atomics++;
    return c->inner->atomic_cas_be32(c->inner->user, ea, expect, desired, old);
}
int count_cas64(void* u, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old)
{
    auto* c = (CountingIo*)u;
    c->atomics++;
    return c->inner->atomic_cas_be64(c->inner->user, ea, expect, desired, old);
}
int count_flag(void* u, uint64_t ea, uint16_t bits)
{
    auto* c = (CountingIo*)u;
    c->atomics++;
    return c->inner->event_flag_set(c->inner->user, ea, bits);
}
int count_submit(void* u, const struct pk_job_submit* s)
{
    auto* c = (CountingIo*)u;
    return c->inner->submit(c->inner->user, s);
}
void count_log(void* u, const char* msg)
{
    auto* c = (CountingIo*)u;
    c->inner->log(c->inner->user, msg);
}
// The test decrementer source (pk_job.h): forwarded with the caller's own user pointer and return code, so a profiled
// replay serves the same captured reads and writes as an unprofiled one, and a player build still sees the source and
// refuses it.
int count_dec_read(void* u, uint32_t* value)
{
    auto* c = (CountingIo*)u;
    return c->inner->dec_read(c->inner->user, value);
}
int count_dec_write(void* u, uint32_t value)
{
    auto* c = (CountingIo*)u;
    return c->inner->dec_write(c->inner->user, value);
}

int run_profiled(size_t slot, const pk_job_desc* d, const pk_job_args* a, const pk_job_io* io, uint64_t queued_ns)
{
    CountingIo c{io};
    pk_job_io w{};
    w.user = &c;
    w.get = io->get ? count_get : nullptr;
    w.put = io->put ? count_put : nullptr;
    w.atomic_cas_be32 = io->atomic_cas_be32 ? count_cas32 : nullptr;
    w.event_flag_set = io->event_flag_set ? count_flag : nullptr;
    w.submit = io->submit ? count_submit : nullptr;
    w.log = io->log ? count_log : nullptr;
    w.atomic_cas_be64 = io->atomic_cas_be64 ? count_cas64 : nullptr;
    w.dec_read = io->dec_read ? count_dec_read : nullptr;
    w.dec_write = io->dec_write ? count_dec_write : nullptr;
    const uint64_t t0 = now_ns();
    const int r = run_checked(d, a, &w);
    const uint64_t took = now_ns() - t0;
    ProfSlot& s = g_prof[slot];
    s.calls.fetch_add(1, std::memory_order_relaxed);
    s.time_ns.fetch_add(took, std::memory_order_relaxed);
    uint64_t seen = s.max_ns.load(std::memory_order_relaxed);
    while (took > seen && !s.max_ns.compare_exchange_weak(seen, took, std::memory_order_relaxed)) {
    }
    if (c.in) s.bytes_in.fetch_add(c.in, std::memory_order_relaxed);
    if (c.out) s.bytes_out.fetch_add(c.out, std::memory_order_relaxed);
    if (c.atomics) s.atomics.fetch_add(c.atomics, std::memory_order_relaxed);
    if (queued_ns && t0 > queued_ns) s.wait_ns.fetch_add(t0 - queued_ns, std::memory_order_relaxed);
    if (r != PK_JOB_OK) s.errors.fetch_add(1, std::memory_order_relaxed);
    return r;
}

} // namespace

extern "C" {

int pk_jobs_register(const pk_job_desc* d)
{
    if (!d || !d->body || !d->name) return PK_JOBS_REG_BAD;
    if (d->abi != PK_JOB_ABI_VERSION) return PK_JOBS_REG_ABI;
    std::lock_guard<std::mutex> lk(g_mu);
    if (g_frozen.load(std::memory_order_relaxed)) return PK_JOBS_REG_FROZEN;
    if (g_n >= PK_JOBS_MAX) return PK_JOBS_REG_FULL;
    const size_t i = lower_bound_key(d->key);
    if (i < g_n && g_descs[i]->key == d->key) return PK_JOBS_REG_DUP;
    for (size_t j = g_n; j > i; j--) g_descs[j] = g_descs[j - 1];
    g_descs[i] = d;
    g_n++;
    return PK_JOBS_REG_OK;
}

void pk_jobs_freeze(void)
{
    std::lock_guard<std::mutex> lk(g_mu);
    g_frozen.store(1, std::memory_order_release);
}

int pk_jobs_frozen(void) { return g_frozen.load(std::memory_order_acquire); }

const pk_job_desc* pk_jobs_find(uint32_t key)
{
    if (g_frozen.load(std::memory_order_acquire)) return find_unlocked(key);
    std::lock_guard<std::mutex> lk(g_mu);
    return find_unlocked(key);
}

int pk_jobs_run_queued(uint32_t key, const pk_job_args* a, const pk_job_io* io, uint64_t queued_ns)
{
    const pk_job_desc* d = pk_jobs_find(key);
    if (!d) {
        pk_job_logf(io, "missing native job: key %02x:%06x", key >> 24, key & 0xFFFFFFu);
        return PK_JOB_ENOJOB;
    }
    if (!a || !io || a->key != key) return PK_JOB_EINVAL;
    if (g_prof_on.load(std::memory_order_relaxed) && g_frozen.load(std::memory_order_acquire))
        return run_profiled(lower_bound_key(key), d, a, io, queued_ns);
    return run_checked(d, a, io);
}

int pk_jobs_run(uint32_t key, const pk_job_args* a, const pk_job_io* io)
{
    return pk_jobs_run_queued(key, a, io, 0);
}

size_t pk_jobs_count(void)
{
    std::lock_guard<std::mutex> lk(g_mu);
    return g_n;
}

const pk_job_desc* pk_jobs_at(size_t i)
{
    std::lock_guard<std::mutex> lk(g_mu);
    return i < g_n ? g_descs[i] : nullptr;
}

size_t pk_jobs_count_flags(uint32_t flags)
{
    std::lock_guard<std::mutex> lk(g_mu);
    size_t c = 0;
    for (size_t i = 0; i < g_n; i++)
        if (g_descs[i]->flags & flags) c++;
    return c;
}

size_t pk_jobs_list_flags(uint32_t flags, const pk_job_desc** out, size_t max)
{
    std::lock_guard<std::mutex> lk(g_mu);
    size_t c = 0;
    for (size_t i = 0; i < g_n; i++)
        if (g_descs[i]->flags & flags) {
            if (c < max) out[c] = g_descs[i];
            c++;
        }
    return c;
}

} // extern "C"

namespace {

void json_string(std::string& o, const char* s)
{
    if (!s) {
        o += "null";
        return;
    }
    o += '"';
    for (const unsigned char* p = (const unsigned char*)s; *p; p++) {
        if (*p == '"' || *p == '\\') {
            o += '\\';
            o += (char)*p;
        } else if (*p < 0x20) {
            char b[8];
            std::snprintf(b, sizeof b, "\\u%04x", *p);
            o += b;
        } else
            o += (char)*p;
    }
    o += '"';
}

std::string manifest_json()
{
    static const struct {
        uint32_t bit;
        const char* name;
    } names[] = {{PK_JOB_F_NATIVE, "native"}, {PK_JOB_F_STOPGAP, "stopgap"}, {PK_JOB_F_NULL, "null"},
                 {PK_JOB_F_TASK, "task"}, {PK_JOB_F_NULL_ZERO, "null_zero"}};
    std::lock_guard<std::mutex> lk(g_mu);
    std::string o = "{\"schema\": \"loom.job-manifest/1\", \"abi\": ";
    o += std::to_string(PK_JOB_ABI_VERSION);
    o += ", \"frozen\": ";
    o += g_frozen.load(std::memory_order_relaxed) ? "true" : "false";
    o += ", \"jobs\": [";
    for (size_t i = 0; i < g_n; i++) {
        const pk_job_desc* d = g_descs[i];
        char key[16];
        std::snprintf(key, sizeof key, "%02x:%06x", d->key >> 24, d->key & 0xFFFFFFu);
        o += i ? ",\n  " : "\n  ";
        o += "{\"key\": \"";
        o += key;
        o += "\", \"name\": ";
        json_string(o, d->name);
        o += ", \"image\": ";
        json_string(o, d->image);
        o += ", \"flags\": [";
        uint32_t rest = d->flags;
        bool first = true;
        for (const auto& n : names)
            if (d->flags & n.bit) {
                o += first ? "\"" : ", \"";
                o += n.name;
                o += '"';
                first = false;
                rest &= ~n.bit;
            }
        o += "], \"flag_bits\": " + std::to_string(d->flags);
        if (rest) o += ", \"unknown_flag_bits\": " + std::to_string(rest);
        o += ", \"params_size\": " + std::to_string(d->params_size);
        o += ", \"scratch_size\": " + std::to_string(d->scratch_size);
        o += ", \"consts_size\": " + std::to_string(d->consts_size) + "}";
    }
    o += g_n ? "\n]}\n" : "]}\n";
    return o;
}

std::string flag_list(uint32_t flags)
{
    static const struct {
        uint32_t bit;
        const char* name;
    } names[] = {{PK_JOB_F_NATIVE, "native"}, {PK_JOB_F_STOPGAP, "stopgap"}, {PK_JOB_F_NULL, "null"},
                 {PK_JOB_F_TASK, "task"}, {PK_JOB_F_NULL_ZERO, "null_zero"}};
    std::string o = "[";
    for (const auto& n : names)
        if (flags & n.bit) {
            o += o.size() > 1 ? ", \"" : "\"";
            o += n.name;
            o += '"';
        }
    return o + "]";
}

std::string key_text(uint32_t key)
{
    char b[16];
    std::snprintf(b, sizeof b, "%02x:%06x", key >> 24, key & 0xFFFFFFu);
    return b;
}

std::string profile_json()
{
    std::string o = "{\"schema\": \"loom.job-profile/1\", \"clock\": \"steady_ns\", \"active\": ";
    o += g_prof_on.load(std::memory_order_relaxed) ? "true" : "false";
    {
        std::lock_guard<std::mutex> lk(g_mu);
        o += ",\n \"jobs\": [";
        for (size_t i = 0; i < g_n; i++) {
            const pk_job_desc* d = g_descs[i];
            o += i ? ",\n  " : "\n  ";
            o += "{\"key\": \"" + key_text(d->key) + "\", \"name\": ";
            json_string(o, d->name);
            o += ", \"image\": ";
            json_string(o, d->image);
            o += ", \"flags\": " + flag_list(d->flags) + "}";
        }
        o += "]";
    }
    std::lock_guard<std::mutex> lk(g_prof_mu);
    o += ",\n \"max_frames\": " + std::to_string(g_max_frames);
    o += ", \"frames_kept\": " + std::to_string(g_frames.size());
    o += ", \"frames_dropped\": " + std::to_string(g_dropped);
    o += ",\n \"frames\": [";
    bool first_frame = true;
    for (const auto& f : g_frames) {
        o += first_frame ? "\n  " : ",\n  ";
        first_frame = false;
        o += "{\"frame\": " + std::to_string(f.number) + ", \"jobs\": [";
        bool first = true;
        for (const auto& r : f.rows) {
            o += first ? "" : ", ";
            first = false;
            o += "{\"key\": \"" + key_text(r.key) + "\", \"calls\": " + std::to_string(r.calls);
            o += ", \"time_ns\": " + std::to_string(r.time_ns) + ", \"max_ns\": " + std::to_string(r.max_ns);
            o += ", \"bytes_in\": " + std::to_string(r.bytes_in) + ", \"bytes_out\": " + std::to_string(r.bytes_out);
            o += ", \"atomics\": " + std::to_string(r.atomics) + ", \"wait_ns\": " + std::to_string(r.wait_ns);
            o += ", \"errors\": " + std::to_string(r.errors) + "}";
        }
        o += "]}";
    }
    o += g_frames.empty() ? "]}\n" : "\n]}\n";
    return o;
}

int write_atomically(const char* path, const std::string& j)
{
    if (!path || !*path) return -1;
    const std::string tmp = std::string(path) + ".tmp";
    FILE* f = std::fopen(tmp.c_str(), "wb");
    if (!f) return -1;
    const bool ok = std::fwrite(j.data(), 1, j.size(), f) == j.size();
    if (std::fclose(f) != 0 || !ok || std::rename(tmp.c_str(), path) != 0) {
        std::remove(tmp.c_str());
        return -1;
    }
    return 0;
}

size_t copy_out(const std::string& j, char* out, size_t cap)
{
    if (out && cap) {
        const size_t n = j.size() < cap - 1 ? j.size() : cap - 1;
        std::memcpy(out, j.data(), n);
        out[n] = 0;
    }
    return j.size();
}

} // namespace

extern "C" {

size_t pk_jobs_manifest_json(char* out, size_t cap) { return copy_out(manifest_json(), out, cap); }

int pk_jobs_write_manifest(const char* path)
{
    if (!path || !*path) return -1;
    return write_atomically(path, manifest_json());
}

size_t pk_jobprof_json(char* out, size_t cap) { return copy_out(profile_json(), out, cap); }

int pk_jobprof_write(const char* path)
{
    if (!path || !*path) return -1;
    return write_atomically(path, profile_json());
}

void pk_jobs_reset_for_tests(void)
{
    {
        std::lock_guard<std::mutex> lk(g_mu);
        g_n = 0;
        g_frozen.store(0, std::memory_order_release);
    }
    std::lock_guard<std::mutex> lk(g_prof_mu);
    g_prof_on.store(0, std::memory_order_relaxed);
    g_frames.clear();
    g_next_frame = 1;
    g_dropped = 0;
    clear_slots();
}

void pk_jobprof_start(uint32_t max_frames)
{
    std::lock_guard<std::mutex> lk(g_prof_mu);
    g_frames.clear();
    g_max_frames = max_frames ? max_frames : PK_JOBPROF_DEFAULT_FRAMES;
    g_next_frame = 1;
    g_dropped = 0;
    clear_slots();
    g_prof_on.store(1, std::memory_order_release);
}

int pk_jobprof_start_from_env(void)
{
    const char* v = std::getenv("PK_JOB_PROFILE");
    if (!v || !*v) return 0;
    char* end = nullptr;
    const unsigned long n = std::strtoul(v, &end, 10);
    if (*end || n == 0) return 0;
    pk_jobprof_start(n == 1 ? 0u : (uint32_t)(n > 0xFFFFFFFFul ? 0xFFFFFFFFul : n));
    return 1;
}

void pk_jobprof_stop(void) { g_prof_on.store(0, std::memory_order_release); }

int pk_jobprof_active(void) { return g_prof_on.load(std::memory_order_acquire); }

uint64_t pk_jobprof_now_ns(void) { return now_ns(); }

void pk_jobprof_frame_end(void)
{
    if (!g_prof_on.load(std::memory_order_acquire)) return;
    std::lock_guard<std::mutex> plk(g_prof_mu);
    ProfFrame f{g_next_frame++, {}};
    const size_t n = pk_jobs_frozen() ? pk_jobs_count() : 0;
    for (size_t i = 0; i < n; i++) {
        ProfSlot& s = g_prof[i];
        if (!s.calls.load(std::memory_order_relaxed)) continue;
        pk_jobprof_row r{};
        r.key = g_descs[i]->key; // frozen: positions are fixed
        r.calls = s.calls.exchange(0, std::memory_order_relaxed);
        r.time_ns = s.time_ns.exchange(0, std::memory_order_relaxed);
        r.max_ns = s.max_ns.exchange(0, std::memory_order_relaxed);
        r.bytes_in = s.bytes_in.exchange(0, std::memory_order_relaxed);
        r.bytes_out = s.bytes_out.exchange(0, std::memory_order_relaxed);
        r.atomics = s.atomics.exchange(0, std::memory_order_relaxed);
        r.wait_ns = s.wait_ns.exchange(0, std::memory_order_relaxed);
        r.errors = s.errors.exchange(0, std::memory_order_relaxed);
        f.rows.push_back(r);
    }
    g_frames.push_back(std::move(f));
    while (g_frames.size() > g_max_frames) {
        g_frames.pop_front();
        g_dropped++;
    }
}

size_t pk_jobprof_frames(void)
{
    std::lock_guard<std::mutex> lk(g_prof_mu);
    return g_frames.size();
}

uint64_t pk_jobprof_dropped(void)
{
    std::lock_guard<std::mutex> lk(g_prof_mu);
    return g_dropped;
}

int pk_jobprof_row_get(size_t i, uint32_t key, pk_jobprof_row* out, uint64_t* number)
{
    std::lock_guard<std::mutex> lk(g_prof_mu);
    if (i >= g_frames.size()) return -1;
    if (number) *number = g_frames[i].number;
    for (const auto& r : g_frames[i].rows)
        if (r.key == key) {
            if (out) *out = r;
            return 0;
        }
    return -1;
}

int pk_job_counter_dec(const pk_job_io* io, uint64_t ea)
{
    if (!ea) return PK_JOB_OK;
    uint8_t b[4];
    if (io->get(io->user, b, ea, 4)) return PK_JOB_EIO;
    uint32_t cur = (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
    for (;;) {
        if (cur == 0) { /* the SPU code asserts before it stores: the word stays 0 */
            pk_job_logf(io, "work-to-do counter at 0x%llx already at zero", (unsigned long long)ea);
            return PK_JOB_EPROTO;
        }
        uint32_t seen = 0;
        if (io->atomic_cas_be32(io->user, ea, cur, cur - 1, &seen)) return PK_JOB_EIO;
        if (seen == cur) return PK_JOB_OK;
        cur = seen;
    }
}

int pk_job_event_set(const pk_job_io* io, uint64_t ea, uint16_t bits)
{
    if (!ea) return PK_JOB_OK;
    if (!io->event_flag_set) return PK_JOB_EUNSUPPORTED;
    return io->event_flag_set(io->user, ea, bits) ? PK_JOB_EIO : PK_JOB_OK;
}

void pk_job_logf(const pk_job_io* io, const char* fmt, ...)
{
    if (!io || !io->log) return;
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    std::vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    io->log(io->user, buf);
}

} // extern "C"
