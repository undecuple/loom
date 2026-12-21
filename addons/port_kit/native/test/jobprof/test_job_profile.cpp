// The job profiler (pk_jobprof_*, spurs/pk_job_registry.*) on synthetic jobs and a synthetic guest memory: off by
// default; per key and per frame calls, time, longest call, bytes in and out, atomics, queue wait and errors; the
// bounded history; counts exact from four threads; the counting io forwards every member (the test decrementer
// source included, with the caller's own user pointer and return codes) and keeps NULL ones NULL;
// the JSON dump. Prints "PASS name" / "FAIL name" per check and "JOBPROF checks=N fails=M"; exit 0 only when every
// check passes. -DPK_PROF_PLANT plants a wrong expectation; -DPK_PROF_NO_TIMING skips the overhead bound (sanitizer
// builds). Usage: test_job_profile [DUMP.json]   (writes the profile there for the reader test)
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

#include "pk_job_registry.h"

static int g_checks = 0, g_fails = 0;
#define CHECK(name, cond)                                                                                              \
    do {                                                                                                               \
        g_checks++;                                                                                                    \
        if (cond) std::printf("PASS %s\n", name);                                                                      \
        else { g_fails++; std::printf("FAIL %s\n", name); }                                                            \
    } while (0)

// ---------------------------------------------------------------------------------------------- the guest
constexpr uint64_t kBase = 0x10000, kSize = 0x10000;

struct Guest {
    std::vector<uint8_t> mem = std::vector<uint8_t>(kSize, 0);
    pk_job_io io{};
    Guest() {
        io.user = this;
        io.get = [](void* u, void* dst, uint64_t ea, uint32_t n) {
            auto* g = (Guest*)u;
            if (ea < kBase || ea + n > kBase + kSize) return 1;
            std::memcpy(dst, &g->mem[ea - kBase], n);
            return 0;
        };
        io.put = [](void* u, uint64_t ea, const void* src, uint32_t n) {
            auto* g = (Guest*)u;
            if (ea < kBase || ea + n > kBase + kSize) return 1;
            std::memcpy(&g->mem[ea - kBase], src, n);
            return 0;
        };
        io.atomic_cas_be32 = [](void*, uint64_t, uint32_t expect, uint32_t, uint32_t* old) {
            *old = expect;
            return 0;
        };
        io.event_flag_set = [](void*, uint64_t, uint16_t) { return 0; };
    }
};

// ---------------------------------------------------------------------------------------------- synthetic jobs
constexpr uint32_t kCopy = 0x20000001u, kSpin = 0x20000002u, kSmall = 0x20000003u, kProbe = 0x20000004u,
                   kSized = 0x20000005u;

static void spin_us(int us)
{
    const auto end = std::chrono::steady_clock::now() + std::chrono::microseconds(us);
    while (std::chrono::steady_clock::now() < end) {
    }
}

// Reads 16 bytes, writes 32, one CAS and one event flag; a failed read when asked (params[0] == 1).
static int copy_body(const pk_job_args* a, const pk_job_io* io)
{
    uint8_t buf[32] = {};
    if (a->params_size && a->params[0] == 1) return io->get(io->user, buf, 0x1, 16) ? PK_JOB_EIO : PK_JOB_OK;
    if (io->get(io->user, buf, kBase + 0x100, 16)) return PK_JOB_EIO;
    if (io->put(io->user, kBase + 0x200, buf, 32)) return PK_JOB_EIO;
    uint32_t old = 0;
    if (io->atomic_cas_be32(io->user, kBase + 0x300, 0, 1, &old)) return PK_JOB_EIO;
    return io->event_flag_set(io->user, kBase + 0x400, 1) ? PK_JOB_EIO : PK_JOB_OK;
}
static int spin_body(const pk_job_args*, const pk_job_io*)
{
    spin_us(2000);
    return PK_JOB_OK;
}
static int small_body(const pk_job_args*, const pk_job_io* io)
{
    uint8_t b[4] = {1, 2, 3, 4};
    return io->put(io->user, kBase + 0x800, b, 4) ? PK_JOB_EIO : PK_JOB_OK;
}
// Records which io members it was given (NULL or not) and whether the forwarded log reaches the caller.
static int g_probe_bits = 0;
static int g_probe_dec_rc = 0;       // dec_read's return code, plus 16 x dec_write's
static uint32_t g_probe_dec_value = 0; // the value dec_read gave
static void* g_probe_user = nullptr;   // the user pointer the caller's dec_read and dec_write expect
static int probe_body(const pk_job_args*, const pk_job_io* io)
{
    g_probe_bits = (io->get ? 1 : 0) | (io->put ? 2 : 0) | (io->atomic_cas_be32 ? 4 : 0) |
                   (io->event_flag_set ? 8 : 0) | (io->submit ? 16 : 0) | (io->log ? 32 : 0) |
                   (io->atomic_cas_be64 ? 64 : 0) | (io->dec_read ? 128 : 0) | (io->dec_write ? 256 : 0);
    if (io->atomic_cas_be64) {
        uint64_t old = 0;
        io->atomic_cas_be64(io->user, kBase, 0, 0, &old);
    }
    if (io->dec_read) {
        uint32_t v = 0;
        g_probe_dec_rc = io->dec_read(io->user, &v);
        g_probe_dec_value = v;
    }
    if (io->dec_write) g_probe_dec_rc += 16 * io->dec_write(io->user, 0x1234);
    pk_job_logf(io, "probe says \"hi\"");
    return PK_JOB_OK;
}
static int empty_body(const pk_job_args*, const pk_job_io*) { return PK_JOB_OK; }

static const pk_job_desc k_copy = {PK_JOB_ABI_VERSION, kCopy, "Demo.Copy", "job_201", copy_body, 0, 0, 0, PK_JOB_F_NATIVE};
static const pk_job_desc k_spin = {PK_JOB_ABI_VERSION, kSpin, "Demo.\"Spin\"", nullptr, spin_body, 0, 0, 0,
                                   PK_JOB_F_STOPGAP};
static const pk_job_desc k_small = {PK_JOB_ABI_VERSION, kSmall, "Demo.Small", nullptr, small_body, 0, 0, 0,
                                    PK_JOB_F_NULL_ZERO};
static const pk_job_desc k_probe = {PK_JOB_ABI_VERSION, kProbe, "Demo.Probe", nullptr, probe_body, 0, 0, 0,
                                    PK_JOB_F_NATIVE};
static const pk_job_desc k_sized = {PK_JOB_ABI_VERSION, kSized, "Demo.Sized", nullptr, empty_body, 8, 0, 0,
                                    PK_JOB_F_NATIVE};

static int run(uint32_t key, const pk_job_io* io, uint64_t queued = 0, uint8_t p0 = 0, uint32_t params_size = 1)
{
    uint8_t params[8] = {p0};
    pk_job_args a{key, params, params_size, nullptr, nullptr, 0};
    return pk_jobs_run_queued(key, &a, io, queued);
}

static void register_all()
{
    pk_jobs_reset_for_tests();
    for (const pk_job_desc* d : {&k_copy, &k_spin, &k_small, &k_probe, &k_sized}) pk_jobs_register(d);
}

int main(int argc, char** argv)
{
    Guest g;
    pk_jobprof_row r{};
    uint64_t number = 0;

    // Off by default: nothing is counted and closing a frame keeps nothing.
    register_all();
    pk_jobs_freeze();
    CHECK("off by default", !pk_jobprof_active());
    run(kCopy, &g.io);
    pk_jobprof_frame_end();
    CHECK("off: no frames", pk_jobprof_frames() == 0);
    char small[8];
    std::string json(pk_jobprof_json(nullptr, 0) + 1, '\0');
    pk_jobprof_json(&json[0], json.size());
    CHECK("off: the dump says inactive and empty", json.find("\"active\": false") != std::string::npos &&
                                                       json.find("\"frames\": []") != std::string::npos);
    CHECK("json snprintf-style", pk_jobprof_json(small, sizeof small) == json.size() - 1 && std::strlen(small) == 7);

    // Not frozen: not counted (registry positions may still move).
    register_all();
    pk_jobprof_start(0);
    run(kCopy, &g.io);
    pk_jobs_freeze();
    pk_jobprof_frame_end();
    CHECK("before freeze: not counted", pk_jobprof_frames() == 1 && pk_jobprof_row_get(0, kCopy, &r, nullptr) == -1);

    // Two frames of known work.
    pk_jobprof_start(0);
    for (int i = 0; i < 3; i++) run(kCopy, &g.io);
    run(kSpin, &g.io);
    const uint64_t queued = pk_jobprof_now_ns() - 5000000; // queued 5 ms ago
    run(kSmall, &g.io, queued);
    run(kCopy, &g.io, 0, 1);         // a failed read: an error, nothing counted as read
    run(0x20000099u, &g.io);         // not registered: ENOJOB, never counted
    run(kSized, &g.io, 0, 0, 4);     // wrong parameter block size: EINVAL from the registry, counted as an error
    pk_jobprof_frame_end();
    run(kCopy, &g.io);
    pk_jobprof_frame_end();
    pk_jobprof_frame_end(); // an empty frame is kept, with no rows
    CHECK("three frames kept", pk_jobprof_frames() == 3 && pk_jobprof_dropped() == 0);
    CHECK("frame 1: copy row", pk_jobprof_row_get(0, kCopy, &r, &number) == 0 && number == 1);
#ifdef PK_PROF_PLANT
    CHECK("frame 1: copy calls (planted wrong expectation)", r.calls == 3);
#else
    CHECK("frame 1: copy calls", r.calls == 4);
#endif
    CHECK("frame 1: copy bytes in (failed read not counted)", r.bytes_in == 48);
    CHECK("frame 1: copy bytes out", r.bytes_out == 96);
    CHECK("frame 1: copy atomics (CAS and flag)", r.atomics == 6);
    CHECK("frame 1: copy errors", r.errors == 1);
    CHECK("frame 1: copy time and longest call", r.time_ns > 0 && r.max_ns > 0 && r.max_ns <= r.time_ns);
    CHECK("frame 1: spin time at least 2 ms", pk_jobprof_row_get(0, kSpin, &r, nullptr) == 0 && r.calls == 1 &&
                                                  r.time_ns >= 2000000 && r.max_ns == r.time_ns);
    CHECK("frame 1: queue wait at least 5 ms", pk_jobprof_row_get(0, kSmall, &r, nullptr) == 0 &&
                                                   r.wait_ns >= 5000000 && r.bytes_out == 4);
    CHECK("frame 1: a refused parameter block is an error", pk_jobprof_row_get(0, kSized, &r, nullptr) == 0 &&
                                                                 r.calls == 1 && r.errors == 1 && r.time_ns < 1000000000);
    CHECK("frame 1: copy has no queue wait", pk_jobprof_row_get(0, kCopy, &r, nullptr) == 0 && r.wait_ns == 0);
    CHECK("frame 2: one copy call", pk_jobprof_row_get(1, kCopy, &r, &number) == 0 && r.calls == 1 && number == 2);
    CHECK("frame 2: no spin row", pk_jobprof_row_get(1, kSpin, &r, nullptr) == -1);
    CHECK("frame 3: empty", pk_jobprof_row_get(2, kCopy, &r, &number) == -1 && number == 3);
    CHECK("row past the history", pk_jobprof_row_get(3, kCopy, &r, nullptr) == -1);

    json.assign(pk_jobprof_json(nullptr, 0) + 1, '\0');
    pk_jobprof_json(&json[0], json.size());
    CHECK("dump: schema and keys", json.find("\"schema\": \"loom.job-profile/1\"") != std::string::npos &&
                                       json.find("\"key\": \"20:000001\", \"calls\": 4") != std::string::npos);
    CHECK("dump: names escaped, flags named", json.find("\"name\": \"Demo.\\\"Spin\\\"\"") != std::string::npos &&
                                                  json.find("\"flags\": [\"stopgap\"]") != std::string::npos);
    if (argc > 1) CHECK("dump written", pk_jobprof_write(argv[1]) == 0);
    CHECK("write refuses an empty path", pk_jobprof_write("") == -1);

    // Bounded history: the oldest frames go first.
    pk_jobprof_start(2);
    for (int i = 0; i < 5; i++) {
        run(kSmall, &g.io);
        pk_jobprof_frame_end();
    }
    CHECK("history bounded", pk_jobprof_frames() == 2 && pk_jobprof_dropped() == 3);
    CHECK("history keeps the newest", pk_jobprof_row_get(0, kSmall, &r, &number) == 0 && number == 4);

    // The counting io forwards every member and keeps NULL ones NULL.
    pk_jobprof_start(0);
    pk_job_io full = g.io;
    struct Logged {
        Guest* g;
        std::string text;
    } logged{&g, {}};
    full.user = &logged;
    full.get = [](void* u, void* d, uint64_t ea, uint32_t n) { return ((Logged*)u)->g->io.get(((Logged*)u)->g, d, ea, n); };
    full.put = [](void* u, uint64_t ea, const void* s, uint32_t n) { return ((Logged*)u)->g->io.put(((Logged*)u)->g, ea, s, n); };
    full.log = [](void* u, const char* m) { ((Logged*)u)->text += m; };
    full.submit = [](void*, const struct pk_job_submit*) { return 0; };
    full.atomic_cas_be64 = [](void*, uint64_t, uint64_t e, uint64_t, uint64_t* old) {
        *old = e;
        return 0;
    };
    // The test decrementer source: forwarded with the caller's own user pointer, and its return codes kept.
    g_probe_user = &logged;
    full.dec_read = [](void* u, uint32_t* v) {
        if (u != g_probe_user) return 9;
        *v = 0xFEEDu;
        return 3;
    };
    full.dec_write = [](void* u, uint32_t v) {
        if (u != g_probe_user) return 9;
        ((Logged*)u)->text += "dec=" + std::to_string(v) + ";";
        return 2;
    };
    run(kProbe, &full);
    CHECK("counting io: every member forwarded", g_probe_bits == 511);
    CHECK("counting io: the log reaches the caller", logged.text == "dec=4660;probe says \"hi\"");
    CHECK("counting io: the decrementer source gets the caller's user and keeps its return codes",
          g_probe_dec_value == 0xFEEDu && g_probe_dec_rc == 3 + 16 * 2);
    pk_job_io bare{};
    bare.user = &g;
    bare.get = g.io.get;
    bare.put = g.io.put;
    run(kProbe, &bare);
    CHECK("counting io: NULL members stay NULL", g_probe_bits == 3);
    pk_jobprof_frame_end();
    CHECK("counting io: the 64-bit CAS counted", pk_jobprof_row_get(0, kProbe, &r, nullptr) == 0 && r.atomics == 1 &&
                                                     r.calls == 2);

    // Four threads in one frame: exact counts.
    pk_jobprof_start(0);
    std::vector<std::thread> threads;
    for (int t = 0; t < 4; t++)
        threads.emplace_back([] {
            Guest own; // a guest per thread: the jobs share only the profiler
            for (int i = 0; i < 1000; i++) run(kCopy, &own.io, pk_jobprof_now_ns());
        });
    for (auto& t : threads) t.join();
    pk_jobprof_frame_end();
    CHECK("threads: exact calls and bytes", pk_jobprof_row_get(0, kCopy, &r, nullptr) == 0 && r.calls == 4000 &&
                                                r.bytes_in == 64000 && r.bytes_out == 128000 && r.atomics == 8000 &&
                                                r.errors == 0);

    // Stop keeps the history for a final dump; a stopped profiler counts nothing.
    pk_jobprof_stop();
    run(kCopy, &g.io);
    pk_jobprof_frame_end();
    CHECK("stopped: history kept, nothing added", !pk_jobprof_active() && pk_jobprof_frames() == 1);

    // PK_JOB_PROFILE.
    unsetenv("PK_JOB_PROFILE");
    CHECK("env unset: off", pk_jobprof_start_from_env() == 0 && !pk_jobprof_active());
    setenv("PK_JOB_PROFILE", "0", 1);
    CHECK("env 0: off", pk_jobprof_start_from_env() == 0);
    setenv("PK_JOB_PROFILE", "yes", 1);
    CHECK("env not a number: off", pk_jobprof_start_from_env() == 0);
    setenv("PK_JOB_PROFILE", "3", 1);
    CHECK("env 3: on, three frames", pk_jobprof_start_from_env() == 1 && pk_jobprof_active());
    for (int i = 0; i < 4; i++) pk_jobprof_frame_end();
    CHECK("env 3: history of three", pk_jobprof_frames() == 3);
    pk_jobprof_stop();

#ifndef PK_PROF_NO_TIMING
    // Overhead on an empty body: off and on, in nanoseconds per call. The bound is generous (machines vary); it
    // catches a per-call lock, allocation or syscall, not a few nanoseconds.
    const pk_job_desc k_empty = {PK_JOB_ABI_VERSION, 0x20000010u, "Demo.Empty", nullptr, empty_body, 0, 0, 0,
                                 PK_JOB_F_NATIVE};
    pk_jobs_reset_for_tests();
    pk_jobs_register(&k_empty);
    pk_jobs_freeze();
    auto per_call = [&g] {
        const int n = 200000;
        const auto t0 = std::chrono::steady_clock::now();
        for (int i = 0; i < n; i++) run(0x20000010u, &g.io);
        return std::chrono::duration<double, std::nano>(std::chrono::steady_clock::now() - t0).count() / n;
    };
    const double off = per_call();
    pk_jobprof_start(0);
    const double on = per_call();
    pk_jobprof_frame_end();
    std::printf("     overhead: %.0f ns per call off, %.0f ns on\n", off, on);
    CHECK("overhead on an empty body under 2000 ns per call", on - off < 2000.0);
    CHECK("overhead: all calls counted", pk_jobprof_row_get(0, 0x20000010u, &r, nullptr) == 0 && r.calls == 200000);
#endif

    std::printf("JOBPROF checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
