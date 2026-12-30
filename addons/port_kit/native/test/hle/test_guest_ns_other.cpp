// Another library's classes in namespace pk, with the names and member signatures pk_guest.h's C++ part used before
// it moved to pk::hle: a GuestMem over {base, size} and a GuestCaller over a CPU block, as a port's own runtime may
// keep them. run_test.sh links this file first, ahead of test_guest_ns.cpp, both at -O0, so wherever an inline member
// has the same mangled name in both files the linker keeps this file's copy for both, with no message. These copies
// only count their calls (a real one would write at base + ea, unchecked); other_lib_calls() reads the count.
#include <cstdint>
#include <initializer_list>

static int g_calls = 0;
extern "C" int other_lib_calls(void) { return g_calls; }

namespace pk {

class GuestMem {
public:
    GuestMem(std::uint8_t* base, std::uint64_t size) : base_(base), size_(size) {}
    bool ok(std::uint32_t, std::uint64_t) const { return ++g_calls, true; }
    bool read(std::uint32_t, void*, std::uint64_t) const { return ++g_calls, true; }
    bool write(std::uint32_t, const void*, std::uint64_t) const { return ++g_calls, true; }
    std::uint32_t r32(std::uint32_t) const { return ++g_calls, 0xDEADBEEFu; }
    std::uint64_t r64(std::uint32_t) const { return ++g_calls, 0xDEADBEEFDEADBEEFull; }
    bool w32(std::uint32_t, std::uint32_t) const { return ++g_calls, true; }
    bool w64(std::uint32_t, std::uint64_t) const { return ++g_calls, true; }
    std::uint8_t* base() const { return base_; }
    std::uint64_t size() const { return size_; }

private:
    std::uint8_t* base_;
    std::uint64_t size_;
};

class GuestCaller {
public:
    explicit GuestCaller(void* cpu) : cpu_(cpu) {}
    std::uint64_t call(std::uint32_t, std::initializer_list<std::uint64_t>) const { return ++g_calls, 0; }
    void* cpu() const { return cpu_; }

private:
    void* cpu_;
};

} // namespace pk

// Uses every member, so this file emits its copies. Never called.
extern "C" std::uint64_t other_lib_use(std::uint8_t* base)
{
    const pk::GuestMem m(base, 16);
    std::uint8_t b[8];
    std::uint64_t r = m.ok(0, 4) + m.read(0, b, 4) + m.write(0, b, 4) + m.r32(0) + m.r64(0) + m.w32(0, 1) + m.w64(0, 1);
    return r + pk::GuestCaller(base).call(0, {1, 2});
}
