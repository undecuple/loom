/* addons/port_kit/native/spurs/pk_lockline.h
 *
 * Striped line locks: the one lock the SPU stopgap's lock-line stores and a port's PPU runtime share, so that a
 * 128-byte guest line can be updated all or nothing against the PPU's reserved stores (stwcx, stdcx) and against
 * readers that need a whole update.
 *
 * A guest line is 128 bytes (EA >> 7). Lines map onto PK_LOCKLINE_STRIPES (256) stripes by a fixed multiplicative
 * hash of EA >> 7 (pk_lockline_stripe); every EA inside one line maps to the same stripe, and several lines may share a
 * stripe. A stripe is a plain host mutex.
 *
 * Who takes the stripe of a line, around what:
 *   - the SPU stopgap (pk_stopgap.cpp), around every PUTLLC: the whole-line compare with the GETLLAR snapshot and the
 *     stores (each changed doubleword by io->atomic_cas_be64, or the one changed word by io->atomic_cas_be32);
 *   - a port's PPU runtime, around the compare-and-swap of every stwcx and stdcx (not across lwarx..stwcx: the
 *     reservation itself is never held as a lock);
 *   - any reader that needs a multi-doubleword update whole (a consumer reading or clearing several job slots of one
 *     line), around its reads and its writes.
 *
 * What a reader that does not take the stripe sees: every doubleword the stopgap stores is stored by one 64-bit
 * compare-and-swap, so a single aligned doubleword (one 8-byte job header) is never seen half written. An update of
 * several doublewords may be seen part done; a reader that must not see that takes the stripe.
 *
 * A writer that does not take the stripe (a plain store, or a stwcx that skips it) breaks all-or-nothing for the lines
 * it writes: the stopgap reports a multi-doubleword PUTLLC that finds such a store part way through as fatal (it
 * cannot undo the doublewords already stored), and a single doubleword or word simply fails its PUTLLC.
 *
 * Lock order (no deadlock): hold at most ONE stripe at a time, never nest. While holding it, do only the guest-memory
 * accesses of that one line (no other stripe, no blocking on another thread, no guest code, no job submission). A
 * second acquire on a thread that already holds a stripe prints a named message and traps, so a broken caller fails at once
 * instead of deadlocking later. The stripe is never held across a PPU reservation (lwarx/ldarx to stwcx/stdcx).
 *
 * C header (usable from C and C++); pk_lockline.cpp implements it. */
#ifndef PK_LOCKLINE_H
#define PK_LOCKLINE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PK_LOCKLINE_LINE 128u
#define PK_LOCKLINE_STRIPES 256u

/* The stripe of the line holding `ea`: 0 .. PK_LOCKLINE_STRIPES - 1. */
uint32_t pk_lockline_stripe(uint64_t ea);
/* Take / release the stripe of the line holding `ea` (blocking). Release with any EA of the same line. */
void pk_lockline_acquire(uint64_t ea);
void pk_lockline_release(uint64_t ea);
/* Non-zero while this thread holds a stripe (for asserts in callers). */
int pk_lockline_held(void);

#ifdef __cplusplus
}
#endif
#endif
