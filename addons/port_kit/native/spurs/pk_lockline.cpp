/* addons/port_kit/native/spurs/pk_lockline.cpp: striped line locks (see pk_lockline.h). */
#include "pk_lockline.h"

#include <cstdio>
#include <mutex>

namespace {

struct alignas(64) Stripe {
    std::mutex mu;
};
Stripe g_stripes[PK_LOCKLINE_STRIPES];
thread_local int t_held = 0;          /* stripes held by this thread: 0 or 1 */
thread_local uint32_t t_stripe = 0;   /* which one */

} // namespace

extern "C" uint32_t pk_lockline_stripe(uint64_t ea)
{
    /* Fibonacci hashing of the line number: neighbouring lines land on different stripes. */
    return (uint32_t)(((ea >> 7) * 0x9E3779B97F4A7C15ull) >> 56) & (PK_LOCKLINE_STRIPES - 1);
}

extern "C" void pk_lockline_acquire(uint64_t ea)
{
    const uint32_t s = pk_lockline_stripe(ea);
    if (t_held) {
        std::fprintf(stderr, "pk_lockline: line 0x%llx (stripe %u) taken while stripe %u is held: stripes never nest\n",
                     (unsigned long long)(ea & ~(uint64_t)(PK_LOCKLINE_LINE - 1)), s, t_stripe);
        __builtin_trap(); /* a named message, then a trap: no libc abort or exit reference in the port library */
    }
    g_stripes[s].mu.lock();
    t_held = 1;
    t_stripe = s;
}

extern "C" void pk_lockline_release(uint64_t ea)
{
    const uint32_t s = pk_lockline_stripe(ea);
    if (!t_held || t_stripe != s) {
        std::fprintf(stderr, "pk_lockline: release of line 0x%llx (stripe %u), which this thread does not hold\n",
                     (unsigned long long)(ea & ~(uint64_t)(PK_LOCKLINE_LINE - 1)), s);
        __builtin_trap(); /* a named message, then a trap: no libc abort or exit reference in the port library */
    }
    t_held = 0;
    g_stripes[s].mu.unlock();
}

extern "C" int pk_lockline_held(void) { return t_held; }
