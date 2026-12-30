/* addons/port_kit/native/hle/pk_guest.h
 *
 * The "port.guest" service, version 2: how a generic HLE module reaches the guest. The register block is opaque to
 * Loom (pk_guest_ctx, pk_hle.h), so a module that reads arguments, writes results, reads or writes guest memory or
 * calls back into lifted code does it through this table, which the port registers as a pk_service_desc and the
 * module takes through a pk_service_need (pk_hle_registry.h). A module whose need fails never runs: its rows dispatch
 * as PK_HLE_UNIMPLEMENTED, naming "port.guest". There is no default table.
 *
 * The contract every provider keeps:
 *   - call(ctx, opd, args, n): calls the lifted function whose descriptor (OPD: function address, TOC) is at guest
 *     address opd, with args[0..n) in r3..r(3+n-1), and returns its r3. More than PK_GUEST_MAX_ARGS arguments, or no
 *     lifted function for the descriptor, is a fatal report (PK_GUEST_FATAL_CALL_ARGS, PK_GUEST_FATAL_CALL_MISS) and 0,
 *     with nothing called. The contract does not say what the caller's registers hold afterwards: a provider may run
 *     the callee on the caller's own block and restore nothing, so r1, r3..r10 and f1..f4 may come back changed
 *     (pk::hle::Guest keeps their entry values for arg, arg32 and f). The callee runs with r2 set to the descriptor's
 *     TOC, and with r1 and r13 of a guest thread context: on a guest thread, that thread's own r13 (its thread pointer)
 *     and a frame below the caller's r1; on a host thread (gcm.display's present or vblank thread, say), a context of
 *     the provider's own, with its own stack and thread-local block in r13, never another guest thread's. Loom can't
 *     see the register block, so each port tests this on its own provider;
 *   - gpr(ctx, r) reads r1 (the stack pointer) and r3..r10, fpr(ctx, f) reads f1..f4; set_r3 and set_f1 write the
 *     results. Another register is a fatal report (PK_GUEST_FATAL_REG) and 0, nothing written. Version 1 answered
 *     r3..r10 only: r1 is what version 2 adds, so a module can read arguments past the eighth from the stack;
 *   - mem_ok(ctx, ea, n): 1 when ea is not 0 and [ea, ea + n) lies inside the guest window and ends at or below
 *     4 GiB, else 0, with no report. A provider may also refuse the whole null page, every ea below
 *     PK_GUEST_NULL_PAGE (pk_guest_in_null_page), so that NULL plus a field offset is refused too; it then refuses
 *     those addresses in mem_ok, mem_read and mem_write alike. pk_guest_window_* refuse address 0 only;
 *   - mem_read / mem_write(ctx, ea, buf, n): raw bytes. 1 when all n bytes moved. A null ea, a range outside the
 *     window, or one whose end overflows or passes 4 GiB, is a fatal report (PK_GUEST_FATAL_MEM) and 0, and nothing
 *     is written: not the guest bytes on a write, not buf on a read. n == 0 at a valid ea is 1 and moves nothing; at a
 *     null ea or one outside the window it is refused like any other length (pk::hle::GuestMem keeps the same rule).
 *     A move is a copy of bytes, not an atomic access: whether a 4- or 8-byte move is seen whole by another thread
 *     is the provider's own matter, and nothing here asks for it;
 *   - fatal(ctx, kind, text): the port's fatal route. It may return (a test's recording double, or a port that stops
 *     the guest thread later); callers then go on with the refusal's result.
 * Every function pointer in the table must be set: the registry checks only the table's size. A test's fake provider
 * keeps the same contract, gpr(ctx, 1) included: every pk::hle::Guest view reads r1 when it is made.
 *
 * pk_guest_window_* below are the bounds a provider with a flat window (host = base + ea) uses, so every port refuses
 * the same ranges. pk_guest_call checks the argument count before the provider sees the call.
 *
 * Arguments past the eighth (the 64-bit PowerPC ELF ABI): argument i (0-based) is in r(3 + i) for i < 8; the caller's
 * parameter save area holds an 8-byte slot for every argument at r1 + 0x30 + 8 * i, so the ninth is at r1 + 0x70 and
 * the tenth at r1 + 0x78. pk::hle::Guest::arg reads them through mem_read, as a big-endian doubleword, from r1 as it
 * was when the view was made at the handler's entry: a call back into lifted code may move the live r1, but the
 * arguments stay in the import's caller's frame. In the same way the view keeps r3..r10 and f1..f4 as they were at
 * the entry, for arg(0..7), arg32 and f(1..4): a call may leave other values in them. r(n), r32(n) read the live
 * registers.
 *
 * Float arguments: in that ABI a float or double argument goes in the next FPR (f1..f13) and also takes up its own
 * parameter save area slot, whose GPR a prototyped call skips, so later integer arguments shift by one slot. arg(n)'s n
 * counts those slots, one per argument, floats included: for f(int a, double d, int b), b is arg(2) in r5. arg(n)
 * never returns a float passed in an FPR; arg(1) there is whatever r4 holds. A service reads float argument k
 * (counting float arguments only, from 1) with pk::hle::Guest::f(k), for the first four (f1..f4, the FPRs this table
 * answers). A float argument past the fourth can't be read as a float through version 2.
 *
 * C++ (below, header-only), in namespace pk::hle: GuestCaller, GuestMem (big-endian typed access, strings) and Guest
 * (one handler's view: arguments, results, memory, calls). Their own namespace keeps them apart from a port's classes
 * of the same names in namespace pk: inline members with the same names and parameters would otherwise share one
 * mangled name, and the linker would keep one copy for both, with no message. */
#ifndef PK_GUEST_H
#define PK_GUEST_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "pk_hle.h"

#ifdef __cplusplus
extern "C" {
#endif

#define PK_GUEST_SERVICE "port.guest"
#define PK_GUEST_VERSION 2u  /* 2: gpr answers r1, for arguments on the stack */
/* The registry hands a need its table only when the provider's version equals the need's (pk_service_ops), so both
 * directions of a mismatch are refused at the freeze with PK_HLE_MISS_SERVICE_VERSION: a version 1 provider for a need
 * of 2 (it refuses r1), and a version 2 provider for a need of 1. A module built on this header names PK_GUEST_VERSION,
 * from the same Loom pin as the port's provider: pk::hle::Guest reads r1 when a view is made, which only a version 2
 * provider answers. */
#define PK_GUEST_MAX_ARGS 8u /* r3..r10 */
#define PK_GUEST_REG_ARGS 8u /* arguments 0..7 in r3..r10; the rest in the caller's parameter save area */
#define PK_GUEST_ARG_AREA 0x30u /* argument i's 8-byte slot at r1 + 0x30 + 8 * i */
#define PK_GUEST_FPR_ARGS 4u    /* f1..f4: the float arguments the table answers */
#define PK_GUEST_NULL_PAGE 0x1000u /* the null page a provider may refuse whole: [0, 4 KiB) */

/* The kinds a provider's fatal hook receives. */
typedef enum pk_guest_fatal_kind {
    PK_GUEST_FATAL_CALL_MISS = 1, /* call: no lifted function for the descriptor */
    PK_GUEST_FATAL_CALL_ARGS = 2, /* call: more than PK_GUEST_MAX_ARGS arguments */
    PK_GUEST_FATAL_MEM = 3,       /* mem_read, mem_write: a null address, outside the window, or an overflowing end */
    PK_GUEST_FATAL_REG = 4,       /* gpr, fpr: a register other than r1, r3..r10 or f1..f4 */
    PK_GUEST_FATAL_SERVICE = 5    /* another service broke its contract (a provider's undefined answer) */
} pk_guest_fatal_kind;

typedef struct pk_guest_ops {
    uint64_t (*call)(pk_guest_ctx* ctx, uint32_t opd, const uint64_t* args, unsigned n);
    uint64_t (*gpr)(pk_guest_ctx* ctx, unsigned r); /* r = 1 or 3..10 */
    double (*fpr)(pk_guest_ctx* ctx, unsigned f);   /* f = 1..4 */
    void (*set_r3)(pk_guest_ctx* ctx, uint64_t v);
    void (*set_f1)(pk_guest_ctx* ctx, double v);
    int (*mem_ok)(pk_guest_ctx* ctx, uint32_t ea, uint64_t n);
    int (*mem_read)(pk_guest_ctx* ctx, uint32_t ea, void* dst, uint64_t n);
    int (*mem_write)(pk_guest_ctx* ctx, uint32_t ea, const void* src, uint64_t n);
    void (*fatal)(pk_guest_ctx* ctx, int kind, const char* text);
} pk_guest_ops;

/* "call", "call-args", "mem", "reg", "service", or "?" for another value. */
static inline const char* pk_guest_fatal_name(int kind)
{
    switch (kind) {
    case PK_GUEST_FATAL_CALL_MISS: return "call";
    case PK_GUEST_FATAL_CALL_ARGS: return "call-args";
    case PK_GUEST_FATAL_MEM: return "mem";
    case PK_GUEST_FATAL_REG: return "reg";
    case PK_GUEST_FATAL_SERVICE: return "service";
    }
    return "?";
}

/* A call through the table: more than PK_GUEST_MAX_ARGS arguments is a fatal report and 0, and the provider never sees
 * the call. */
static inline uint64_t pk_guest_call(const pk_guest_ops* ops, pk_guest_ctx* ctx, uint32_t opd, const uint64_t* args,
                                     unsigned n)
{
    if (n > PK_GUEST_MAX_ARGS) {
        char t[96];
        snprintf(t, sizeof t, "guest call of 0x%08X with %u arguments (at most %u)", opd, n, PK_GUEST_MAX_ARGS);
        ops->fatal(ctx, PK_GUEST_FATAL_CALL_ARGS, t);
        return 0;
    }
    return ops->call(ctx, opd, args, n);
}

/* The guest address of argument n's stack slot (n >= PK_GUEST_REG_ARGS) for stack pointer sp: 1 and *ea when the whole
 * 8-byte slot lies below 4 GiB, else 0 (the slot would wrap the 32-bit guest space). */
static inline int pk_guest_arg_slot(uint32_t sp, unsigned n, uint32_t* ea)
{
    const uint64_t at = (uint64_t)sp + PK_GUEST_ARG_AREA + 8ull * n;
    if (at > 0x100000000ull - 8) return 0;
    *ea = (uint32_t)at;
    return 1;
}

/* 1 when ea lies in the null page, [0, PK_GUEST_NULL_PAGE): for a provider that refuses the whole page, in mem_ok,
 * mem_read and mem_write alike (an optional check; pk_guest_window_* refuse address 0 only). */
static inline int pk_guest_in_null_page(uint32_t ea) { return ea < PK_GUEST_NULL_PAGE; }

/* A flat guest window: guest address ea is host base + ea, for ea + n <= size. */
typedef struct pk_guest_window {
    uint8_t* base;
    uint64_t size;
} pk_guest_window;

/* 1 when ea is not 0 and [ea, ea + n) lies inside the window and ends at or below 4 GiB; the ends are checked without
 * overflow. A window may be larger than the 32-bit guest space, but a guest range never wraps past 2^32. */
static inline int pk_guest_window_ok(const pk_guest_window* w, uint32_t ea, uint64_t n)
{
    if (!w || !w->base || ea == 0 || n > 0x100000000ull - ea) return 0; /* past 4 GiB: it would wrap */
    return n <= w->size && (uint64_t)ea <= w->size - n;
}

/* The bytes move only when the whole range is inside: a refusal changes nothing. 1 when moved, 0 when refused. */
static inline int pk_guest_window_read(const pk_guest_window* w, uint32_t ea, void* dst, uint64_t n)
{
    if (!pk_guest_window_ok(w, ea, n) || (n && !dst)) return 0;
    if (n) memcpy(dst, w->base + ea, (size_t)n);
    return 1;
}
static inline int pk_guest_window_write(const pk_guest_window* w, uint32_t ea, const void* src, uint64_t n)
{
    if (!pk_guest_window_ok(w, ea, n) || (n && !src)) return 0;
    if (n) memcpy(w->base + ea, src, (size_t)n);
    return 1;
}

/* The fatal text for a refused access, snprintf-style, e.g.
 *   mem_write of 32 bytes at guest 0xFFFFFFF0: outside the guest window */
static inline int pk_guest_mem_text(char* out, size_t cap, const char* op, uint32_t ea, uint64_t n)
{
    return snprintf(out, cap, "%s of %llu bytes at guest 0x%08X: %s", op, (unsigned long long)n, ea,
                    ea ? "outside the guest window" : "a null address");
}

#ifdef __cplusplus
}

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include <string>

namespace pk::hle {

using u8 = std::uint8_t;
using u16 = std::uint16_t;
using u32 = std::uint32_t;
using u64 = std::uint64_t;
using s32 = std::int32_t;

// Big-endian loads and stores on host bytes (a struct read once with GuestMem::read, then decoded).
inline u16 be_load16(const u8* p) { return u16(u16(p[0]) << 8 | p[1]); }
inline u32 be_load32(const u8* p) { return u32(p[0]) << 24 | u32(p[1]) << 16 | u32(p[2]) << 8 | p[3]; }
inline u64 be_load64(const u8* p) { return u64(be_load32(p)) << 32 | be_load32(p + 4); }
inline void be_store16(u8* p, u16 v) { p[0] = u8(v >> 8); p[1] = u8(v); }
inline void be_store32(u8* p, u32 v) { p[0] = u8(v >> 24); p[1] = u8(v >> 16); p[2] = u8(v >> 8); p[3] = u8(v); }
inline void be_store64(u8* p, u64 v) { be_store32(p, u32(v >> 32)); be_store32(p + 4, u32(v)); }

// A table taken from a need's slot is never NULL when a row runs; a NULL one is a port bug (a module using a service
// it did not declare), so it traps rather than guess. __builtin_trap is a clang (and GCC) builtin: Loom builds with
// clang everywhere, clang-cl on Windows.
inline const pk_guest_ops* guest_ops_or_trap(const void* ops)
{
    if (!ops) __builtin_trap();
    return static_cast<const pk_guest_ops*>(ops);
}

// Calls into lifted code: r3..r10 in, r3 out (pk_guest_call). More than eight arguments is a fatal report and 0.
class GuestCaller {
public:
    GuestCaller(const pk_guest_ops* ops, pk_guest_ctx* ctx) : ops_(guest_ops_or_trap(ops)), ctx_(ctx) {}
    u64 call(u32 opd, std::initializer_list<u64> args) const
    {
        return pk_guest_call(ops_, ctx_, opd, args.begin(), unsigned(args.size()));
    }

private:
    const pk_guest_ops* ops_;
    pk_guest_ctx* ctx_;
};

// Guest memory through the table. ok() asks without a report. read, write, fill and the typed accessors go through
// mem_read and mem_write: a refused range is the provider's fatal report, false (or 0), and nothing written. A range
// is checked whole before any byte moves. A range that would end past 4 GiB is refused here, by name, before the
// provider sees it, whatever the provider's own bounds. Zero bytes follow the provider's rule: true at a valid
// address, the mem fatal and false at a null address or one outside the window. Every move is one mem_read or
// mem_write call (fill: one per 256-byte piece), so w32 and w64 hand the provider their 4 or 8 bytes in one piece; that
// is not an atomic store. There is no atomic word access yet, for a word other threads poll.
class GuestMem {
public:
    GuestMem(const pk_guest_ops* ops, pk_guest_ctx* ctx) : ops_(guest_ops_or_trap(ops)), ctx_(ctx) {}

    bool ok(u32 ea, u64 n) const { return ops_->mem_ok(ctx_, ea, n) != 0; }
    bool read(u32 ea, void* dst, u64 n) const
    {
        if (wraps(ea, n)) return refuse("read", ea, n);
        return ops_->mem_read(ctx_, ea, dst, n) != 0;
    }
    bool write(u32 ea, const void* src, u64 n) const
    {
        if (wraps(ea, n)) return refuse("write", ea, n);
        return ops_->mem_write(ctx_, ea, src, n) != 0;
    }
    // n bytes of v, written in pieces after the whole range is checked: never a partial fill.
    bool fill(u32 ea, u8 v, u64 n) const
    {
        if (wraps(ea, n)) return refuse("fill", ea, n);
        if (!ok(ea, n)) return refuse("fill", ea, n);
        if (n == 0) return true;
        u8 piece[256];
        std::memset(piece, v, sizeof piece);
        for (u64 done = 0; done < n;) {
            const u64 k = n - done < sizeof piece ? n - done : sizeof piece;
            if (!ops_->mem_write(ctx_, u32(ea + done), piece, k)) return false;
            done += k;
        }
        return true;
    }

    // A NUL-terminated guest string of at most cap bytes (cap excludes the NUL). Empty for a null or outside ea; it
    // stops at the NUL, at cap or at the window's end, and reports nothing.
    std::string str(u32 ea, u32 cap) const
    {
        std::string out;
        for (u32 i = 0; i < cap; i++) {
            const u32 at = u32(ea + i);
            char c = 0;
            if (at < ea || !ok(at, 1) || !ops_->mem_read(ctx_, at, &c, 1) || !c) break;
            out.push_back(c);
        }
        return out;
    }
    // s in a fixed field of cap bytes: cut to cap - 1, a NUL, the rest zero, in one write. False when cap is 0; a
    // refused field is a fatal report and false, before the field is made on the host.
    bool put_str(u32 ea, const std::string& s, u32 cap) const
    {
        if (cap == 0) return false;
        if (wraps(ea, cap) || !ok(ea, cap)) return refuse("put_str", ea, cap);
        std::string field(cap, '\0');
        std::memcpy(&field[0], s.data(), s.size() < cap ? s.size() : cap - 1);
        return write(ea, field.data(), cap);
    }

    // Big-endian typed access. A refused read is a fatal report and 0.
    u8 r8(u32 ea) const { u8 b[1] = {0}; return read(ea, b, 1) ? b[0] : 0; }
    u16 r16(u32 ea) const { u8 b[2] = {0}; return read(ea, b, 2) ? be_load16(b) : 0; }
    u32 r32(u32 ea) const { u8 b[4] = {0}; return read(ea, b, 4) ? be_load32(b) : 0; }
    u64 r64(u32 ea) const { u8 b[8] = {0}; return read(ea, b, 8) ? be_load64(b) : 0; }
    float rf32(u32 ea) const { u32 v = r32(ea); float f; std::memcpy(&f, &v, 4); return f; }
    double rf64(u32 ea) const { u64 v = r64(ea); double d; std::memcpy(&d, &v, 8); return d; }
    bool w8(u32 ea, u8 v) const { return write(ea, &v, 1); }
    bool w16(u32 ea, u16 v) const { u8 b[2]; be_store16(b, v); return write(ea, b, 2); }
    bool w32(u32 ea, u32 v) const { u8 b[4]; be_store32(b, v); return write(ea, b, 4); }
    bool w64(u32 ea, u64 v) const { u8 b[8]; be_store64(b, v); return write(ea, b, 8); }
    bool wf32(u32 ea, float f) const { u32 v; std::memcpy(&v, &f, 4); return w32(ea, v); }
    bool wf64(u32 ea, double d) const { u64 v; std::memcpy(&v, &d, 8); return w64(ea, v); }

    // The provider's MEM fatal for a range the module already found bad with ok(), say one of several out-parameters
    // checked before any is written: one report naming op, ea and n, nothing written, and false.
    bool refuse(const char* op, u32 ea, u64 n) const
    {
        char t[128];
        pk_guest_mem_text(t, sizeof t, op, ea, n);
        ops_->fatal(ctx_, PK_GUEST_FATAL_MEM, t);
        return false;
    }

private:
    // [ea, ea + n) would end past 4 GiB, wrapping to low guest addresses.
    static bool wraps(u32 ea, u64 n) { return n > 0x100000000ull - ea; }
    const pk_guest_ops* ops_;
    pk_guest_ctx* ctx_;
};

// One handler's view of its call: arguments (arg, arg32: r3..r10, then the stack) and float arguments f1..f4 (f),
// results in r3 and f1, memory and calls back into lifted code. arg(n) is argument n (0-based) wherever the ABI puts
// it. The view takes r1, r3..r10 and f1..f4 once, when it is made: a call back into lifted code may leave other
// values in any of them (the provider's call need not restore them), so arg(n) and f(k) always answer the entry
// values, and arg(n) for n >= 8 reads from the entry r1's frame, where the import's caller put it. r(n) and r32(n)
// read the live registers. A handler makes its view first, before any call into lifted code, and passes it (or
// copies, which keep the same entry values) on; a view made after a callback would take what the callback left.
// Making a view reads r1, which a version 1 provider refuses: this helper needs port.guest version 2.
class Guest {
public:
    Guest(const void* ops, pk_guest_ctx* ctx)
        : ops_(guest_ops_or_trap(ops)), ctx_(ctx), sp_(u32(ops_->gpr(ctx_, 1)))
    {
        for (unsigned i = 0; i < PK_GUEST_REG_ARGS; i++) args_[i] = ops_->gpr(ctx_, 3 + i);
        for (unsigned k = 0; k < PK_GUEST_FPR_ARGS; k++) fargs_[k] = ops_->fpr(ctx_, 1 + k);
    }
    // The live registers, not the entry values: after a call into lifted code they hold what it left.
    u64 r(unsigned n) const { return ops_->gpr(ctx_, n); }
    u32 r32(unsigned n) const { return u32(ops_->gpr(ctx_, n)); }
    // Argument n: the entry r(3 + n) for n < 8; from the ninth on, the full big-endian doubleword of its slot in the
    // caller's parameter save area (r1 + 0x30 + 8 * n), read through mem_read. r1 is the entry r1 the view took when
    // it was made, its low word, as r32 takes a pointer from a register. A slot outside the guest window, or past
    // 4 GiB, is the provider's mem fatal naming the argument and its offset, and 0. n counts parameter save area
    // slots, one per argument, floats included; a float passed in an FPR is not read here (f(k) reads it).
    u64 arg(unsigned n) const
    {
        if (n < PK_GUEST_REG_ARGS) return args_[n]; // the entry r3..r10, never the live registers
        const u32 sp = sp_; // the entry r1, never the live register
        char what[64];
        std::snprintf(what, sizeof what, "stack argument %u at r1+0x%llX", n,
                      (unsigned long long)(PK_GUEST_ARG_AREA + 8ull * n));
        u32 ea = 0;
        if (!pk_guest_arg_slot(sp, n, &ea)) {
            char t[128];
            std::snprintf(t, sizeof t, "%s with r1 0x%08X: the slot is past the 32-bit guest space", what, sp);
            ops_->fatal(ctx_, PK_GUEST_FATAL_MEM, t);
            return 0;
        }
        const GuestMem m = mem();
        if (!m.ok(ea, 8)) return m.refuse(what, ea, 8), 0;
        u8 b[8] = {0};
        return m.read(ea, b, 8) ? be_load64(b) : 0;
    }
    // Argument n as a 32-bit guest pointer or word: its low 32 bits, as r32 truncates a register.
    u32 arg32(unsigned n) const { return u32(arg(n)); }
    // Float argument k (1-based, counting float arguments only) for k = 1..4: the entry f1..f4. Another k goes to the
    // provider, whose reg fatal refuses it.
    double f(unsigned n) const { return n >= 1 && n <= PK_GUEST_FPR_ARGS ? fargs_[n - 1] : ops_->fpr(ctx_, n); }
    void ret(u64 v) const { ops_->set_r3(ctx_, v); }
    void ret_s32(s32 v) const { ops_->set_r3(ctx_, u64(std::int64_t(v))); } // sign-extended, as the ABI returns it
    void ret_f(double v) const { ops_->set_f1(ctx_, v); }
    void fatal(int kind, const char* text) const { ops_->fatal(ctx_, kind, text); } // the port's fatal route
    GuestMem mem() const { return GuestMem(ops_, ctx_); }
    GuestCaller caller() const { return GuestCaller(ops_, ctx_); }

private:
    const pk_guest_ops* ops_;
    pk_guest_ctx* ctx_;
    u32 sp_;                       // r1's low word when the view was made: the import's entry frame
    u64 args_[PK_GUEST_REG_ARGS];  // r3..r10 when the view was made
    double fargs_[PK_GUEST_FPR_ARGS]; // f1..f4 when the view was made
};

} // namespace pk::hle
#endif
#endif
