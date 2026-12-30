/* addons/port_kit/native/spurs/pk_stopgap.h
 *
 * The SPU stopgap adapter: runs a translated SPU job body as a plain pk_job body (flag PK_JOB_F_STOPGAP) until its
 * native rewrite passes its bit-exact gate (kz3-godot docs/interface-decisions.md item 13). Each stopgap job's entry
 * is deleted when that job's native body passes the devjobs gate; pk_jobs_list_flags(PK_JOB_F_STOPGAP) lists the rest.
 *
 * A narrow form, widened by interface decision 18 and its lock-line follow-up. There is no SPU channel model, no MFC queue, no tag groups, no
 * stall model, no signals, no events, no interrupts, no timing model, no SPURS kernel, no blocking and no interpreter,
 * and nothing falls back to one. Everything below is synchronous: a command is complete when its write returns.
 *
 * Two entries:
 *   - hand-wrapped bodies call pk_sg_get / pk_sg_put / pk_sg_getl / pk_sg_putl on a local-store-sized host buffer
 *     (pk_sg_run below); a refused copy returns non-zero and the body returns the pk_sg_end status;
 *   - lifted bodies (ps3recomp SPU lifts, which reach the outside only through spu_rdch / spu_wrch / spu_rchcnt) run
 *     through pk_stopgap_lifted.hpp, whose per-title forwarding functions call pk_sg_rdch / pk_sg_wrch / pk_sg_rchcnt
 *     here. A fatal report there leaves the lifted code at once (longjmp back to the entry).
 *
 * What a body may do (channel numbers and MFC opcodes are the CBEA's):
 *   wrch MFC_LSA, MFC_EAH, MFC_EAL, MFC_Size, MFC_TagID   name the next command
 *   wrch MFC_Cmd GET/GETB/GETF, PUT/PUTB/PUTF             ONE synchronous copy, LS <-> guest, allow-list checked,
 *                                                         at most 16 KiB
 *   wrch MFC_Cmd GETL/GETLB/GETLF, PUTL/PUTLB/PUTLF       the list at LS EAL (Size bytes of 8-byte big-endian elements
 *                                                         {bit 31 stall-and-notify, bits 14:0 size; EA low}, EA high
 *                                                         from EAH) copied element by element at once, each element
 *                                                         checked separately; the LS address per element is the
 *                                                         running LS address's 16-byte base plus the element EA's low
 *                                                         4 bits, advanced by the size rounded up to 16 (CBEA rule)
 *   wrch MFC_Cmd GETLLAR                                  the 128-byte guest line at EA (128-aligned; LSA 128-aligned;
 *                                                         allow-list READ) copied into LS and kept as the reservation
 *                                                         snapshot; atomic status GETLLAR (4)
 *   wrch MFC_Cmd PUTLLC                                   the 128 bytes at LSA stored to the reserved line, all or
 *                                                         nothing (allow-list READ and WRITE), under the line's stripe
 *                                                         (pk_lockline.h). It fails (atomic status PUTLLC, 1) without a
 *                                                         reservation on that line or when the guest line no longer
 *                                                         equals the snapshot. Otherwise, by what changed against the
 *                                                         snapshot: nothing is success; one 32-bit word is stored with
 *                                                         io->atomic_cas_be32; otherwise each changed aligned doubleword
 *                                                         is stored with io->atomic_cas_be64, in address order. A CAS
 *                                                         that sees another value before anything was stored is a lost
 *                                                         reservation (status 1); after a doubleword was stored it is a
 *                                                         FATAL report (a writer skipped the stripe; nothing is undone).
 *                                                         No atomic_cas_be64 in the io and more than one word changed:
 *                                                         FATAL. The reservation ends either way.
 *   rdch MFC_RdAtomicStat                                 the pending atomic status bits, then cleared (spu_mfcio.h:
 *                                                         PUTLLC 1 = failed, PUTLLUC 2, GETLLAR 4); fatal with none
 *                                                         pending (the hardware would stall for ever)
 *   wrch MFC_Cmd BARRIER, EIEIO, SYNC                     nothing to do: every copy is already complete
 *   wrch MFC_WrTagMask, MFC_WrTagUpdate                   accepted and ignored
 *   rdch MFC_RdTagStat, MFC_RdListStallStat               the constant 0xFFFFFFFF ("complete")
 *   rdch SPU_RdDec                                        a host count at the SPU timebase (79.8 MHz) from a steady
 *                                                         clock since pk_sg_begin, counting DOWN from 0xFFFFFFFF and
 *                                                         wrapping like the hardware decrementer (start - now = elapsed);
 *                                                         in a PK_SG_TEST_DECREMENTER build with io->dec_read set, the
 *                                                         test source's value (fatal when it refuses)
 *   wrch SPU_WrDec                                        ignored; in a PK_SG_TEST_DECREMENTER build with
 *                                                         io->dec_write set, passed to it (fatal when it refuses)
 *   wrch channel 69 (bookmark)                            accepted and ignored
 *   rdch SPU_RdMachStat                                   0
 *   the print port: wrch SPU_WrOutMbox (data1), then wrch SPU_WrOutIntrMbox (port << 24 | data0), then rdch
 *                   SPU_RdInMbox, which answers 0; one io->log line per print (job, key tt:llllll, port, data0, data1).
 *                   Any other order, a mailbox read outside that exchange, or an exchange left unfinished at
 *                   pk_sg_end is fatal.
 *   rchcnt                                                1 for the channels above (MFC_Cmd: 16, a free queue;
 *                                                         MFC_RdAtomicStat: 1 only with a status pending;
 *                                                         SPU_RdInMbox: 1 only inside a print exchange, else fatal)
 * Everything else is a fatal report naming the job and the channel or command: signal notify, events and interrupts,
 * PUTLLUC and PUTQLLUC, SNDSIG, stall acknowledgements, a list element with stall-and-notify set, and unknown channels
 * or commands. With PK_STOPGAP_TRACE=1, stored PUTLLCs are counted by class (none: nothing changed; word: one word;
 * doubleword: words in one aligned doubleword; line: more than one doubleword) with the failed ones, and the counts
 * logged at pk_sg_end.
 *
 * Allow-list: the descriptor's static ranges, intersected with the ranges its optional callback derives from the
 * parameter block (both present: every pairwise overlap, rights ANDed; one present: that one; neither: nothing is
 * allowed). Every byte of a copy must be allowed with each right it needs, read and write looked up on their own:
 * ranges that overlap or touch count as one.
 * The list may be as long as PK_SG_RANGES_LIMIT; it is sorted once per call and searched by halves. With
 * PK_STOPGAP_TRACE=1 in the environment, the effective list is logged once per job key. */
#ifndef PK_STOPGAP_H
#define PK_STOPGAP_H

#include "pk_job.h"

#include <setjmp.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PK_SG_READ 0x1u
#define PK_SG_WRITE 0x2u
#define PK_SG_MAX_RANGES 32u       /* the room a range callback's first call offers, not a limit on the list */
#define PK_SG_RANGES_LIMIT 65536u  /* the longest list: a job cannot name more places than its LS has words */
#define PK_SG_MAX_DMA 16384u /* one MFC command or list element moves at most 16 KiB */
#define PK_SG_TAGS_COMPLETE 0xFFFFFFFFu

/* CBEA channel numbers (all of them, so a fatal report can name any). */
enum {
    PK_SPU_RdEventStat = 0, PK_SPU_WrEventMask = 1, PK_SPU_WrEventAck = 2, PK_SPU_RdSigNotify1 = 3,
    PK_SPU_RdSigNotify2 = 4, PK_SPU_WrDec = 7, PK_SPU_RdDec = 8, PK_MFC_WrMSSyncReq = 9, PK_SPU_RdEventMask = 11,
    PK_MFC_RdTagMask = 12, PK_SPU_RdMachStat = 13, PK_SPU_WrSRR0 = 14, PK_SPU_RdSRR0 = 15, PK_MFC_LSA = 16,
    PK_MFC_EAH = 17, PK_MFC_EAL = 18, PK_MFC_Size = 19, PK_MFC_TagID = 20, PK_MFC_Cmd = 21, PK_MFC_WrTagMask = 22,
    PK_MFC_WrTagUpdate = 23, PK_MFC_RdTagStat = 24, PK_MFC_RdListStallStat = 25, PK_MFC_WrListStallAck = 26,
    PK_MFC_RdAtomicStat = 27, PK_SPU_WrOutMbox = 28, PK_SPU_RdInMbox = 29, PK_SPU_WrOutIntrMbox = 30,
    PK_SPU_WrBookmark = 69
};
/* MFC_RdAtomicStat bits (spu_mfcio.h). */
#define PK_SG_ATOMIC_PUTLLC_FAILED 0x1u
#define PK_SG_ATOMIC_PUTLLUC 0x2u
#define PK_SG_ATOMIC_GETLLAR 0x4u
#define PK_SG_LINE 128u
#define PK_SG_DEC_HZ 79800000u /* the SPU timebase */
/* PUTLLC classes (pk_stopgap.putllc_count). */
enum { PK_SG_PUTLLC_NONE = 0, PK_SG_PUTLLC_WORD = 1, PK_SG_PUTLLC_DOUBLEWORD = 2, PK_SG_PUTLLC_LINE = 3,
       PK_SG_PUTLLC_FAILED = 4, PK_SG_PUTLLC_CLASSES = 5 };
/* CBEA MFC command opcodes the adapter translates, plus the atomics and SNDSIG it names when refusing them. */
enum {
    PK_MFC_PUT = 0x20, PK_MFC_PUTB = 0x21, PK_MFC_PUTF = 0x22, PK_MFC_PUTL = 0x24, PK_MFC_PUTLB = 0x25,
    PK_MFC_PUTLF = 0x26, PK_MFC_GET = 0x40, PK_MFC_GETB = 0x41, PK_MFC_GETF = 0x42, PK_MFC_GETL = 0x44,
    PK_MFC_GETLB = 0x45, PK_MFC_GETLF = 0x46, PK_MFC_SNDSIG = 0xA0, PK_MFC_PUTLLUC = 0xB0, PK_MFC_PUTLLC = 0xB4,
    PK_MFC_PUTQLLUC = 0xB8, PK_MFC_BARRIER = 0xC0, PK_MFC_EIEIO = 0xC8, PK_MFC_SYNC = 0xCC, PK_MFC_GETLLAR = 0xD0
};

typedef struct pk_sg_range {
    uint64_t ea;
    uint64_t size;
    uint32_t rights; /* PK_SG_READ | PK_SG_WRITE */
} pk_sg_range;

/* Writes up to `max` ranges derived from the job's arguments into `out`; returns how many the job has, or -1 when the
 * parameter block is unusable (the job then fails with PK_JOB_EINVAL). A callback with more than `max` ranges writes
 * the first `max`, returns the full number, and is called once more with room for all of them; that answer must not be
 * larger. A callback that returns -1 for a list over `max` is still refused, as before. */
typedef int (*pk_sg_ranges_fn)(const pk_job_args* args, pk_sg_range* out, size_t max);

typedef struct pk_sg_desc {
    const char* name;          /* the job's name, for reports */
    uint32_t ls_size;          /* local-store buffer size; 0 = 256 KiB (lifted: the context's ls) */
    uint32_t params_lsa;       /* where the parameter block is copied into LS before the body runs */
    const pk_sg_range* ranges; /* static allow-list, may be NULL */
    size_t nranges;
    pk_sg_ranges_fn ranges_fn; /* per-call allow-list, may be NULL */
} pk_sg_desc;

/* Guest addresses [ea, end) a call may read, or may write. */
typedef struct pk_sg_span {
    uint64_t ea, end;
} pk_sg_span;

typedef struct pk_stopgap {
    const pk_sg_desc* desc;
    const pk_job_args* args;
    const pk_job_io* io;
    uint8_t* ls;
    uint32_t ls_size;
    pk_sg_span* spans; /* owned (pk_sg_release): the readable spans, then the writable ones; each part sorted, joined */
    size_t nread, nwrite;
    uint32_t lsa, eah, eal, size; /* the next command's operands (MFC_TagID is accepted and dropped) */
    int status;                   /* PK_JOB_OK until a fatal report */
    char report[224];
    jmp_buf* escape; /* set by the lifted entry: a fatal report jumps back */
    /* decision 18 */
    uint64_t dec_start_ns;           /* steady clock at pk_sg_begin */
    uint8_t line[PK_SG_LINE];        /* the GETLLAR snapshot */
    uint64_t line_ea;
    int line_valid;                  /* a reservation is held on line_ea */
    uint32_t atomic_stat;            /* pending MFC_RdAtomicStat bits */
    int atomic_pending;
    int print_state;                 /* 0 idle, 1 after SPU_WrOutMbox, 2 after SPU_WrOutIntrMbox */
    uint32_t print_data1;
    uint32_t putllc_count[PK_SG_PUTLLC_CLASSES]; /* stored PUTLLCs by class, and failed ones (traced) */
    uint32_t dec_reads;              /* SPU_RdDec reads so far (named in the test source's reports) */
} pk_stopgap;

/* Set up `sg` for one call: LS buffer, effective allow-list, parameter block copied to desc->params_lsa.
 * Returns PK_JOB_OK, or PK_JOB_EINVAL (params do not fit LS, the ranges callback refused, too many ranges).
 * pk_sg_run and pk_sg_run_lifted do all of this; whoever calls pk_sg_begin directly calls pk_sg_release at the end. */
int pk_sg_begin(pk_stopgap* sg, const pk_sg_desc* desc, const pk_job_args* args, const pk_job_io* io, uint8_t* ls,
                uint32_t ls_size);
/* The final status: PK_JOB_OK, or the code of the first fatal report (whose text went to io->log). A print exchange
 * left unfinished is reported here. */
int pk_sg_end(pk_stopgap* sg);
/* Free the call's allow-list; nothing is allowed afterwards. After pk_sg_end or a failed pk_sg_begin; twice is fine. */
void pk_sg_release(pk_stopgap* sg);

/* Hand-wrapped bodies. Each returns 0, or non-zero after a fatal report. */
int pk_sg_get(pk_stopgap* sg, uint32_t lsa, uint64_t ea, uint32_t size);
int pk_sg_put(pk_stopgap* sg, uint32_t lsa, uint64_t ea, uint32_t size);
int pk_sg_getl(pk_stopgap* sg, uint32_t lsa, uint32_t eah, uint32_t list_lsa, uint32_t list_size);
int pk_sg_putl(pk_stopgap* sg, uint32_t lsa, uint32_t eah, uint32_t list_lsa, uint32_t list_size);

/* Lifted bodies: the preferred-slot word of each channel access. */
uint32_t pk_sg_rdch(pk_stopgap* sg, uint32_t channel);
void pk_sg_wrch(pk_stopgap* sg, uint32_t channel, uint32_t value);
uint32_t pk_sg_rchcnt(pk_stopgap* sg, uint32_t channel);

/* The adapter of the lifted body running on this thread (pk_stopgap_lifted.hpp sets it), or NULL. */
pk_stopgap* pk_sg_current(void);
void pk_sg_set_current(pk_stopgap* sg);

/* Report a fatal condition (printf-style); returns the status. Used by the adapter and by title forwarding code. */
int pk_sg_fatal(pk_stopgap* sg, int status, const char* fmt, ...)
#if defined(__GNUC__)
    __attribute__((format(printf, 3, 4)))
#endif
    ;

/* What the manager reads after a call. */
typedef struct pk_sg_result {
    int status;
    char report[224];
} pk_sg_result;
void pk_sg_take_result(const pk_stopgap* sg, pk_sg_result* out);

/* Run a hand-wrapped body: a zeroed LS buffer, pk_sg_begin, body(sg), pk_sg_end. `result` may be NULL. */
typedef int (*pk_sg_body_fn)(pk_stopgap* sg);
int pk_sg_run(const pk_sg_desc* desc, const pk_job_args* args, const pk_job_io* io, pk_sg_body_fn body,
              pk_sg_result* result);

#ifdef __cplusplus
}
#endif
#endif
