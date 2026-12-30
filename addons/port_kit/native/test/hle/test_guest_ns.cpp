// pk_guest.h's classes must stay its own when a program also links another library's classes of the same names in
// namespace pk (test_guest_ns_other.cpp, linked first). Both files are built at -O0, so no call is inlined: a member
// with the same mangled name as the other library's would run the other library's code. This file names the classes
// unqualified, so it builds whichever namespace the header uses; the check is what runs. A small fake port.guest
// over a 256-byte window records its fatal reports and calls.
// Prints "PASS guest_namespace_own: what" / "FAIL ..." per check and "GUEST_NS checks=N fails=M"; exit 0 only when all
// pass.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>

#include "pk_guest.h"

namespace pk { namespace hle {} } // so the using-directive below builds whichever namespace the header uses
using namespace pk;
using namespace pk::hle;

extern "C" int other_lib_calls(void);

static int g_checks = 0, g_fails = 0;
static void check(bool ok, const std::string& what)
{
    g_checks++;
    if (!ok) g_fails++;
    std::printf("%s guest_namespace_own: %s\n", ok ? "PASS" : "FAIL", what.c_str());
}
#define CHECK(cond) check((cond), #cond)

struct pk_guest_ctx {
    std::uint64_t gpr[32];
    double fpr[32];
};
static std::uint8_t g_host[256];
static const pk_guest_window g_win = {g_host, sizeof g_host};
static int g_mem_fatals = 0, g_own_calls = 0;
static void n_fatal(pk_guest_ctx*, int kind, const char*) { g_mem_fatals += kind == PK_GUEST_FATAL_MEM; }
static int n_ok(pk_guest_ctx*, std::uint32_t ea, std::uint64_t n) { return pk_guest_window_ok(&g_win, ea, n); }
static int n_read(pk_guest_ctx* c, std::uint32_t ea, void* dst, std::uint64_t n)
{
    if (pk_guest_window_read(&g_win, ea, dst, n)) return 1;
    n_fatal(c, PK_GUEST_FATAL_MEM, "mem_read");
    return 0;
}
static int n_write(pk_guest_ctx* c, std::uint32_t ea, const void* src, std::uint64_t n)
{
    if (pk_guest_window_write(&g_win, ea, src, n)) return 1;
    n_fatal(c, PK_GUEST_FATAL_MEM, "mem_write");
    return 0;
}
static std::uint64_t n_gpr(pk_guest_ctx* c, unsigned r) { return c->gpr[r & 31]; }
static double n_fpr(pk_guest_ctx* c, unsigned f) { return c->fpr[f & 31]; }
static void n_set_r3(pk_guest_ctx* c, std::uint64_t v) { c->gpr[3] = v; }
static void n_set_f1(pk_guest_ctx* c, double v) { c->fpr[1] = v; }
static std::uint64_t n_call(pk_guest_ctx*, std::uint32_t, const std::uint64_t* args, unsigned n)
{
    g_own_calls++;
    return n == 2 ? args[0] + args[1] : 0;
}
static const pk_guest_ops k_ops = {n_call, n_gpr, n_fpr, n_set_r3, n_set_f1, n_ok, n_read, n_write, n_fatal};

int main()
{
    pk_guest_ctx c{};
    c.gpr[1] = 0x80;
    const Guest g(&k_ops, &c);
    const GuestMem m = g.mem();
    check(!m.w32(0x1000, 0x11223344u) && g_mem_fatals == 1, "w32 outside the window is refused with one mem fatal");
    check(m.w32(0x10, 0x11223344u) && g_host[0x10] == 0x11 && g_host[0x13] == 0x44, "w32 inside writes big-endian");
    check(m.r32(0x10) == 0x11223344u, "r32 reads it back");
    check(m.w64(0x20, 0x0102030405060708ull) && m.r64(0x20) == 0x0102030405060708ull, "w64 and r64 round-trip");
    check(m.r32(0x1000) == 0 && g_mem_fatals == 2, "r32 outside the window is 0 with a mem fatal");
    std::uint8_t b[4] = {9, 9, 9, 9};
    check(m.ok(0x10, 4) && !m.ok(0xFE, 4), "ok answers the window's bounds");
    check(m.write(0x30, b, 4) && m.read(0x30, b, 4) && !m.write(0x1000, b, 4) && g_mem_fatals == 3,
          "read and write go through the provider");
    check(g.caller().call(0x40, {2, 3}) == 5 && g_own_calls == 1, "call goes to this port's provider");
    check(other_lib_calls() == 0, "no call reached the other library's pk::GuestMem or pk::GuestCaller");
    std::printf("GUEST_NS checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
