/* A synthetic replay run for the record-capture tests: no game code or data. `capdemo replay DIR --seed N` runs a
 * made-up workload of the demo bodies (test/devjobs/demo_jobs.h: Demo.Sum, Demo.Scale) and Demo.Bump (below) over
 * one evolving guest memory, capturing every call with pkdev::capture_job into DIR. Any other command line is the
 * devjobs gate (pkdev::gate_main) with the same bodies, so the same binary replays what it captured. Built with
 * -DPK_JOB_NEGCTL, the demo bodies carry their planted faults: that build stands for a native body under test.
 *
 * Demo.Bump (key 3): params (16 bytes, big-endian) {addr, n, copy, counter}. Adds 1 to each of the n big-endian
 * words at addr and writes them back, then reads the first word again (its own write) and stores it at copy, then
 * decrements the work counter (a CAS) and sets event bit 2 on addr. It exercises what a capture must get right:
 * a read after the call's own write, CAS stores, and events. */
#include "../../devjobs/pk_capture.h"
#include "../../devjobs/pk_gate.h"
#include "../../spu_rt/pk_be.h"
#include "../../spurs/pk_job_registry.h"
#include "../devjobs/demo_jobs.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

namespace {

int bump_body(const pk_job_args* a, const pk_job_io* io)
{
    const uint32_t addr = pk_be32(a->params), n = pk_be32(a->params + 4), copy = pk_be32(a->params + 8),
                   counter = pk_be32(a->params + 12);
    if (n == 0 || n > 256) return PK_JOB_EINVAL;
    std::vector<uint8_t> w(n * 4u);
    if (io->get(io->user, w.data(), addr, n * 4u)) return PK_JOB_EIO;
    for (uint32_t i = 0; i < n; i++) pk_put_be32(&w[i * 4u], pk_be32(&w[i * 4u]) + 1u);
    if (io->put(io->user, addr, w.data(), n * 4u)) return PK_JOB_EIO;
    uint8_t first[4];
    if (io->get(io->user, first, addr, 4)) return PK_JOB_EIO;
    if (io->put(io->user, copy, first, 4)) return PK_JOB_EIO;
    const int st = pk_job_counter_dec(io, counter);
    if (st != PK_JOB_OK) return st;
    return pk_job_event_set(io, addr, 0x0002);
}

const pk_job_desc kBump = {PK_JOB_ABI_VERSION, 3, "Demo.Bump", nullptr, bump_body, 16, 0, 0, PK_JOB_F_NATIVE};

constexpr uint64_t kBase = 0x10000, kSize = 0x80000;

struct Guest {
    std::vector<uint8_t> mem = std::vector<uint8_t>(kSize, 0);
    pk_job_io io{};
    Guest()
    {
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
        io.atomic_cas_be32 = [](void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old) {
            auto* g = (Guest*)u;
            if (ea < kBase || ea + 4 > kBase + kSize) return 1;
            uint8_t* w = &g->mem[ea - kBase];
            *old = pk_be32(w);
            if (*old == expect) pk_put_be32(w, desired);
            return 0;
        };
        io.event_flag_set = [](void*, uint64_t, uint16_t) { return 0; };
    }
    void set32(uint64_t ea, uint32_t v) { pk_put_be32(&mem[ea - kBase], v); }
};

int replay(const std::string& dir, unsigned seed)
{
    Guest g;
    std::mt19937 mt(seed);
    auto rng = [&mt] { return (uint32_t)mt(); };
    for (uint64_t ea = kBase; ea < kBase + kSize; ea += 4) g.set32(ea, rng());
    int calls = 0, failures = 0;
    auto capture = [&](uint32_t key, const std::vector<uint8_t>& params, const pk_job_consts* consts) {
        pk_job_args a{key, params.data(), (uint32_t)params.size(), consts, nullptr, 0};
        std::string path, err;
        pkdev::capture_job(key, &a, &g.io, dir, &path, &err);
        calls++;
        if (path.empty()) {
            std::fprintf(stderr, "capture failed: %s\n", err.c_str());
            failures++;
        }
    };
    auto be = [](std::initializer_list<uint32_t> v) {
        std::vector<uint8_t> out(v.size() * 4);
        size_t i = 0;
        for (uint32_t x : v) pk_put_be32(&out[4 * i++], x);
        return out;
    };
    for (int i = 0; i < 12; i++) {
        const uint32_t count = i < 3 ? (uint32_t)i + 1 : rng() % 40 + 1;
        const uint32_t counter = 0x60000 + 4u * (rng() % 8);
        g.set32(counter, rng() % 3 + 1);
        capture(1, be({0x20000u + 64u * (rng() % 64), count, 0x50000u + 8u * (uint32_t)i, counter, 0x70000u}), nullptr);
        uint8_t gain[4];
        pk_put_be32(gain, 0x3FC00000u); /* 1.5f */
        const pk_job_consts c{gain, 4};
        const uint32_t addr = 0x30000u + 256u * (uint32_t)i;
        for (uint32_t k = 0; k < 64; k++) g.set32(addr + 4 * k, 0x3F800000u + (rng() % 0x100000)); /* about 1.0 */
        capture(2, be({addr, i < 2 ? (uint32_t)i : rng() % 60 + 1}), &c);
        g.set32(0x6F000, 1);
        capture(3, be({0x40000u + 128u * (rng() % 32), rng() % 20 + 1, 0x58000u + 4u * (uint32_t)i, 0x6F000}), nullptr);
    }
    std::printf("REPLAY calls=%d capture_failures=%d into %s\n", calls, failures, dir.c_str());
    return failures ? 1 : 0;
}

} // namespace

int main(int argc, char** argv)
{
    if (pk_jobs_register(&kBump) != PK_JOBS_REG_OK || demo_jobs_register() != 0) {
        std::fprintf(stderr, "registration failed\n");
        return 2;
    }
    if (argc >= 3 && !std::strcmp(argv[1], "replay")) {
        const unsigned seed = argc >= 5 && !std::strcmp(argv[3], "--seed") ? (unsigned)std::strtoul(argv[4], nullptr, 10) : 1;
        return replay(argv[2], seed);
    }
    return pkdev::gate_main(argc, argv);
}
