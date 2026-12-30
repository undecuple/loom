/* addons/port_kit/native/test/bcheck/gate/pk_bc_arena.cpp  (developer-only, Linux x86-64) */
#include "pk_bc_arena.h"

#include <algorithm>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sys/mman.h>
#include <unistd.h>

namespace pkbc {

namespace {
/* Pages are committed in units of this many bytes. */
constexpr uint32_t kCommitGranule = kPage;
} // namespace

Ranges commit_set(const Ranges& bytes)
{
    Ranges v;
    for (const auto& r : bytes) {
        if (r.second <= r.first) continue;
        const uint64_t lo = r.first / kCommitGranule * (uint64_t)kCommitGranule;
        const uint64_t hi = ((uint64_t)r.second + kCommitGranule - 1) / kCommitGranule * kCommitGranule;
        v.emplace_back((uint32_t)lo, (uint32_t)std::min<uint64_t>(hi, 0xFFFFF000ull));
    }
    std::sort(v.begin(), v.end());
    Ranges out;
    for (const auto& r : v) {
        if (!out.empty() && r.first <= out.back().second)
            out.back().second = std::max(out.back().second, r.second);
        else
            out.push_back(r);
    }
    return out;
}

uint8_t Poison::at(uint32_t ea) const
{
    if (mode == ZERO) return 0x00;
    if (mode == ONES) return 0xFF;
    uint64_t z = ((uint64_t)seed << 32 | (ea >> 3)) + 0x9E3779B97F4A7C15ull; /* splitmix64 of (seed, ea / 8) */
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    z ^= z >> 31;
    return (uint8_t)(z >> (8 * (ea & 7)));
}

std::string Poison::name() const
{
    if (mode == ZERO) return "00";
    if (mode == ONES) return "ff";
    return "seed:" + std::to_string(seed);
}

bool Poison::parse(const std::string& s, Poison& p)
{
    if (s == "00") p.mode = ZERO;
    else if (s == "ff") p.mode = ONES;
    else if (s.compare(0, 5, "seed:") == 0 && s.size() > 5 && s.size() <= 14 &&
             s.find_first_not_of("0123456789", 5) == std::string::npos) {
        p.mode = SEED;
        p.seed = (uint32_t)std::strtoul(s.c_str() + 5, nullptr, 10);
    } else
        return false;
    return true;
}

Arena::~Arena()
{
    if (base_) munmap(base_, (size_t)size_ + kPage);
}

bool Arena::reserve(uint32_t size)
{
    if (base_) return size == size_;
    void* p = mmap(nullptr, (size_t)size + kPage, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) return false;
    base_ = (uint8_t*)p;
    size_ = size;
    return true;
}

void Arena::decommit()
{
    for (const auto& r : pages_) {
        madvise(base_ + r.first, r.second - r.first, MADV_DONTNEED);
        mprotect(base_ + r.first, r.second - r.first, PROT_NONE);
    }
    pages_.clear();
}

bool Arena::commit(const Ranges& pages, const Poison& p)
{
    decommit();
    for (const auto& r : pages) {
        if (r.second > size_ || r.first % kPage || r.second % kPage) return false;
        if (mprotect(base_ + r.first, r.second - r.first, PROT_READ | PROT_WRITE)) return false;
        pages_.push_back(r);
        if (p.mode == Poison::ZERO)
            std::memset(base_ + r.first, 0, r.second - r.first);
        else if (p.mode == Poison::ONES)
            std::memset(base_ + r.first, 0xFF, r.second - r.first);
        else
            for (uint32_t ea = r.first; ea < r.second; ea++) base_[ea] = p.at(ea);
    }
    return true;
}

bool Arena::committed(uint32_t ea, uint32_t n) const
{
    const uint64_t end = (uint64_t)ea + n;
    for (const auto& r : pages_)
        if (ea >= r.first && end <= r.second) return true;
    return false;
}

/* ---- the fault net ---- */
namespace {
const uint8_t* volatile g_lo = nullptr;
volatile size_t g_n = 0;
char g_label[1024] = "-";
char g_altstack[1 << 16];
int g_fd = 1;

size_t put(char* b, size_t at, const char* s)
{
    while (*s && at < 1500) b[at++] = *s++;
    return at;
}
size_t put_hex(char* b, size_t at, uint64_t v, int digits)
{
    static const char* x = "0123456789ABCDEF";
    at = put(b, at, "0x");
    for (int i = digits - 1; i >= 0; i--) b[at++] = x[(v >> (4 * i)) & 0xF];
    return at;
}

void on_fault(int sig, siginfo_t* si, void*)
{
    char b[1600];
    size_t at = put(b, 0, "R ");
    at = put(b, at, g_label);
    if (si->si_code <= 0) { /* sent by a process (kill, tgkill, sigqueue): no fault, and si_addr means nothing */
        at = put(b, at, sig == SIGBUS ? " ERROR bcheck.worker SIGBUS" : " ERROR bcheck.worker SIGSEGV");
        at = put(b, at, " sent by a process, not a fault\n");
        ssize_t w = write(g_fd, b, at);
        (void)w;
        raise(sig); /* delivered with the default action once the handler returns: the worker ends */
        return;
    }
    const uint8_t* a = (const uint8_t*)si->si_addr;
    if (g_lo && a >= g_lo && a < g_lo + g_n + kPage) {
        at = put(b, at, " DIFF bcheck.arena ");
        at = put_hex(b, at, (uint64_t)(a - g_lo), 8);
        at = put(b, at, " access outside the record's pages (not through the accessors)\n");
        ssize_t w = write(g_fd, b, at);
        (void)w;
        _exit(3);
    }
    at = put(b, at, " ERROR bcheck.arena host fault at ");
    at = put_hex(b, at, (uint64_t)(uintptr_t)a, 16);
    at = put(b, at, sig == SIGBUS ? " (SIGBUS" : " (SIGSEGV");
    at = put(b, at, " in harness code outside the arena: not a miss)\n");
    ssize_t w = write(g_fd, b, at);
    (void)w;
    /* SA_RESETHAND has restored the default action: returning re-runs the access, which ends the worker. */
}
} // namespace

void fault_net_install(int fd)
{
    g_fd = fd;
    stack_t ss{};
    ss.ss_sp = g_altstack;
    ss.ss_size = sizeof g_altstack;
    sigaltstack(&ss, nullptr);
    struct sigaction sa{};
    sa.sa_sigaction = on_fault;
    sa.sa_flags = SA_SIGINFO | SA_ONSTACK | SA_RESETHAND;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGSEGV, &sa, nullptr);
    sigaction(SIGBUS, &sa, nullptr);
}

void fault_net_arm(const uint8_t* lo, size_t n, const char* label)
{
    std::snprintf(g_label, sizeof g_label, "%s", label);
    g_n = n;
    g_lo = lo;
}

void fault_net_disarm()
{
    g_lo = nullptr;
    g_n = 0;
    std::snprintf(g_label, sizeof g_label, "-");
}

uint32_t mxcsr_get()
{
    uint32_t v;
    __asm__ volatile("stmxcsr %0" : "=m"(v));
    return v;
}
void mxcsr_set(uint32_t v) { __asm__ volatile("ldmxcsr %0" : : "m"(v)); }

} // namespace pkbc
