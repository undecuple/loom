/* ppu_setjmp.h -- host frames for guest setjmp/longjmp (KZ3 patch 1116, spu round 101).
 *
 * A lifted function cannot leave its host frame, so a lifted guest longjmp restores the guest registers from
 * the jmp_buf and then RETURNS to its lifted caller (on the console it never returns). The lifter's
 * --setjmp/--longjmp marks fix that in the generated code:
 *   - every `bl` to a function marked setjmp becomes PPU_SJ_CALL: a host setjmp is taken first and recorded
 *     on this thread under the guest jmp_buf address (r3 rounded up to 16, as the PS3 libc setjmp does), the
 *     guest r1 and the host frame;
 *   - a function marked longjmp is emitted as <name>__ljbody plus a wrapper <name> that runs the body (guest
 *     registers restored, r3 = the longjmp value) and calls ppu_sj_longjmp, which host-longjmps to the record
 *     of that jmp_buf. Control lands back at the call site, which goes on with the lifted code after the `bl`
 *     with r3 != 0, as on the console.
 *   - no record (or KZ3_LJMP=0): the longjmp returns as before and logs it.
 * The host jump is the frameless form on MinGW x64 (_setjmp(buf, NULL): longjmp restores registers only, no
 * RtlUnwindEx over lifted frames; same reason as SPU_SETJMP, patch 1099), _setjmp/_longjmp (no signal mask)
 * elsewhere. Host frames between the setjmp site and the longjmp run no cleanups, as with the guest's own
 * longjmp; the runtime's per-thread counters a skipped frame leaves (ps3_indirect_call dispatch depth, vcall sp)
 * are restored at the landing. */
#ifndef PPU_SETJMP_H
#define PPU_SETJMP_H

#include <setjmp.h>
#include <stdint.h>

#if defined(_WIN64) && defined(__MINGW64__)
/* sibling-port patch 7066: the frameless jump without the CRT (its longjmp refuses Frame == 0 under CFG on Windows). */
#  include "../platform/host_jmp_win64.h"
#  define PPU_SJ_HOST_SETJMP(b)    rc_host_setjmp(b)
#  define PPU_SJ_HOST_LONGJMP(b, v) rc_host_longjmp((b), (v))
#elif defined(_WIN32)
#  define PPU_SJ_HOST_SETJMP(b)    setjmp(b)
#  define PPU_SJ_HOST_LONGJMP(b, v) longjmp((b), (v))
#else
#  define PPU_SJ_HOST_SETJMP(b)    _setjmp(b)
#  define PPU_SJ_HOST_LONGJMP(b, v) _longjmp((b), (v))
#endif

#if defined(_MSC_VER) && !defined(__clang__)
#  include <intrin.h>
#  define PPU_SJ_FRAME() _AddressOfReturnAddress()
#else
#  define PPU_SJ_FRAME() __builtin_frame_address(0)
#endif

#ifndef PPU_SJ_MAX
#  define PPU_SJ_MAX 64   /* live setjmp records per thread (Lua: one per nested pcall) */
#endif

struct ppu_context;

typedef struct ppu_sj_rec {
    jmp_buf   hb;          /* host frame of the call site */
    uint32_t  jb;          /* guest jmp_buf, (r3 + 15) & ~15; 0 = free slot */
    uint32_t  raw_jb;      /* r3 at the call */
    uint64_t  r1;          /* guest r1 at the call (= the r1 setjmp saves) */
    uintptr_t key;         /* host stack the record belongs to (ppu_sj_stack_key) */
    uintptr_t hframe;      /* host frame address of the lifted caller */
    int       depth0, vsp0;/* ps3_indirect_call dispatch depth, vcall sp at the call */
    uint32_t  site;        /* guest address of the `bl` */
    int32_t   status_off;  /* -1, or the offset from raw_jb of a status word the log prints (Lua: 0x220) */
} ppu_sj_rec;

#ifdef __cplusplus
extern "C" {
#endif
/* Record the call site; NULL = no record (switch off, or PPU_SJ_MAX live records): plain call. */
ppu_sj_rec* ppu_sj_push(struct ppu_context* ctx, uint32_t site, int32_t status_off, void* hframe);
/* At a landing: restores the runtime counters of the record being landed on, counts and logs. */
void ppu_sj_landed(struct ppu_context* ctx);
/* Called by a lifted longjmp's wrapper after its body: jb_arg = r3 at the longjmp's entry. Does not return when
 * a record matches; returns (old behaviour) otherwise. */
void ppu_sj_longjmp(struct ppu_context* ctx, uint64_t jb_arg);
/* Host stack identity: a coroutine layer that runs guest code on several host stacks of one thread (and is not
 * Windows fibers, which the default key follows through the TEB stack base) sets this to name the current one. */
extern uintptr_t (*ppu_sj_stack_key_fn)(void);
/* Counters (any thread): landings, longjmps with no record, pushes refused (table full). */
unsigned long long ppu_sj_stat(int which);
#ifdef __cplusplus
}
#endif

/* The call-site form the lifter emits for `bl <setjmp>`. The host setjmp must be in the lifted caller's own
 * frame, hence a macro. The guest state lives in *ctx and is not cached across the call by the lifted code
 * (its _cs_ entry copies do not change after the prologue), so nothing is lost by the host jump. */
#define PPU_SJ_CALL(ctx, fn, site, soff) do {                                              \
        ppu_sj_rec* _sj_r = ppu_sj_push((ctx), (site), (soff), PPU_SJ_FRAME());        \
        if (!_sj_r) { fn(ctx); break; }                                                    \
        if (PPU_SJ_HOST_SETJMP(_sj_r->hb) == 0) fn(ctx);                                   \
        else ppu_sj_landed(ctx);                                                           \
    } while (0)

#endif /* PPU_SETJMP_H */
