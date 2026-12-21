/* addons/port_kit/native/spurs/pk_job.h
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * Native job ABI for route B ports (KZ3 first, KZ2 reuses). A former SPU job or SPURS task becomes a plain C/C++
 * function that the native job manager calls on a host worker thread. There is no SPU model behind it: no local store,
 * no channels, no MFC, no mailboxes, no interrupts, no SPURS kernel. A body reads its parameter block and constant
 * tables as plain bytes, moves guest data with copies through `pk_job_io` (DMA as memcpy), and performs its completion
 * side effects (work counters, event flags, successor jobs) through the same table, exactly as the SPU job did.
 *
 * Who provides what:
 *   - the native job manager (spurs/) owns the worker pool, builds `pk_job_args`, and gives every body the same
 *     `pk_job_io` over guest memory (port_kit/native/vm) and its native synchronisation objects;
 *   - the title registers its bodies once at start (`pk_jobs_register`, pk_job_registry.h), keyed by a title-defined
 *     32-bit key (KZ3 uses its image numbering: 2 = policy module, 30 + n = SPU ELF n, 200 + n = job module n);
 *   - the developer harness (devjobs/) calls the same bodies over a recorded guest memory to gate them bit-exact.
 *
 * Bodies are reentrant (several workers may run the same body at once on different parameter blocks) and never block
 * on another job except through `io->submit` and the completion objects the job protocol already uses.
 *
 * Header is C (usable from C and C++), no dependencies beyond <stdint.h>/<stddef.h>. */
#ifndef PK_JOB_H
#define PK_JOB_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PK_JOB_ABI_VERSION 1u

/* Return codes of a body (and of pk_jobs_run). Anything but PK_JOB_OK is fatal for the frame: the manager reports
 * the job key, the code and the body's log line, and stops (there is no fallback to an interpreter or a lifted body). */
typedef enum pk_job_status {
    PK_JOB_OK = 0,
    PK_JOB_EINVAL = 1,       /* parameter block out of the body's documented range (sizes, alignment, counts) */
    PK_JOB_EIO = 2,          /* a guest memory copy or atomic failed (address outside mapped guest memory) */
    PK_JOB_EDATA = 3,        /* input data is invalid (e.g. a corrupt deflate stream, a size mismatch the SPU code asserts) */
    PK_JOB_ENOJOB = 4,       /* pk_jobs_run: no body registered for the key (a "missing native job" report) */
    PK_JOB_EUNSUPPORTED = 5, /* a mode the body does not implement yet; the log names it */
    PK_JOB_EPROTO = 6        /* a completion-protocol error the SPU code asserts (e.g. a work counter already at 0) */
} pk_job_status;

/* Body flags (pk_job_desc.flags). */
#define PK_JOB_F_NATIVE 0x1u  /* a native rewrite, gated bit-exact against its reference */
#define PK_JOB_F_STOPGAP 0x2u /* a translated SPU body run as a plain function (project decision 2026-12-20: stopgap only, must be
                               * replaced by a native body before M3); the M3 check fails while any is registered */
#define PK_JOB_F_NULL 0x4u    /* M0 null body: completion protocol only, no data output */
#define PK_JOB_F_TASK 0x8u    /* a former SPURS task (task runner) rather than a job-list job */
#define PK_JOB_F_NULL_ZERO 0x10u /* a placeholder that zeroes the job's declared outputs, then completes
                                  * (spurs/pk_null_zero.h); like STOPGAP, the M3 check fails while any is registered */
/* Every placeholder flag: pk_jobs_count_flags(PK_JOB_F_PLACEHOLDERS) must be 0 before a port's whole-campaign
 * milestone (M3) closes. */
#define PK_JOB_F_PLACEHOLDERS (PK_JOB_F_STOPGAP | PK_JOB_F_NULL_ZERO)

struct pk_job_submit; /* successor submission: defined by the native job manager (spurs/pk_job_manager.h, not yet) */

/* Guest memory and completion services. Every function returns 0 on success and non-zero on failure (the body then
 * returns PK_JOB_EIO or PK_JOB_EPROTO). Addresses are guest effective addresses; data is moved as bytes, in guest
 * (big-endian) byte order: bodies convert with spu_rt/pk_be.h. */
typedef struct pk_job_io {
    void* user;
    /* DMA as copies. Sizes are any byte count (no 16-byte rules: those were the MFC's, which is gone). */
    int (*get)(void* user, void* dst, uint64_t ea, uint32_t size);
    int (*put)(void* user, uint64_t ea, const void* src, uint32_t size);
    /* Compare-and-swap of a big-endian u32 in guest memory (a host CAS on the guest word, which is what the SPU's
     * lock-line reservation protected). *old receives the value seen; the store happened iff *old == expect. */
    int (*atomic_cas_be32)(void* user, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old);
    /* SPURS event flag set (the flag object at `ea` is owned by the native manager), as the SPU's set did. */
    int (*event_flag_set)(void* user, uint64_t ea, uint16_t bits);
    /* Queue a successor job through the native manager (join barriers that chain jobs). May be NULL until the
     * manager exists; a body that needs it returns PK_JOB_EUNSUPPORTED when it is NULL. */
    int (*submit)(void* user, const struct pk_job_submit* s);
    /* One diagnostic line (no newline). May be NULL. */
    void (*log)(void* user, const char* msg);
    /* Compare-and-swap of a big-endian u64 at an 8-byte aligned guest address, as one host 64-bit CAS (what a PPU
     * stdcx does). *old receives the value seen; the store happened iff *old == expect. Added after the others so
     * existing initialisers still compile; may be NULL, and the stopgap then refuses lock-line stores that change
     * more than one word (spurs/pk_lockline.h). */
    int (*atomic_cas_be64)(void* user, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old);
    /* TEST BUILDS ONLY: a decrementer from a test source instead of the host clock, so a replay can serve the values
     * a capture read (devjobs/pk_memio.h serves a record's "in.dec"). dec_read gives the value of one SPU_RdDec read;
     * dec_write sees each SPU_WrDec value. Each returns 0, or nonzero to refuse, and the stopgap then reports a fatal
     * naming the read or write. Both NULL is the normal case. The stopgap honours them only when pk_stopgap.cpp is
     * built with PK_SG_TEST_DECREMENTER. In any other build, an io with either one set is refused at pk_sg_begin with
     * a named fatal, so a test source can't reach a player build unnoticed. Added last so existing initialisers still
     * compile. */
    int (*dec_read)(void* user, uint32_t* value);
    int (*dec_write)(void* user, uint32_t value);
} pk_job_io;

/* Constant tables a body needs from the player's executable (tap tables, shuffle constants, coefficient rows).
 * They are extracted at local build time from the player's own EBOOT into a generated, untracked blob; never
 * written into tracked source. NULL when the body needs none. */
typedef struct pk_job_consts {
    const uint8_t* data; /* guest byte order, as in the image */
    uint32_t size;
} pk_job_consts;

typedef struct pk_job_args {
    uint32_t key;                /* the registry key the manager dispatched */
    const uint8_t* params;       /* parameter block bytes, guest byte order (job descriptor, queue element ...) */
    uint32_t params_size;
    const pk_job_consts* consts; /* may be NULL */
    void* scratch;               /* host scratch of at least desc->scratch_size bytes, owned by the worker */
    uint32_t scratch_size;
} pk_job_args;

typedef int (*pk_job_body_fn)(const pk_job_args* args, const pk_job_io* io);

typedef struct pk_job_desc {
    uint32_t abi;           /* PK_JOB_ABI_VERSION */
    uint32_t key;           /* title tag << 24 | local id (tags: lift/spu/titles.json); unique; printed tt:llllll */
    const char* name;       /* job name, e.g. "EdgeZlib.Inflate", "Snd.Mixer" */
    const char* image;      /* the title's image name the body replaces (tooling and reports only), may be NULL */
    pk_job_body_fn body;
    uint32_t params_size;   /* exact parameter block size the body expects, 0 = any */
    uint32_t scratch_size;  /* scratch the worker must supply */
    uint32_t consts_size;   /* exact constant blob size, 0 = none */
    uint32_t flags;         /* PK_JOB_F_* */
} pk_job_desc;

/* Completion helpers shared by bodies (pk_job_registry.cpp). */

/* Decrement a big-endian u32 work-to-do counter at `ea` (0 = no counter). A counter already at 0 is the SPU code's
 * assert ("Attempted to decrement a work-to-do counter already at zero"): PK_JOB_EPROTO, the word is left at 0. */
int pk_job_counter_dec(const pk_job_io* io, uint64_t ea);
/* Set event flag bits (ea 0 = none). */
int pk_job_event_set(const pk_job_io* io, uint64_t ea, uint16_t bits);
/* printf-style log through io->log (no-op when NULL). */
void pk_job_logf(const pk_job_io* io, const char* fmt, ...)
#if defined(__GNUC__)
    __attribute__((format(printf, 2, 3)))
#endif
    ;

#ifdef __cplusplus
}
#endif
#endif
