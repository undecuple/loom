/*
 * ps3recomp - SPU (Synergistic Processing Unit) execution context
 *
 * Models the full architectural state of an SPU:
 *   - 128 x 128-bit general-purpose registers
 *   - 256 KB local store
 *   - Channel state (MFC command queue, mailboxes, signal notification)
 */

#ifndef SPU_CONTEXT_H
#define SPU_CONTEXT_H

#include "../../include/ps3emu/ps3types.h"
#include "../../include/ps3emu/log_first.h"
#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

/* KZ3 patch 1099 (spu round 73): lifted SPU functions use the System V calling convention on Win64. The Microsoft
 * x64 convention makes xmm6-xmm15, rsi and rdi callee-saved, so every lifted function that uses them saved and
 * restored up to ten xmm registers on each entry and exit, and direct hops (patch 1096) between lifted functions
 * enter and leave one function per SPU transfer (spu_func_0000D100 of the audio mixer job: 10 xmm stores and loads
 * and 6 pushes and pops per loop iteration). Under sysv_abi all xmm registers are caller-saved: chains of lifted
 * functions save nothing, and a runtime (ms_abi) function that calls into lifted code saves them once. Every
 * function-pointer type that holds lifted code (spu_fn, spu_hop_fn, spu_lifted_fn, spu_lifted_entry_fn, tramp_fn,
 * ...) and every function stored in one carries SPU_ABI, so caller and callee always agree (C diagnoses a
 * mismatched pointer assignment). -DSPU_SYSV_ABI=0 (for every TU) = the default convention. */
#if !defined(SPU_SYSV_ABI)
#  if defined(_WIN64) && defined(__GNUC__)
#    define SPU_SYSV_ABI 1
#  else
#    define SPU_SYSV_ABI 0
#  endif
#endif
#if SPU_SYSV_ABI && defined(_WIN64)
#  define SPU_ABI __attribute__((sysv_abi))
#else
#  define SPU_ABI
#endif
/* GCC emits no Win64 unwind data (.pdata/.xdata) for sysv_abi functions, and MinGW's setjmp() records its frame
 * so that longjmp unwinds the stack through RtlUnwindEx, which cannot walk a lifted frame without that data (spu
 * round 73: the K2 audio policy module stalled at its first halt longjmp). The SPU runtime's halt and stack-reset
 * jumps run no unwind handlers, so they use the frameless form (_setjmp(buf, NULL): longjmp only restores the
 * saved registers). */
/* Upstream PR #434 (KZ3 patch 1120): setjmp/longjmp also save and restore the signal mask on POSIX: one
 * sigprocmask system call per halt, stack reset or task resume. These frames never cross a signal handler, so the
 * mask is the same at both ends: POSIX hosts use _setjmp/_longjmp. Windows keeps the forms above (patch 1099). */
/* sibling-port patch 7066: on MinGW x64 the frameless jump runs without the CRT (host_jmp_win64.h): the UCRT's longjmp ends
 * the process when Frame == 0 and Control Flow Guard is active (Windows, not Wine). Both ends use the pair. */
#if defined(_WIN64) && defined(__MINGW64__) && defined(__x86_64__)
#  include "../platform/host_jmp_win64.h"
#  define SPU_SETJMP(b) rc_host_setjmp(b)
#  define SPU_LONGJMP(b, v) rc_host_longjmp((b), (v))
#elif defined(_WIN32)
#  define SPU_SETJMP(b) setjmp(b)
#  define SPU_LONGJMP(b, v) longjmp((b), (v))
#else
#  define SPU_SETJMP(b) _setjmp(b)
#  define SPU_LONGJMP(b, v) _longjmp((b), (v))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* Portable 16-byte alignment (MSVC __declspec vs GCC/clang __attribute__). */
#if defined(_MSC_VER)
#  define SPU_ALIGN16 __declspec(align(16))
#else
#  define SPU_ALIGN16 __attribute__((aligned(16)))
#endif

/* Out-of-line debug probes: keep them out of the hot path. MSVC C has no
 * __attribute__ spelling (CI covers Windows with clang-cl, which accepts
 * both), so the MSVC dialect is __declspec(noinline) and drops `cold`. */
#if defined(_MSC_VER)
#  define SPU_NOINLINE_COLD __declspec(noinline)
#else
#  define SPU_NOINLINE_COLD __attribute__((noinline, cold))
#endif

/* Local store size: 256 KB */
#define SPU_LS_SIZE         (256 * 1024)
#define SPU_LS_MASK         (SPU_LS_SIZE - 1)

/* ---------------------------------------------------------------------------
 * Reusable env-driven LS watchpoint (mini-debugger, no rebuild to retarget).
 *   SPU_LS_WATCH=0x1BE80        watch one 16-byte LS line (reads + writes)
 *   SPU_LS_WATCH=0x1BE80,0x927D80  up to 4 comma-separated addresses
 * Fires from every SPU image's spu_ls_read128/write128. Cheap: one cached
 * compare on the hot path when disabled.
 * -----------------------------------------------------------------------*/
/* spu_ls_read128/write128 reach the check only through their per-direction
 * diagnostics gate (g_spu_ls_rdiag/wdiag, which counts an armed watch), so the
 * disabled case costs them nothing here; other callers pay one load and a
 * branch. The list lives in spu_channels.c; g_spu_ls_watch_n is -1 until the
 * first check reads the env. */
extern int g_spu_ls_watch_n;
void spu_ls_watch_slow(uint32_t lsa, int is_write, const uint8_t* p, uint32_t pc, uint32_t lr);
unsigned* spu_ls_watch_list(int* out_n);   /* the armed lines (n may be 0) */
static inline void spu_ls_watch_hit2(uint32_t lsa, int is_write, const uint8_t* p,
                                     uint32_t pc, uint32_t lr) {
    if (__builtin_expect(g_spu_ls_watch_n == 0, 1)) return;
    spu_ls_watch_slow(lsa, is_write, p, pc, lr);
}
static inline void spu_ls_watch_hit(uint32_t lsa, int is_write, const uint8_t* p) {
    spu_ls_watch_hit2(lsa, is_write, p, 0, 0);
}

/* Maximum number of MFC tag groups */
#define SPU_MFC_MAX_TAGS    32

/* Mailbox / signal capacities */
#define SPU_MBOX_DEPTH      1    /* SPU write outbound mailbox depth */
#define SPU_INTR_MBOX_DEPTH 1    /* SPU write inbound interrupt mailbox depth */

/* ---------------------------------------------------------------------------
 * SPU channel IDs
 * -----------------------------------------------------------------------*/
#define SPU_RdEventStat     0
#define SPU_WrEventMask     1
#define SPU_WrEventAck      2
#define SPU_RdSigNotify1    3
#define SPU_RdSigNotify2    4
#define SPU_WrDec           7
#define SPU_RdDec           8
#define SPU_RdEventMask     11
#define SPU_RdMachStat      13
#define SPU_WrSRR0          14
#define SPU_RdSRR0          15
#define SPU_WrOutMbox       28
#define SPU_RdInMbox        29
#define SPU_WrOutIntrMbox   30

/* MFC channels */
#define MFC_WrMSSyncReq     9
#define MFC_RdTagMask       12
#define MFC_LSA             16
#define MFC_EAH             17
#define MFC_EAL             18
#define MFC_Size            19
#define MFC_TagID           20
#define MFC_Cmd             21
#define MFC_WrTagMask       22
#define MFC_WrTagUpdate     23
#define MFC_RdTagStat       24
#define MFC_RdListStallStat 25
#define MFC_WrListStallAck  26
#define MFC_RdAtomicStat    27

/* ---------------------------------------------------------------------------
 * MFC DMA command opcodes
 * -----------------------------------------------------------------------*/
#define MFC_PUT_CMD         0x20
#define MFC_PUTB_CMD        0x21
#define MFC_PUTF_CMD        0x22
#define MFC_GET_CMD         0x40
#define MFC_GETB_CMD        0x41
#define MFC_GETF_CMD        0x42
#define MFC_PUTL_CMD        0x24
#define MFC_PUTLB_CMD       0x25
#define MFC_PUTLF_CMD       0x26
#define MFC_GETL_CMD        0x44
#define MFC_GETLB_CMD       0x45
#define MFC_GETLF_CMD       0x46
#define MFC_SNDSIG_CMD      0xA0
#define MFC_SDCRZ_CMD       0x89   /* storage-control range zero (no LS operand) */
#define MFC_BARRIER_CMD     0xC0
#define MFC_EIEIO_CMD       0xC8
#define MFC_SYNC_CMD        0xCC

/* Atomic (lock-line reservation) commands -- operate on a 128-byte line. */
#define MFC_GETLLAR_CMD     0xD0   /* get + reserve line                      */
#define MFC_PUTLLC_CMD      0xB4   /* store conditional (fails if line moved) */
#define MFC_PUTLLUC_CMD     0xB0   /* store unconditional, clears reservation */
#define MFC_PUTQLLUC_CMD    0xB8   /* queued store unconditional              */
#define MFC_ATOMIC_LINE     128

/* ---------------------------------------------------------------------------
 * Channel state
 * -----------------------------------------------------------------------*/
/* Channel capacity. Most SPU channels are genuinely one deep, but the PPU->SPU
 * inbound mailbox is FOUR on hardware, and a title that sends a multi-word
 * message writes the words back to back after checking the free-slot count. A
 * one-deep channel drops all but one of them, and the SPU then blocks forever
 * on a message it half received -- silently, because nothing is wrong with
 * either side. The Orange Box sends CB.SPU descriptors of two words from one
 * call site and FIVE from another -- one more than the mailbox is deep, so a
 * whole message never fits at once and the sender has to poll free slots while
 * the SPU drains, exactly as on hardware. (The rcv_evt[4] queue below is the
 * same problem, solved once ad hoc for sys_spu_thread_receive_event's
 * four-word reply.) */
/* Capacity is NOT the hardware depth, deliberately.
 *
 * Hardware is four deep and back-pressures the writer: the PPU polls the
 * free-slot count and its store stalls until there is room. We cannot model
 * that half -- an MMIO store into the problem-state window is a plain memory
 * write on the host, already committed by the time the handler runs, so there
 * is no way to refuse it. Anything that does not fit is simply lost.
 *
 * Losing one word of a multi-word descriptor desynchronises the reader
 * permanently: it takes the words it did get, then waits for a word that has
 * already been and gone. The Orange Box sends CB.SPU bursts of two words and
 * of five -- one more than hardware depth -- and its worker reads a long
 * sequence across several call sites, so a single lost word strands it.
 *
 * So buffer generously and let the free-slot count keep advertising the
 * hardware depth (SPU_IN_MBOX_HW_DEPTH): a guest that polls sees the numbers it
 * expects, and a guest that does not poll still cannot lose data. */
#define SPU_CHANNEL_CAP      64
#define SPU_IN_MBOX_HW_DEPTH 4

typedef struct spu_channel {
    uint32_t value;   /* head: the value the next read returns */
    uint32_t count;   /* number of valid entries, 0..SPU_CHANNEL_CAP */
    uint32_t q[SPU_CHANNEL_CAP];
    uint32_t head;
    volatile long lock;  /* spu_channel_write/read: producer and consumer are different host threads */
} spu_channel;

/* ---------------------------------------------------------------------------
 * SPU execution context
 * -----------------------------------------------------------------------*/
/* KZ3 patch 1124: entries of the context's dispatch cache (a power of two). */
#define SPU_DCACHE_ENTRIES 512u
struct spu_chan_sink;   /* KZ3 patch 1180, below */
typedef struct spu_context {
    /* 128 general-purpose 128-bit registers */
    SPU_ALIGN16 u128 gpr[128];

    /* 256 KB local store, 16-byte aligned, addressed through `ls`.
     *
     * Indirect because a RAW SPU's local store is not private: lv2 maps it into
     * the process at 0xE0000000 + n*0x100000, and the PPU writes the SPU's code
     * and its command buffers there WHILE IT RUNS (runtime/spu/spu_raw.c). Such
     * a context points `ls` straight at guest memory; every other context points
     * it at ls_store, so no other path changes -- ctx->ls[i], &ctx->ls[i] and
     * ctx->ls + n all still compile and mean the same thing.
     *
     * A context memset without spu_context_init would leave this NULL.
     * spurs_policy.c memsets and calls the init immediately after; keep it so. */
    SPU_ALIGN16 uint8_t ls_store[SPU_LS_SIZE];
    uint8_t* ls;

    /* Program counter (local store address, 0-0x3FFFF) */
    uint32_t pc;

    /* SPU status (running, stopped, etc.) */
    uint32_t status;
    #define SPU_STATUS_STOPPED      0x0
    #define SPU_STATUS_RUNNING      0x1
    #define SPU_STATUS_STOPPED_BY_STOP  0x2
    #define SPU_STATUS_STOPPED_BY_HALT  0x4
    #define SPU_STATUS_WAITING_CHANNEL  0x8

    /* 14-bit signal code of the most recent `stop`/`stopd`. SPURS leaf tasks
     * invoke kernel syscalls via `stop <code>` (CELL_SPURS_TASK_SYSCALL_EXIT=0,
     * YIELD=1, WAIT_SIGNAL=2, POLL=3, RECV_WKL_FLAG=4; |0x10 = the v2 form), so
     * the taskset policy-module emulation must read the code, not just halt. */
    uint32_t stop_code;
    #define SPU_STATUS_SINGLE_STEP  0x10

    /* SPU thread identification */
    uint32_t spu_id;
    uint32_t spu_group_id;

    /* Active recompiled image for per-context indirect-branch dispatch. SPURS
     * loads kernel/policy/job into overlapping LS addresses at different times,
     * so spu_indirect_branch resolves pc within the image currently selected
     * here. 0 = match any image (back-compat for single-image contexts). */
    int image_id;

    /* When set, a rchcnt(SPU_RdInMbox) that finds the inbound mailbox EMPTY halts
     * the SPU (spu_halt longjmp) instead of returning 0. Lets a persistent-worker
     * SPU (e.g. the Rubber Ducky AsyncCopy raw SPU) run SYNCHRONOUSLY: it does its
     * full init + ready-mailbox handshake, then parks the first time it idle-waits
     * for a PPU command -- no async host thread racing the PPU. */
    int park_on_empty_inmbox;

    /* Decrementer: a free-running down counter, ticking at the PS3 timebase.
     * SPU_WrDec latches the reload value here and stamps dec_base_ns; SPU_RdDec
     * derives the live value from the host clock. Storing only the written
     * value (and returning it unchanged) makes every timed wait immortal --
     * see SPU_RdDec in spu_channels.c. */
    uint32_t decrementer;
    uint64_t dec_base_ns;

    /* SRR0 - Save/Restore Register (exception return address) */
    uint32_t srr0;

    /* Event status / mask */
    uint32_t event_status;
    uint32_t event_mask;

    /* Channels */
    spu_channel ch_out_mbox;        /* SPU -> PPU outbound mailbox */
    spu_channel ch_in_mbox;         /* PPU -> SPU inbound mailbox */
    /* sys_spu_thread_receive_event (stop 0x110) replies with FOUR values --
     * {CELL_OK, data1, data2, data3} -- and the worker reads them back with
     * four rdch SPU_RdInMbox. spu_channel holds one, so queue the reply here
     * and let the in-mailbox read drain it first. */
    uint32_t rcv_evt[4];
    int      rcv_evt_n;             /* remaining unread reply words */
    int      rcv_evt_i;
    spu_channel ch_out_intr_mbox;   /* SPU -> PPU interrupt mailbox */
    spu_channel ch_sig_notify[2];   /* Signal notification 1 & 2 */

    /* MFC command staging registers (written via channels before issuing cmd) */
    uint32_t mfc_lsa;
    uint32_t mfc_eah;
    uint32_t mfc_eal;
    uint32_t mfc_size;
    uint32_t mfc_tag;

    /* MFC tag completion mask and status */
    uint32_t mfc_tag_mask;
    uint32_t mfc_tag_status;

    /* Atomic reservation state (GETLLAR/PUTLLC lock-line semantics). Multiple
     * SPU kernel threads share a lock-free queue in main memory; PUTLLC must
     * FAIL if the reserved 128-byte line changed since GETLLAR, or concurrent
     * claims corrupt the queue. */
    uint32_t resv_ea;          /* reserved 128-byte line EA, aligned (0 = none) */
    int      resv_valid;
    uint32_t atomic_stat;      /* last atomic op result -> MFC_RdAtomicStat */
    uint64_t dbg_getllar;      /* SPU_PUTLLC_WHY: GETLLARs issued      */
    uint8_t  resv_line[128];   /* snapshot of the line at GETLLAR time */
    /* KZ3 patch 1110: lock-line event history for the KZ3_LR_SNAP stall
     * snapshot (spu_coherency.c). Written with relaxed atomics, read racy. */
    uint32_t lr_raise_n;       /* SPU_EVENT_LR raised on this SPU            */
    uint32_t lr_last_src;      /* SPU_LR_SRC_* of the last raise             */
    uint32_t lr_last_line;     /* line of the last raise                     */
    uint32_t lr_ack_n;         /* WrEventAck writes with the LR bit          */
    uint32_t lr_putllc_ok_ea;  /* line of the last committed PUTLLC          */
    uint32_t lr_putllc_fail_n; /* failed PUTLLCs                             */

    /* SPURS policy-module run mode (spurs_policy.c): nonzero while a lifted
     * policy module runs under the HLE'd kernel handoff. spu_indirect_branch
     * intercepts branches to the two reserved kernel-service addresses below
     * only when this is set. */
    int policy_mode;

    /* Resident code-overlay image id (0 = none). FMOD's mixer swaps per-DSP
     * plugin code in and out of ONE LS scratch region (e.g. the Compressor
     * streams over the Fader plugin's slot), so one static per-image function
     * registry cannot hold both: their lifted addresses overlap. The MFC GET
     * path recognizes a registered overlay's source EA and records which
     * overlay is now resident; dispatch retries a missed lookup against it. */
    int resident_ovl;
    /* Independently streamed code buffers can coexist with the policy overlay.
     * Each mapping records which translated image owns that local-store span. */
    struct {
        uint32_t lsa, size, source_ea;
        int image_id;
        /* 0: unchecked legacy region; otherwise SPU_OVERLAY_* state of a
         * region registered with its code bytes (spu_overlay_residency.h). */
        int verify_state, source_index;
        /* Nonzero for position-independent code lifted once at this canonical LS base
         * (spu_overlay_register_region_reloc): its functions are registered at
         * canon + offset, wherever the title placed this copy. 0 = ordinary placed lift. */
        uint32_t canon;
    } resident_code[4];
    /* Placement minus canonical base of the relocatable code running now (spu_lifter.py
     * --reloc): lifted relocatable code adds it to every address it derives from its own
     * pc. Set by the dispatcher on entry into such code; only that code reads it. */
    int32_t reloc_delta;

    /* Resident SPURS-taskset TASK image id (0 = none) retires the id-0 wildcard
     * for co-resident tasks. A taskset may hold several tasks that all lift at the
     * SAME LS base (the shared task-code region at LS 0x3000+), so an LS address
     * alone cannot say which one owns it. Outside the region it is cleared;
     * on entry/resume it is resolved from the resident policy's TaskInfo ELF
     * registration, or the legacy entry map if no ELF metadata is available.
     * This also handles returns to internal PCs after scheduler calls. */
    int      resident_task;

    /* --- SPU_DRAIN trampoline execution model (faithful-adopt, canersaka) ---
     * host_depth counts live lifted call frames (matched brsl/bisl). SPU_RET
     * (`bi $r0`) does a host `return` while host_depth>0 (the caller's frame is
     * live); at 0 it dispatches to the link register instead (a cross-context
     * task resume / restack unwind killed the frame). module_img_a00 is the
     * persistent workload-module image adopted at LS 0xA00, re-applied at
     * dispatch after a call-bracket image restore. */
    uint32_t host_depth;
    /* KZ3 patch 1017: dispatch state that used to be thread-local. MinGW GCC has
     * only emulated TLS (every access is a call to __emutls_get_address plus a
     * table lookup), and these are touched several times per trampoline hop and
     * per MFC channel access: 15-30 % of each SPU host thread's time in KZ3's
     * movies. A context is pinned to one host thread, and a nested run on the same
     * thread uses its own context, so per-context state means the same thing. */
    void   (SPU_ABI *tramp_fn)(struct spu_context*);  /* pending cross-function transfer (SPU_ABI: patch 1099) */
    uint32_t pch_ring[8];                     /* last trampoline-hop PCs */
    unsigned pch_n;
    uint32_t recent_pc[256];                  /* last drain steps ([pm-end]); KZ3 patch 1068: 256 (was 32), with
                                                 event marks (kind << 28 | depth << 20 | pc, spu_recent_mark) */
    unsigned recent_n;
    void*    mfc_cache;                       /* this context's MFC engine */

    /* Trampoline steps taken since this context started running. Only needed
     * to tell a job's INITIAL entry at LS 0 from a later return to LS 0, which
     * means something quite different (see spu_task_launch_check). */
    uint32_t steps;
    int      module_img_a00;

    /* SPU lockstep gate (spu_lockstep.c; env SPU_LOCKSTEP, default off).
     * quantum_ctr counts tick sites toward a token handoff; release_tb stamps
     * the guest-timebase moment this ctx last released the token. dec_start_tb
     * is the lockstep decrementer-freeze anchor (written only while armed). */
    uint64_t lockstep_quantum_ctr;
    uint64_t lockstep_release_tb;
    uint64_t dec_start_tb;

    /* Channel-stall contract (spu_channels.c): a blocking spu_rdch on an empty
     * RdInMbox/RdSigNotify/RdEventStat parks the SPU host thread on this per-SPU
     * CV until a producer (mailbox/signal write, event raise) calls spu_ch_wake.
     * Storage for a Win32 CONDITION_VARIABLE + SRWLOCK -- each is pointer-sized
     * and zero-init is the valid initial value (CONDITION_VARIABLE_INIT /
     * SRWLOCK_INIT == {0}), so spu_context_init's memset is enough. Kept as
     * void* to avoid pulling <windows.h> into this widely-included header;
     * spu_channels.c casts to the real types. */
    void* ch_wait_cv;
    void* ch_wait_lock;

    /* --- SPU interrupt facility (faithful; WWS jobmanager depends on it) ---
     * The bi-family E/D bits (bie/bid, irete/iretd...) toggle int_enable; while
     * enabled, a pending (event_status & event_mask) vectors execution to LS 0
     * at the next trampoline transfer (SPU_DRAIN hook -> spu_take_interrupt):
     * srr0 <- interrupted pc, int_enable <- 0, pc <- target of the guest-planted
     * branch instruction AT LS 0 (pm_wwsjob's entry writes `bra 0xA2C` there).
     * The handler returns via iret (pc <- srr0). */
    uint32_t int_enable;
    /* The host frame that took the pending interrupt (spu_drain_call's loop),
     * innermost first. The WWS handler leaves through a routine it assembles
     * at the top of local store, from wherever its state machine happens to
     * be -- several lifted calls deep -- so the iret rarely returns to the
     * frame that entered the handler. When the iret's register restore fires
     * deeper than the taking frame, execution unwinds to that frame and goes
     * on at srr0 from there; the handler's host frames hold nothing the guest
     * still needs. Without it the interrupted code resumed INSIDE the
     * handler's frames and its return address then missed every drain on the
     * way up (drain-mismatch return_pc=0xA90 pc=0x2D28, once per job). */
    void*    irq_frame;

    /* Parked DMA-list commands (stall-and-notify), keyed PER TAG GROUP. A
     * GETL/PUTL that transfers a list element with the stall-and-notify bit
     * (bit 31 of word0) set raises SPU event 0x2 (SPU_EVENT_SN) and parks the
     * remainder here; MFC_WrListStallAck for the tag resumes it.
     *
     * The WWS job manager pipelines Load/Run/Store stages, each issuing its own
     * barriered-null-list interrupt on a DISTINCT tag (readCommands=0,
     * writeShareableBuffers=3, writeAllShareableBuffers=5, writeJobBuffers=6 --
     * see jobmanagerdmatags.h), so multiple stalls can be outstanding at once.
     * A single-slot park dropped all but the last -> a pipeline stage's
     * completion interrupt was lost -> the job ring deadlocked. Hardware (and
     * RPCS3) accumulate: ch_stall_stat ORs (1<<tag) per stall; rdch returns the
     * accumulated mask then clears it; ch_stall_mask tracks parked tags and is
     * cleared per-tag by WrListStallAck. Modelled here as per-tag arrays. */
    uint32_t list_stall_mask;             /* bit t set = tag t has a parked list */
    uint32_t list_stall_stat;             /* readable notify mask (rdch clears) */
    uint32_t list_stall_elem_lsa[32];     /* LS addr of NEXT element, per tag */
    uint32_t list_stall_remaining[32];    /* elements left after stall, per tag */
    uint32_t list_stall_dest_lsa[32];     /* accumulated destination LSA, per tag */
    uint64_t list_stall_ea_base[32];      /* ea base (hi32 carries), per tag */
    uint32_t list_stall_cmd[32];          /* base (non-list) MFC command, per tag */

    /* Register file saved when an interrupt is taken, restored at its iret
     * (spu_drain.c). Per context: it used to be an 8-slot global table claimed
     * without a lock, and two SPU threads taking interrupts at once could take
     * the same slot -- one lost its save and returned from the handler with
     * the handler's registers. */
    int      irq_saved;
    uint32_t irq_resume_pc;
    u128     irq_gpr[128];

    /* Return pc of the innermost spu_drain_call (0 = none). The interpreter
     * rejoins there: a return point sits mid-function, so it is no lifted
     * entry, and without this the interpreter ran a job's return straight on
     * through the caller's code until the next lifted entry -- GH3's job
     * manager then ran its buffer loop a second time on the job's registers
     * and died in its own assert (the song-freeze). */
    uint32_t drain_ret_pc;

    /* Set by another host thread to stop this SPU from outside: a raw SPU's
     * PPU writing SPU_RunCntl = 0 (spu_raw.c). Lifted code never looks at it;
     * the channel layer does, at every rdch/rchcnt and inside its blocking
     * waits, and halts the SPU there (spu_halt). Cleared by spu_context_init. */
    volatile int stop_request;

    /* Nonzero while this context is in spu_coherency.c's list of reservation
     * holders, so its GETLLAR can skip the lock-line lock (see
     * spu_coh_reserve_fast). Written under that lock, read by the context's
     * own thread. */
    int coh_listed;
    /* KZ3 patch 1096: return pc of the innermost open call bracket (lifted brsl/bisl, spu_drain_call_full), or 0 at
     * top level. A direct indirect hop to this address is left to the drain, which returns there. */
    uint32_t hop_ret_pc;

    /* KZ3 patch 1124 (upstream #481, adapted): the dispatch cache of spu_lifted_lookup (spu_channels.c). Upstream
     * keeps it in a per-host-thread array keyed by a context id; here it lives in the context (patch 1017's rule:
     * MinGW's emulated TLS makes every thread-local read a call), so no context id is needed: spu_context_init
     * zeroes it and an entry with fn == NULL is empty. dcache_residency is bumped on every change to
     * resident_code (spu_overlay_note_get), dropping this context's cached resolutions. Kept last so no hot field
     * moves. */
    uint32_t dcache_residency;
    struct spu_dcache_ent {
        void*    fn;
        uint32_t lsa, rgen, residency;
        int32_t  image, ovl, task;
        int32_t  reloc, reloc_delta;   /* v0.19 #636: a relocatable answer and the reloc_delta a hit repeats */
    } dcache[SPU_DCACHE_ENTRIES];  /* no over-alignment: contexts come from malloc and live on job stacks */

    /* KZ3 patch 1180: a shadow context (a native job's verify run on a copy of the job's inputs). chan_sink != NULL
     * sends every channel op of this context (spu_wrch / spu_rdch / spu_rchcnt), every HLE kernel service it reaches
     * through the resolver (selectWorkload, exitToKernel, the taskset syscall) and every halt / stop / non-local
     * restart to the sink instead of the runtime: such a context can never move guest memory, touch the MFC engine or
     * the reservation registry, or appear in a job capture. nj_shadow = 1 keeps it out of the job-call bracket (patch
     * 1141's open/close), so a shadow run inside a real job call leaves the real bracket alone. Both zero from
     * spu_context_init (every real context): one predicted field test per channel op. Kept last. */
    uint8_t nj_shadow;
    struct spu_chan_sink* chan_sink;
} spu_context;

/* KZ3 patch 1180: where a shadow context's channel ops and kernel services go. `hle` is called with ctx->pc at the
 * service address; it either serves it (sets r3 and returns with ctx->pc = the link, as the HLE does) or aborts.
 * `abort` must not return (it longjmps to the sink owner's frame); why: SPU_SINK_* below. */
typedef struct spu_chan_sink {
    void (*wrch)(struct spu_chan_sink*, spu_context*, uint32_t ch, u128 v);
    u128 (*rdch)(struct spu_chan_sink*, spu_context*, uint32_t ch);
    uint32_t (*rchcnt)(struct spu_chan_sink*, spu_context*, uint32_t ch);
    void (*hle)(struct spu_chan_sink*, spu_context*, uint32_t pc);
    void (*abort)(struct spu_chan_sink*, spu_context*, int why);
} spu_chan_sink;
enum { SPU_SINK_HALT = 1, SPU_SINK_STOP = 2, SPU_SINK_RESTART = 3, SPU_SINK_SYSCALL = 4 };

/* event_status is written from more than one host thread: the SPU's own
 * (Sn from a list stall, Tg, its own Lr poll, WrEventAck) and others (a PPU
 * store or a peer SPU's PUT/PUTLLC raising Lr through spu_coherency.c). A
 * plain |= on each side loses bits: the Sn of a stalled DMA list vanished
 * under a concurrent Lr raise, leaving the list parked (list_stall_stat set)
 * with Sn clear, and the job manager that armed it waiting for its interrupt
 * for ever. Every update goes through these. */
#if defined(_MSC_VER)
#include <intrin.h>
#define SPU_EVENT_SET(c, b)   _InterlockedOr((volatile long*)&(c)->event_status, (long)(uint32_t)(b))
#define SPU_EVENT_CLEAR(c, b) _InterlockedAnd((volatile long*)&(c)->event_status, (long)~(uint32_t)(b))
#else
#define SPU_EVENT_SET(c, b)   __atomic_fetch_or(&(c)->event_status, (uint32_t)(b), __ATOMIC_SEQ_CST)
#define SPU_EVENT_CLEAR(c, b) __atomic_fetch_and(&(c)->event_status, ~(uint32_t)(b), __ATOMIC_SEQ_CST)
#endif
/* KZ3 patch 1052: event_status is written by more than one host thread: the
 * SPU's own thread raises SN (list stall), the tag event and LR (its own
 * reservation poll) and acknowledges, while a PEER thread raises LR from
 * spu_coherency.c under the lock-line lock. The own-thread writers did a bare
 * read-modify-write outside that lock, so a peer's |= LR landing between the
 * read and the write-back erased the other bit (and vice versa). Losing SN
 * leaves a list DMA parked at a stall-and-notify element with no interrupt to
 * resume it: event_status == 0x400 with the tag never completing, the KZ3 level
 * stall of rounds 32-35. Every raise and ack is one atomic RMW; readers load
 * with acquire so a raise published before spu_ch_wake is seen by the waiter.
 * KZ3_SPU_RACE_OLD=1 restores the pre-1052 bare read-modify-writes (and the
 * registry / ready-count writes below) for A/B runs only. */
static inline int spu_race_old(void)
{
    static int s = -1;   /* per TU; read once */
    if (s < 0) { const char* e = getenv("KZ3_SPU_RACE_OLD"); s = (e && *e == '1') ? 1 : 0; }
    return s;
}
static inline void spu_event_raise(spu_context* ctx, uint32_t bits)
{
    if (spu_race_old()) { volatile uint32_t* p = &ctx->event_status; *p |= bits; return; }
    __atomic_fetch_or(&ctx->event_status, bits, __ATOMIC_SEQ_CST);
}
static inline void spu_event_ack(spu_context* ctx, uint32_t bits)
{
    if (spu_race_old()) { volatile uint32_t* p = &ctx->event_status; *p &= ~bits; return; }
    __atomic_fetch_and(&ctx->event_status, ~bits, __ATOMIC_SEQ_CST);
}
static inline uint32_t spu_event_load(const spu_context* ctx)
{
    return __atomic_load_n(&ctx->event_status, __ATOMIC_ACQUIRE);
}

/* Reserved LS addresses (inside the kernel area, below the 0xA00 policy-module
 * base) that the HLE kernel plants as exitToKernelAddr / selectWorkloadAddr in
 * the SpursKernelContext. A policy module branching to them is performing a
 * kernel service; spu_indirect_branch intercepts (policy_mode only). */
#define SPURS_PM_EXIT_TO_KERNEL_LS   0x9C0u
#define SPURS_PM_SELECT_WORKLOAD_LS  0x9D0u

/* The taskset policy module's syscall trampoline. Both the full resolver
 * (spu_channels.c) and the musttail fast path (spu_dispatch_mt.c) must treat a
 * branch here as special, so the address lives here rather than being #defined
 * twice -- it was, and the second copy carried a "mirrors the other one"
 * comment, which is a drift bug waiting for someone to change one of them. */
#define SPURS_TASKSET_PM_SYSCALL_LS  0xA70u

/* Image whose dispatch must always reach the full resolver: the CRI audio
 * image needs the resolver's r4 fixup, which the fast path cannot do without
 * becoming the resolver. Named here for the same reason as the address above.
 * ponytail: still a per-title magic id -- the durable fix is residency-aware
 * dispatch (issue #59), which subsumes this. */
#define SPU_RESOLVER_ONLY_IMAGE_ID   23

/* ---------------------------------------------------------------------------
 * Initialization
 * -----------------------------------------------------------------------*/
/* Release private DMA state only when the execution owner has stopped using
 * the context. Pair with spu_coh_unregister before a reset or destruction. */
void spu_mfc_release(spu_context* ctx);
void spu_mfc_forget_range(uintptr_t lo, uintptr_t hi);

static inline void spu_context_init(spu_context* ctx, uint32_t spu_id)
{
    memset(ctx, 0, sizeof(*ctx));
    ctx->ls     = ctx->ls_store;   /* a raw SPU repoints this at guest memory */
    ctx->spu_id = spu_id;
    ctx->status = SPU_STATUS_STOPPED;
}

/* ---------------------------------------------------------------------------
 * Local store access helpers
 * -----------------------------------------------------------------------*/
static inline uint8_t* spu_ls_ptr(spu_context* ctx, uint32_t lsa)
{
    return &ctx->ls[lsa & SPU_LS_MASK];
}

static inline uint32_t spu_ls_read32(const spu_context* ctx, uint32_t lsa)
{
    lsa &= SPU_LS_MASK;
    const uint8_t* p = &ctx->ls[lsa];
    /* SPU local store is big-endian */
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8)  | (uint32_t)p[3];
}

static inline void spu_ls_write32(spu_context* ctx, uint32_t lsa, uint32_t val)
{
    lsa &= SPU_LS_MASK;
    uint8_t* p = &ctx->ls[lsa];
    p[0] = (uint8_t)(val >> 24);
    p[1] = (uint8_t)(val >> 16);
    p[2] = (uint8_t)(val >> 8);
    p[3] = (uint8_t)(val);
}

/* Local-store quadword access.
 *
 * LS bytes are big-endian (the SPU's native order); registers in our
 * model are stored in native (little-endian on x86) order so that
 * `_u32[i]` directly gives lane i's value and `spu_preferred_u32(r)`
 * == `r._u32[0]`. The byte-swap below converts between the two on
 * every quadword load/store, mirroring what `spu_ls_read32` already
 * does explicitly. Doing the swap here (rather than in every channel
 * extractor) keeps the per-word `_u32[i]` semantics that the lifter
 * helpers in `spu_helpers.h` were written against. */
/* The 128-bit LS accessors are THE hot primitive of lifted SPU execution
 * (every load/store in a Bink movie frame's ~millions of lifted instructions
 * runs through here). SPU_LS_FAST swaps each word with a bswap; on an SSSE3
 * x86 host SPU_LS_VEC (below) does the whole BE<->LE quadword swizzle as one
 * byte-shuffle, as rev32 does on NEON, with the same per-lane _u32 semantics. */
#if defined(_MSC_VER)
#include <stdlib.h>
#define SPU_BSWAP32(x) _byteswap_ulong(x)
#define SPU_LS_FAST 1
#elif defined(__GNUC__) || defined(__clang__)
#define SPU_BSWAP32(x) __builtin_bswap32(x)
#define SPU_LS_FAST 1
#endif
#if defined(__ARM_NEON)
#include <arm_neon.h>     /* the quadword swap is one rev32 */
#endif
/* SPU_LS_VEC: the quadword as one 16-byte load or store and one pshufb that
 * byte-swaps each word. The four 32-bit stores of the scalar form, read back by
 * the next 16-byte load of the register, cannot be store-forwarded: a stall on
 * every lqd/lqx of lifted code. Define SPU_LS_VEC=0 to keep the scalar form. */
#if !defined(SPU_LS_VEC) && !defined(__ARM_NEON) && defined(__SSSE3__) && \
    (defined(__x86_64__) || defined(_M_X64))
#define SPU_LS_VEC 1
#endif
#if SPU_LS_VEC
#include <tmmintrin.h>
static inline __m128i spu_ls_bswap_words(__m128i x) {
    return _mm_shuffle_epi8(x, _mm_setr_epi8(3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12));
}
#endif

/* Debug probes of spu_ls_read128/write128, out of line: inlined they kept
 * every LS load a real call (~10% of GH3's FMOD mixer task).
 *
 * The hot path tests ONE gate per direction, g_spu_ls_rdiag / g_spu_ls_wdiag:
 * -1 until the first access goes out of line and settles it, then nonzero only
 * while a read (write) diagnostic is armed -- SPU_LS_LOWREAD, SPU_LS_WATCH,
 * SPU_SMC_WATCH, SPU_WWS_PROBE. Every test on that path is reloaded at every
 * access: lifted code stores each result into ctx->gpr[], a u128 union, and
 * clang gives union accesses char ("may alias anything") TBAA, so the gate
 * words and ctx->image_id/policy_mode/ls cannot be kept in registers across
 * them. Three gates (probe word, image_id==2 && policy_mode, watch count) were
 * 4 loads and 3 branches per lqd in a retail title's hottest job; one is a
 * load and a branch. */

/* The diagnostic gates the inline helpers below read. KZ3 patch 1167: declared here, defined once as strong
 * variables (spu_channels.c; g_spu_irqwait_diag in spu_drain.c). They used to be weak definitions in this header, one
 * copy per including TU; MinGW GNU ld 2.46 resolves a weak symbol that is not first in its section to twice its
 * offset, so every reader of a gate hit the wrong word of the first TU's group. A target that includes this header
 * but does not link spu_channels.c / spu_drain.c adds spu_gate_stubs.c (runtime/spu), never both. */
/* KZ3 patch 1102 (spu round 74): read-mostly gates in cache lines of their own (PE builds).
 * Every direct hop, computed-hop guess and lifted function entry reads ~20 runtime flags (spu_hop_ok,
 * spu_ib_guess_ok, spu_ls_dbg_armed, the drain and fa/fs/fm fast-path switches). They are written once at start or
 * by opt-in diagnostics, but the linker had placed them next to counters other SPU threads write all the time
 * (g_spu_stack_reset_n and g_kz3_trace_ctx shared a 64-byte line with g_spu_putllc_count, ++ on every PUTLLC of
 * every SPU; g_pm_flow_ctx and g_spu_ib_guess with g_sn_defer; g_spu_launch_diag with g_kz3_fma_fb[4]), so the
 * audio SPU's gate loads missed on lines bouncing between cores. SPU_READ_MOSTLY puts each definition in the PE
 * section .data$kz3rm; the linker sorts .data$* by name, and spu_channels.c's 64-byte aligned fences in .data$kz3rl
 * and .data$kz3rn bound the group, so no other variable shares its lines. -DSPU_NO_READ_MOSTLY = the old layout
 * (A/B; set it for every runtime TU). Not a semantic change: same variables, same values. */
#if defined(_WIN32) && defined(__GNUC__) && !defined(SPU_NO_READ_MOSTLY)
#  define SPU_READ_MOSTLY __attribute__((section(".data$kz3rm")))
#else
#  define SPU_READ_MOSTLY
#endif
extern int g_spu_ls_probe;  /* spu_ls_read_probe (SPU_LS_LOWREAD)      */
extern int g_spu_smc_watch;  /* spu_ls_write_probe_smc (SPU_SMC_WATCH)  */
extern int g_wws_code_probe;   /* WWS code-buffer resolution, capped      */
extern int g_wws_read_probe;
#define SPU_LS_DIAG_GATES 1   /* KZ3 patch 1118 (PR #445): host tests key on it */
extern int g_spu_ls_rdiag;  /* any read diagnostic armed (see above)   */
extern int g_spu_ls_wdiag;  /* any write diagnostic armed              */
extern int g_spu_wws_probe;  /* SPU_WWS_PROBE: the WWS buffer/code logs */
static inline int spu_ls_wws_probe_on(void)
{
    if (g_spu_wws_probe < 0) g_spu_wws_probe = getenv("SPU_WWS_PROBE") ? 1 : 0;
    return g_spu_wws_probe;
}
#define SPU_WWS_READ_CAP 48   /* KZ3 patch 1100: the WWS probes' print caps (their only effect), see spu_ls_dbg_armed */
#define SPU_WWS_CODE_CAP 6
static SPU_NOINLINE_COLD void spu_ls_read_probe(const spu_context* ctx, uint32_t lsa)
{
    if (g_spu_ls_probe < 0) g_spu_ls_probe = getenv("SPU_LS_LOWREAD") ? 1 : 0;
    /* SPU_LS_LOWREAD=1: a job that reads its OWN first bytes as data is
     * dereferencing a null base -- the job binary loads at LS 0, so [NULL+off]
     * returns its own instruction words. Report each distinct low address once,
     * with the pc, to find which pointer was never filled in. */
    { static int s_lw = -1;
      if (s_lw < 0) s_lw = getenv("SPU_LS_LOWREAD") ? 1 : 0;
      if (s_lw && lsa < 0x200u && ctx->image_id > 0 && !ctx->policy_mode) {
          static uint32_t seen[24]; static int n = 0; int known = 0;
          uint32_t key = (uint32_t)ctx->image_id << 24 | (lsa & 0x1F0);
          for (int i = 0; i < n; i++) if (seen[i] == key) { known = 1; break; }
          if (!known && n < 24) {
              seen[n++] = key;
              fprintf(stderr, "[spu-lowread] img=%d read LS 0x%03X at pc=0x%05X "
                      "ctx=%p r1=0x%05X r2=0x%08X r3=0x%08X r4=0x%08X\n",
                      ctx->image_id, lsa, (uint32_t)ctx->pc & SPU_LS_MASK,
                      (const void*)ctx,                      ctx->gpr[1]._u32[0], ctx->gpr[2]._u32[0],
                      ctx->gpr[3]._u32[0], ctx->gpr[4]._u32[0]);
              fflush(stderr);
          }
      } }
    /* WWS buffer-resolution probe: GetLogicalBuffer reads bufferSetArray at
     * 0xDF0 + (jobNum<<6) + (logBufSet<<2), so the raw address encodes both.
     * Log them (capped) to see which set each command -- especially RunJob --
     * resolves to. Uses the RAW lsa before 16-byte alignment masking.
     * SPU_WWS_PROBE=1 (it was always on, which put a test on every lqd). */
    if (spu_ls_wws_probe_on() && ctx->image_id == 2 && ctx->policy_mode && lsa >= 0xDF0 && lsa < 0xEB0) {
        extern int g_wws_read_probe;
        if (g_wws_read_probe < SPU_WWS_READ_CAP) {
            g_wws_read_probe++;
            uint32_t off = lsa - 0xDF0;
            fprintf(stderr, "[wws-res] bufferSetArray read jobNum=%u logBufSet=%u off=0x%X\n",
                    off >> 6, (off >> 2) & 0xF, off);
        }
    }
}

/* KZ3 patch 1035: the hot LS accessors and SPU helpers are forced inline. Plain `static inline` was not
 * enough: in the large lifted functions GCC's growth limits left out-of-line copies (spu round 21 profile:
 * spu_ls_read128 1.2 %, spu_shufb 5.3 % of the level's SPURS thread samples). Since v0.18.0 the LS
 * accessors' diagnostics sit behind one gate per direction upstream (edf994c0), which covers 1035's
 * old WWS-probe range test. */
#if defined(__GNUC__) || defined(__clang__)
#  define SPU_HOT static inline __attribute__((always_inline))
#elif defined(_MSC_VER)
#  define SPU_HOT static __forceinline
#else
#  define SPU_HOT static inline
#endif

/* The read diagnostics, then g_spu_ls_rdiag recomputed: it drops to 0 once
 * none is armed (the first call also settles g_spu_ls_watch_n). */
static SPU_NOINLINE_COLD void spu_ls_read_diag(const spu_context* ctx, uint32_t lsa)
{
    spu_ls_read_probe(ctx, lsa);
    const uint32_t a = lsa & SPU_LS_MASK & ~0xFu;
    spu_ls_watch_hit2(a, 0, &ctx->ls[a], (uint32_t)ctx->pc & SPU_LS_MASK,
                      ctx->gpr[0]._u32[0] & SPU_LS_MASK);
    g_spu_ls_rdiag = g_spu_ls_probe || spu_ls_wws_probe_on() || g_spu_ls_watch_n != 0;
}

SPU_HOT u128 spu_ls_read128(const spu_context* ctx, uint32_t lsa)
{
    u128 v;
    if (__builtin_expect(g_spu_ls_rdiag != 0, 0))
        spu_ls_read_diag(ctx, lsa);
    lsa &= SPU_LS_MASK & ~0xFu;
    const uint8_t* p = &ctx->ls[lsa];
#if defined(__ARM_NEON)
    vst1q_u8(v._u8, vrev32q_u8(vld1q_u8(p)));     /* ldr q; rev32 */
#elif SPU_LS_VEC
    _mm_storeu_si128((__m128i*)v._u8, spu_ls_bswap_words(_mm_loadu_si128((const __m128i*)p)));
#elif SPU_LS_FAST
    uint32_t w0, w1, w2, w3;
    memcpy(&w0, p,      4); memcpy(&w1, p + 4,  4);
    memcpy(&w2, p + 8,  4); memcpy(&w3, p + 12, 4);
    v._u32[0] = SPU_BSWAP32(w0); v._u32[1] = SPU_BSWAP32(w1);
    v._u32[2] = SPU_BSWAP32(w2); v._u32[3] = SPU_BSWAP32(w3);
#else
    for (int i = 0; i < 4; i++) {
        v._u32[i] = ((uint32_t)p[i*4]     << 24) |
                    ((uint32_t)p[i*4 + 1] << 16) |
                    ((uint32_t)p[i*4 + 2] <<  8) |
                    (uint32_t)p[i*4 + 3];
    }
#endif
    return v;
}

static SPU_NOINLINE_COLD void spu_ls_write_probe_pre(spu_context* ctx, uint32_t lsa, u128 val)
{
    if (lsa == 0x1320 && ctx->image_id == 2 && ctx->policy_mode) {
        extern int g_wws_code_probe;   /* defined in spu_channels.c, capped */
        if (g_wws_code_probe < SPU_WWS_CODE_CAP) {
            g_wws_code_probe++;
            uint32_t codeLsa = val._u32[0];
            #define _RD32(o) (((uint32_t)ctx->ls[o]<<24)|((uint32_t)ctx->ls[(o)+1]<<16)| \
                              ((uint32_t)ctx->ls[(o)+2]<<8)|ctx->ls[(o)+3])
            uint32_t loadJob = _RD32(0x12D0), nextLoad = _RD32(0x12C0), runJob = _RD32(0x12E0);
            /* GetLogicalBuffer keys the bufferSet on jobNum(=loadJobNum): row at
             * 0xDF0 + jobNum*64. Dump THAT row (and job0's) so we see which set
             * the code resolves from. codeLsa>>10 = the resolved page. */
            fprintf(stderr, "[wws-code] codeLS=0x%05X (page 0x%X) loadJobNum=0x%X nextLoad=0x%X runJobNum=0x%X\n",
                    codeLsa & 0x3FFFF, (codeLsa>>10)&0xFF, loadJob, nextLoad, runJob);
            uint32_t row = (loadJob <= 3) ? (0xDF0 + loadJob*64) : 0xDF0;
            const uint8_t* bs = &ctx->ls[row];
            fprintf(stderr, "  bufferSetArray[job=0x%X @0x%X]:", loadJob, row);
            for (int i = 0; i < 32; i += 4)
                fprintf(stderr, " %02X%02X%02X%02X", bs[i],bs[i+1],bs[i+2],bs[i+3]);
            const uint8_t* lc = &ctx->ls[0xC00];
            fprintf(stderr, "\n  loadCommands[0xC00]:");
            for (int i = 0; i < 0x80; i += 4)
                fprintf(stderr, " %02X%02X%02X%02X", lc[i],lc[i+1],lc[i+2],lc[i+3]);
            fprintf(stderr, "\n");
            #undef _RD32
        }
    }
}
/* SPU_SMC_WATCH, out of line: g_spu_smc_watch is -1 until read, then 0/1. */
extern int g_spu_smc_watch;
static SPU_NOINLINE_COLD void spu_ls_write_probe_smc(spu_context* ctx, uint32_t lsa, const uint8_t* p)
{
    if (g_spu_smc_watch < 0) g_spu_smc_watch = getenv("SPU_SMC_WATCH") ? 1 : 0;
    /* SPU_SMC_WATCH=<img>: self-modification detector. Log any store whose
     * target LS line falls inside that image's CODE segment (the segment
     * bounds come from SPU_SMC_LO/HI, default the pm_wwsjob range 0xA00..
     * 0x3700). A hit proves the guest rewrites its own instructions -- which
     * a static recompiler cannot follow. */
    { static int s = -2; static uint32_t lo, hi, img;
      if (s == -2) { const char* e = getenv("SPU_SMC_WATCH");
        s = e ? atoi(e) : -1; img = (uint32_t)s;
        const char* l = getenv("SPU_SMC_LO"); lo = l ? (uint32_t)strtoul(l,0,0) : 0xA00;
        const char* h = getenv("SPU_SMC_HI"); hi = h ? (uint32_t)strtoul(h,0,0) : 0x3700; }
      if (s >= 0 && (uint32_t)ctx->image_id == img && lsa >= lo && lsa < hi) {
          static int _n = 0;
          if (PS3_LOG_FIRST(_n, 48))
              fprintf(stderr, "[spu-SMC] img=%d WROTE CODE @0x%05X (pc=0x%05X) = %02X%02X%02X%02X\n",
                      ctx->image_id, lsa, (uint32_t)ctx->pc & SPU_LS_MASK,
                      p[0], p[1], p[2], p[3]);
      } }
}

/* The write diagnostics, after the store, then g_spu_ls_wdiag recomputed. */
static SPU_NOINLINE_COLD void spu_ls_write_diag(spu_context* ctx, uint32_t lsa, u128 val)
{
    const uint8_t* p = &ctx->ls[lsa];
    /* WWS code-buffer probe (SPU_WWS_PROBE=1): LBP's ChangeLoadToRunJob
     * dispatches to LS[0x1320] (= lsaJobCodeBuffer in LBP's layout) +
     * entryOffset. When TecRunJob writes that code-buffer LS address, dump the
     * RunJob decision inputs so we can see why it resolves to an empty buffer:
     * the resolved address, the whole bufferSetArray (0xDF0), and the live
     * loadCommands (0xC00) whose RunJob command (commandNum==5) names the code
     * buffer set. None of those is the stored line, so it can run after the
     * store. */
    if (spu_ls_wws_probe_on() && lsa == 0x1320 && ctx->image_id == 2 && ctx->policy_mode)
        spu_ls_write_probe_pre(ctx, lsa, val);
    spu_ls_watch_hit2(lsa, 1, p, (uint32_t)ctx->pc & SPU_LS_MASK,
                      ctx->gpr[0]._u32[0] & SPU_LS_MASK);
    if (g_spu_smc_watch != 0)                      /* -1 until the probe reads it */
        spu_ls_write_probe_smc(ctx, lsa, p);
    g_spu_ls_wdiag = spu_ls_wws_probe_on() || g_spu_smc_watch || g_spu_ls_watch_n != 0;
}

SPU_HOT void spu_ls_write128(spu_context* ctx, uint32_t lsa, u128 val)
{
    lsa &= SPU_LS_MASK & ~0xFu;
    uint8_t* p = &ctx->ls[lsa];
#if defined(__ARM_NEON)
    vst1q_u8(p, vrev32q_u8(vld1q_u8(val._u8)));   /* rev32; str q */
#elif SPU_LS_VEC
    _mm_storeu_si128((__m128i*)p, spu_ls_bswap_words(_mm_loadu_si128((const __m128i*)val._u8)));
#elif SPU_LS_FAST
    uint32_t w0 = SPU_BSWAP32(val._u32[0]), w1 = SPU_BSWAP32(val._u32[1]);
    uint32_t w2 = SPU_BSWAP32(val._u32[2]), w3 = SPU_BSWAP32(val._u32[3]);
    memcpy(p,      &w0, 4); memcpy(p + 4,  &w1, 4);
    memcpy(p + 8,  &w2, 4); memcpy(p + 12, &w3, 4);
#else
    for (int i = 0; i < 4; i++) {
        uint32_t w = val._u32[i];
        p[i*4]     = (uint8_t)(w >> 24);
        p[i*4 + 1] = (uint8_t)(w >> 16);
        p[i*4 + 2] = (uint8_t)(w >>  8);
        p[i*4 + 3] = (uint8_t)w;
    }
#endif
    if (__builtin_expect(g_spu_ls_wdiag != 0, 0))
        spu_ls_write_diag(ctx, lsa, val);
}

/* KZ3 patch 1082 (spu round 65): LS accessors with the context's LS base and the debug gates taken once per lifted
 * function. The lifted code is built with -fno-strict-aliasing, so every store (each ctx->gpr[] write, each LS
 * store) forces the next spu_ls_read128/write128 to reload g_spu_ls_probe, ctx->ls and g_spu_ls_watch_n (and the
 * write's g_spu_smc_watch): ~5 instructions of every LS access in a hot loop (re-notes-spu Round 64 s.4). The
 * lifter (spu_lifter.py, emit_source) now opens every function that touches LS with SPU_LS_LOCALS, and the lifted
 * source maps spu_ls_read128/write128 onto the _l forms below.
 * Exactness: ctx->ls is set when the context is created (spu_context_init, spu_raw) and never changes while a lifted
 * function runs. The gates only go from -1 (env not read yet) to their env value, inside the probes themselves; a
 * snapshot taken while any gate is non-zero (including -1) sends every access of that function through the full
 * accessor, which reads the live gates, so the env is still read on first use and every armed probe still fires.
 * With all gates 0 they stay 0, and the full accessor's gated branches are all not-taken: the _l fast path below
 * is that accessor with those branches removed. The WWS range probes (no gate: image 2 in policy mode, raw lsa
 * 0xDF0..0xEAF on reads, 0x1320 on writes) stayed on the fast path until patch 1100 put them behind the gates. */
/* KZ3 patch 1100 (spu round 73): the WWS range probes (spu_ls_read_probe's bufferSetArray reads, raw lsa
 * 0xDF0..0xEAF, and spu_ls_write_probe_pre's code-buffer writes at 0x1320, both in image 2's policy-mode context, the
 * context every WWS job runs in) only print, each up to its cap (48 and 6 lines, reached in the first seconds of
 * a K2 run); after that they do nothing, yet every LS load and store of every job still tested the range (3 and 2
 * instructions per access). The snapshot is now two gates: bit 0 for loads (SPU_LS_LOWREAD, a watchpoint, or the
 * read probe below its cap), bit 1 for stores (a watchpoint, SPU_SMC_WATCH, or the code probe below its cap). A
 * set bit sends that kind of access through the full accessor (which keeps every probe); a clear bit takes the
 * fast path, now without the range tests: the probes they guarded would have done nothing. */
/* KZ3 patch 1118 (spu round 103, upstream PR #445): the snapshot is the two per-direction gates of the full accessor.
 * g_spu_ls_rdiag / g_spu_ls_wdiag are -1 until the first access through the full accessor settles them and then count
 * exactly what the five tests above counted (watchpoints, SPU_LS_LOWREAD, SPU_SMC_WATCH), with the WWS probes now
 * opt-in (SPU_WWS_PROBE) instead of armed until their print caps: 2 loads per lifted function entry instead of 5, and
 * the fast path from the first settled access instead of after the WWS caps. */
static inline int spu_ls_dbg_armed(void)
{
    return (g_spu_ls_rdiag != 0) | ((g_spu_ls_wdiag != 0) << 1);
}
#define SPU_LS_LOCALS                                                                                  \
    uint8_t* const spu__ls = ctx->ls;                                                                  \
    const int spu__lsdbg = spu_ls_dbg_armed();                                                         \
    (void)spu__ls; (void)spu__lsdbg;
/* KZ3 patch 1107 (spu round 79): the gated accessors out of line. spu_ls_read128/write128 are always_inline (1035),
 * so every LS access of a lifted function carried its own inlined copy of the full accessor on the cold side of the
 * 1100 gate, and GCC kept the masked address twice (one for each side): 2 instructions per load more on the hot path
 * (job 255's 0x5868 loop: `mov`, `and` per load) and a large cold tail. The cold side is now one call to these
 * noinline copies: same accessor, same raw lsa, same probes. -DSPU_LS_COLD=0 = old (inlined). */
#ifndef SPU_LS_COLD
#  define SPU_LS_COLD 1
#endif
#if SPU_LS_COLD
static __attribute__((noinline, cold)) u128 spu_ls_read128_gated(const spu_context* ctx, uint32_t lsa)
{
    return spu_ls_read128(ctx, lsa);
}
static __attribute__((noinline, cold)) void spu_ls_write128_gated(spu_context* ctx, uint32_t lsa, u128 val)
{
    spu_ls_write128(ctx, lsa, val);
}
#else
#  define spu_ls_read128_gated spu_ls_read128
#  define spu_ls_write128_gated spu_ls_write128
#endif
SPU_HOT u128 spu_ls_read128_l(const spu_context* ctx, const uint8_t* ls, int dbg, uint32_t lsa)
{
    if (__builtin_expect(dbg & 1, 0)) return spu_ls_read128_gated(ctx, lsa);   /* KZ3 patch 1100: read gate */
    const uint8_t* p = ls + (lsa & (SPU_LS_MASK & ~0xFu));
    u128 v;
    uint32_t w0, w1, w2, w3;
    memcpy(&w0, p,      4); memcpy(&w1, p + 4,  4);
    memcpy(&w2, p + 8,  4); memcpy(&w3, p + 12, 4);
    v._u32[0] = SPU_BSWAP32(w0); v._u32[1] = SPU_BSWAP32(w1);
    v._u32[2] = SPU_BSWAP32(w2); v._u32[3] = SPU_BSWAP32(w3);
    return v;
}
SPU_HOT void spu_ls_write128_l(spu_context* ctx, uint8_t* ls, int dbg, uint32_t lsa, u128 val)
{
    if (__builtin_expect(dbg & 2, 0)) { spu_ls_write128_gated(ctx, lsa, val); return; }   /* KZ3 patch 1100: write gate */
    lsa &= SPU_LS_MASK & ~0xFu;
    uint8_t* p = ls + lsa;
    uint32_t w0 = SPU_BSWAP32(val._u32[0]), w1 = SPU_BSWAP32(val._u32[1]);
    uint32_t w2 = SPU_BSWAP32(val._u32[2]), w3 = SPU_BSWAP32(val._u32[3]);
    memcpy(p,      &w0, 4); memcpy(p + 4,  &w1, 4);
    memcpy(p + 8,  &w2, 4); memcpy(p + 12, &w3, 4);
}

/* ---------------------------------------------------------------------------
 * Preferred slot extraction
 *
 * SPU instructions operate on the "preferred slot" of a 128-bit register,
 * which is the leftmost (highest-address in big-endian) element.
 * For word operations, preferred slot = element 0 of the _u32 array
 * (since our u128 stores big-endian element order).
 * -----------------------------------------------------------------------*/
static inline uint32_t spu_preferred_u32(const u128* reg)
{
    return reg->_u32[0];
}

static inline int32_t spu_preferred_s32(const u128* reg)
{
    return reg->_s32[0];
}

static inline float spu_preferred_f32(const u128* reg)
{
    return reg->_f32[0];
}

static inline uint64_t spu_preferred_u64(const u128* reg)
{
    return reg->_u64[0];
}

/* Create a register with a value splatted to the preferred word slot */
static inline u128 spu_make_preferred_u32(uint32_t val)
{
    u128 r;
    memset(&r, 0, sizeof(r));
    r._u32[0] = val;
    return r;
}

/* ---------------------------------------------------------------------------
 * Channel read/write helpers
 * -----------------------------------------------------------------------*/
/* `value` stays the head, and `count` the number of entries, so the many places
 * that read those two fields directly keep working unchanged.
 *
 * Write and read are serialised by a per-channel spinlock. A mailbox has its
 * producer and consumer on different host threads (PPU MMIO store vs the SPU's
 * rdch), and unlocked `count++` / `count--` lose updates: Tornado Outbreak's
 * raw SPU consumed one mailbox word while the PPU queued the next, count landed
 * on 0 with a word still queued, and the PPU waited forever for a reply to a
 * command the SPU never saw. The reader could also see the new count before
 * the new value. Plain reads of `count` elsewhere stay lock-free. */
#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
#define SPU_CH_LOCK(ch)   while (_InterlockedExchange(&(ch)->lock, 1)) _mm_pause()
#define SPU_CH_UNLOCK(ch) _InterlockedExchange(&(ch)->lock, 0)
#else
#define SPU_CH_LOCK(ch)   while (__atomic_exchange_n(&(ch)->lock, 1, __ATOMIC_ACQUIRE)) {}
#define SPU_CH_UNLOCK(ch) __atomic_store_n(&(ch)->lock, 0, __ATOMIC_RELEASE)
#endif

static inline void spu_channel_write(spu_channel* ch, uint32_t val)
{
    SPU_CH_LOCK(ch);
    if (ch->count >= SPU_CHANNEL_CAP) {
        /* Full. Hardware does not accept the write at all -- the sender polls
         * the free-slot count first -- so the NEW word is what is lost.
         *
         * Dropping the oldest instead silently REORDERS the queue, which is
         * worse than losing a word: a reader taking a fixed-length message off
         * the mailbox then gets a prefix of one message spliced to the tail of
         * the next, and every field after the splice is garbage that still
         * looks plausible. The Orange Box sends CB.SPU a five-word descriptor
         * from five consecutive call sites -- one more than the mailbox is
         * deep -- so it meets this on every send. */
        SPU_CH_UNLOCK(ch);
        return;
    }
    ch->q[(ch->head + ch->count) % SPU_CHANNEL_CAP] = val;
    ch->value = ch->q[ch->head];
    ch->count++;
    SPU_CH_UNLOCK(ch);
}

static inline uint32_t spu_channel_read(spu_channel* ch)
{
    SPU_CH_LOCK(ch);
    uint32_t val = ch->value;
    if (ch->count) {
        ch->head = (ch->head + 1u) % SPU_CHANNEL_CAP;
        if (ch->count > 1) ch->value = ch->q[ch->head];
        ch->count--;
    }
    SPU_CH_UNLOCK(ch);
    return val;
}

static inline int spu_channel_has_data(const spu_channel* ch)
{
    return ch->count > 0;
}

/* ---------------------------------------------------------------------------
 * SPU_DRAIN trampoline execution model (faithful-adopt, from canersaka's fork).
 *
 * Replaces the musttail SPU_TAILCALL chain: a cross-function transfer sets
 * ctx->pc + g_spu_trampoline_fn and RETURNS (unwinds the host stack); the
 * enclosing SPU_DRAIN loop re-enters. This keeps the host stack bounded and
 * gives ONE central per-transfer hook (lockstep tick, later flight recorder).
 * The lifter (tools/spu_lifter.py) emits: calls as a bracketed nested host call
 * + SPU_DRAIN; tail/indirect branches as trampoline-set + return; `bi $r0` as
 * SPU_RET. Hooks below are STUBS for now (spu_drain.c) -- lockstep/fltrec land
 * in later milestones.
 * -----------------------------------------------------------------------*/
#if defined(_MSC_VER)
#  define SPU_THREAD_LOCAL __declspec(thread)
#else
#  define SPU_THREAD_LOCAL __thread
#endif

/* Indirect-branch dispatcher (spu_channels.c): resolves ctx->pc to a lifted
 * function in the active image and runs it. Referenced by SPU_RET/SPU_DRAIN. */
SPU_ABI void spu_indirect_branch(spu_context* ctx);

/* Pending cross-function transfer target; NULL when none. Thread-local: each
 * spu_context is pinned to one host thread for its lifetime. */
/* KZ3 patch 1017: a field of the context (was thread-local, see tramp_fn). Every
 * user (runtime and lifted code) has its spu_context* in scope as `ctx`. */
#define g_spu_trampoline_fn ((ctx)->tramp_fn)

/* Ring of the last PCs this SPU thread executed, for the unlifted-branch
 * report. The dispatcher records indirect branches; SPU_DRAIN records every
 * trampoline hop, which is the one that actually precedes a bad branch. */
#define g_spu_pch   ((ctx)->pch_ring)
#define g_spu_pch_n ((ctx)->pch_n)

/* Central per-transfer hooks (stubbed in spu_drain.c until their milestones). */
void yz_lockstep_tick(spu_context* ctx);             /* round-robin token gate */
/* Complete ordered hop; the launch-only ABI above does not tick lockstep. */
void spu_drain_hop(spu_context* ctx, void (SPU_ABI *fn)(spu_context*));
extern unsigned g_spu_stack_reset_count; /* read-only outside registration */
static inline int spu_stack_reset_needed(const spu_context* ctx)
{
    unsigned count = __atomic_load_n(&g_spu_stack_reset_count, __ATOMIC_ACQUIRE);
    return count && ctx->host_depth && !ctx->policy_mode;
}
/* KZ3 patch 1039 (spu round 28): the per-transfer and per-call hooks below run once per trampoline step and
 * once per lifted call (~10-12 % of the level's SPU job samples in spu round 27, all out-of-line calls into
 * functions whose work is mostly env-gated diagnostics). Their common case is now inline; the full bodies
 * (spu_task_launch_check_full, spu_drain_call_full in spu_drain.c) run whenever a diagnostic env is set, a
 * pm flow capture targets this context, or KZ3_SPU_FASTCG is below 1039 (then g_spu_launch_diag = 1 and
 * g_spu_depth_max stays 0, so both inline tests fail without a flag of their own: no extra load per hook). */
void spu_task_launch_check_full(spu_context* ctx, void* fn); /* SPURS task-launch */
/* KZ3 patch 1068: an event mark in the [pm-end] ring: kind 1 interrupt taken (pc = srr0), 2 iret register restore
 * (pc = resume pc), 3 restart dispatch (longjmp to the driver), 4 drain resume at a lifted entry, 5 driver restart
 * entry (case 2); bits 20-27 = host depth. */
#define spu_recent_mark(ctx, kind, pcv) \
    ((ctx)->recent_pc[(ctx)->recent_n++ & 255] = ((uint32_t)(kind) << 28) | (((uint32_t)(ctx)->host_depth & 0xFFu) << 20) | \
                                                 ((uint32_t)(pcv) & 0x3FFFFu))
void spu_check_stack_reset(spu_context* ctx, void (SPU_ABI *fn)(spu_context*));
void spu_launch_ls0_end(spu_context* ctx);
extern int g_spu_launch_diag;              /* 1: always the full hook (diagnostics or KZ3_SPU_FASTCG < 1039) */
extern uint32_t g_spu_depth_max;           /* spu_depth_guard's limit, 0 until its first call (or always,
                                              when KZ3_SPU_FASTCG < 1039) */
extern volatile unsigned g_spu_stack_reset_n; /* registered stack-reset entries (spu_channels.c) */
extern void* volatile g_pm_flow_ctx;
extern volatile int g_yz_lockstep_on;
static inline __attribute__((always_inline)) void spu_task_launch_check(spu_context* ctx, void* fn)
{
    if (__builtin_expect(g_spu_launch_diag | (g_pm_flow_ctx == (void*)ctx), 0)) {
        spu_task_launch_check_full(ctx, fn);
        return;
    }
    const uint32_t pc = (uint32_t)ctx->pc & SPU_LS_MASK;
    ctx->recent_pc[ctx->recent_n++ & 255] = pc;
    if (__builtin_expect(g_spu_stack_reset_n != 0, 0) && ctx->host_depth && !ctx->policy_mode)
        spu_check_stack_reset(ctx, (void (SPU_ABI *)(spu_context*))fn);
    /* same test as the full hook: a job branching to LS 0 (not on the first step) is complete */
    if (__builtin_expect(ctx->steps++ && pc == 0, 0) && !ctx->policy_mode && ctx->image_id > 0)
        spu_launch_ls0_end(ctx);
}
/* Restore image_id after a call-bracket (adopt-on-serve); re-applies the
 * persistent LS-0xA00 workload module if one is set. KZ3 patch 1039: inline (was an out-of-line call per
 * lifted call). */
static inline __attribute__((always_inline)) void spu_img_restore(spu_context* ctx, int32_t saved_img)
{
    ctx->image_id = ctx->module_img_a00 ? ctx->module_img_a00 : saved_img;
}
/* Wake a host thread blocked in a channel wait (channel-stall milestone). */
void spu_ch_wake(spu_context* ctx);
/* Runaway lifted-call recursion guard. A lifted brsl/bisl nests a real host
 * call frame, so an SPU loop the lifter lowered as a CALL rather than a
 * transfer recurses until the host stack dies -- surfacing as a bare
 * STACKOVERFLOW backtrace of unsymbolised RVAs that says nothing about which
 * SPU code is looping. Report the SPU pc/image once and halt instead.
 * SPU_HOST_DEPTH_MAX overrides the limit. */
void spu_depth_guard(spu_context* ctx);
extern uint32_t g_spu_depth_guard_limit; /* initialized by spu_depth_guard */
static inline void spu_depth_guard_check(spu_context* ctx)
{
    /* Zero initializes (and preserves a configured zero); upper-half calls
     * must still record the same diagnostic ring before the final limit. */
    uint32_t limit = g_spu_depth_guard_limit;
    if (!limit || ctx->host_depth >= limit / 2) spu_depth_guard(ctx);
}
int  spu_tailret_enabled(void);
/* Take a pending SPU interrupt (spu_drain.c): srr0 <- ctx->pc, int_enable <- 0,
 * decode the guest-planted branch at LS 0 into ctx->pc, and return the
 * dispatcher to run instead of the interrupted transfer. Returns `tf`
 * unchanged (interrupt not taken) if LS 0 holds no branch instruction. */
void (SPU_ABI *spu_take_interrupt(spu_context* ctx,
                          void (SPU_ABI *tf)(spu_context*)))(spu_context*);
/* SPU_IRQWAIT_DIAG=1 (spu_drain.c): interrupts enabled with nothing pending to
 * take. A guest that enables interrupts and spins until its handler runs (a
 * job manager waiting on an event) reports what it is waiting on every 2^22
 * such dispatches. g_spu_irqwait_diag is -1 until the first call reads the
 * variable, then 0/1, so with it off the dispatch loop pays one load. */
extern int g_spu_irqwait_diag;
void spu_irqwait_diag(spu_context* ctx);

/* Drain a translated call up to its explicit architectural return PC. */
void spu_drain_call_full(spu_context* ctx, uint32_t return_pc);
/* KZ3 patch 1039: the callee returned normally (SPU_RET with host_depth > 0 leaves no pending transfer and pc
 * at the link) in nearly every call; the full drain then only ran spu_depth_guard (its limit test, plus a ring of
 * recent drain sites shared by all SPU host threads) and cleared drain_ret_pc. Do that inline. The ring is
 * diagnostic only: drains that take the full path still record their sites. */
static inline __attribute__((always_inline)) void spu_drain_call(spu_context* ctx, uint32_t return_pc)
{
    if (__builtin_expect(!ctx->tramp_fn &&
                         !(((uint32_t)ctx->pc ^ return_pc) & SPU_LS_MASK) && ctx->host_depth < g_spu_depth_max, 1)) {
        ctx->drain_ret_pc = 0;
        return;
    }
    spu_drain_call_full(ctx, return_pc);
}

/* KZ3 patch 1096 (spu round 71): direct hops between lifted functions. A cross-function transfer used to set the
 * pending trampoline and return to the enclosing drain loop, which ran its per-hop hooks and called the target
 * (indirect transfers: the full resolver spu_indirect_branch, then spu_lookup over every image registered at that
 * LS address). In the audio mixer jobs that round trip was ~20 % of the SPU thread (re-notes-spu Round 70/71).
 * With a guaranteed tail call (clang, GCC >= 15 musttail) the lifted code now jumps to the target itself whenever
 * the drain's hooks would do nothing but bookkeeping: no lockstep, no launch diagnostics, no stack-reset entry
 * that could match, no pending enabled interrupt. It then does the same bookkeeping (recent-pc ring, step count,
 * drain_ret_pc). Indirect hops also need the resolver's answer to be a plain lookup: spu_ib_direct (spu_channels.c)
 * checks every condition under which spu_indirect_branch would do anything else and returns its lookup result,
 * or 0 (then the old trampoline path runs). The host stack does not grow (tail calls). KZ3_SPU_HOP=0 = old path;
 * any dispatch diagnostic switch (SPU_TAILRET, SPU_JOBTRACE, SPU_POLLTRACE, ...) also turns it off. */
typedef void (SPU_ABI *spu_hop_fn)(spu_context*);
/* KZ3 patch 1097 (spu round 72): a computed hop to ctx->hop_ret_pc (the innermost open bracket's return pc) returns
 * to the host caller with pc = the target and nothing pending. The old path set the resolver trampoline and returned;
 * the bracket's drain then saw "resolver pending, pc == its return pc" and returned before any hook (the first test
 * of spu_drain_call_body's loop); with nothing pending the inline spu_drain_call takes its own fast path (same depth
 * limit test), and spu_drain_call_body's loop ends on the same pc test. Skipped while the frame-trace job bracket
 * (g_kz3_wtrace, closed by spu_drain_call_full) is armed. 4.5-5.3 M such hops per 10 s in K2 (spu round 71). */
extern void (*g_kz3_wtrace)(const char*, int, uint32_t, uint64_t, uint64_t);
extern int g_spu_hop_on;                                  /* -1 = not decided yet, 0 = off, 1 = on (spu_drain.c) */
void spu_hop_init(void);                                  /* spu_drain.c: decides g_spu_hop_on (env) */
spu_hop_fn spu_ib_direct(spu_context* ctx, uint32_t t);   /* spu_channels.c */
static inline __attribute__((always_inline)) int spu_hop_ok(const spu_context* ctx)
{
    return __builtin_expect(g_spu_hop_on > 0, 1) && !g_yz_lockstep_on && !g_spu_launch_diag &&
           g_pm_flow_ctx != (void*)ctx && !(g_spu_stack_reset_n && ctx->host_depth && !ctx->policy_mode) &&
           !(ctx->int_enable && (spu_event_load(ctx) & ctx->event_mask));
}
static inline __attribute__((always_inline)) void spu_hop_note(spu_context* ctx, uint32_t pc)
{
    ctx->recent_pc[ctx->recent_n++ & 255] = pc;
    ctx->steps++;
    ctx->drain_ret_pc = ctx->hop_ret_pc;
}
#if defined(__clang__) || (defined(__GNUC__) && __GNUC__ >= 15)
#  define SPU_HOP_DIRECT 1
#  define SPU_HOP_TAIL(call) __attribute__((musttail)) return call
#else
#  define SPU_HOP_DIRECT 0
#  define SPU_HOP_TAIL(call) do { call; return; } while (0)
#endif
/* static transfer to lifted function F at LS address A (A != 0) */
#define SPU_HOP(ctx, A, F) do {                                                                  \
        (ctx)->pc = (A);                                                                         \
        if (SPU_HOP_DIRECT && spu_hop_ok(ctx)) { spu_hop_note((ctx), (A)); SPU_HOP_TAIL(F(ctx)); } \
        g_spu_trampoline_fn = (F);                                                               \
        return;                                                                                  \
    } while (0)
/* computed transfer (bi/biz/binz... not a return) to the address in T */
#define SPU_IB_HOP(ctx, T) do {                                                                  \
        (ctx)->pc = (T);                                                                         \
        if (SPU_HOP_DIRECT && g_spu_hop_on > 0) {                                                \
            if (((uint32_t)(ctx)->pc & SPU_LS_MASK) == (ctx)->hop_ret_pc && (ctx)->hop_ret_pc &&  \
                !g_kz3_wtrace) return;   /* KZ3 patch 1097: the drain would only return */      \
            const spu_hop_fn _hf = spu_ib_direct((ctx), (uint32_t)(ctx)->pc & SPU_LS_MASK);      \
            if (_hf) {                                                                           \
                (ctx)->pc &= SPU_LS_MASK;                                                        \
                spu_hop_note((ctx), (uint32_t)(ctx)->pc);                                        \
                SPU_HOP_TAIL(_hf(ctx));                                                          \
            }                                                                                    \
        }                                                                                        \
        g_spu_trampoline_fn = spu_indirect_branch;                                               \
        return;                                                                                  \
    } while (0)
/* KZ3 patch 1098 (spu round 73): lift-time guesses for computed hops. A software-pipelined SPU loop closes with
 * `bi rX` where rX = selb(head, exit, cond) and head was loaded by `ila` (the audio mixer jobs' loops: 0xD100 ->
 * 0xD2DC -> 0xD100 ...); every iteration went through spu_ib_direct (an out-of-line call, the memo hash and load,
 * the registry load and an indirect jump: 9.9 % of the audio SPU thread in spu round 72). The lifter now finds
 * such constants (tools/spu_lifter.py compute_ib_guesses) and emits SPU_IB_HOP_G(ctx, T, SPU_IB_GUESS(ctx, G, F)...):
 * when the target equals G and spu_ib_guess_ok() holds, it is a direct tail call of F, the lifted function at G of
 * the same image. spu_ib_guess_ok() is spu_ib_direct's tests for that constant, each the same or stricter (a
 * stricter one only sends the hop down the old path), and the lookup is replaced by an image test: the lifted
 * TU's s_spu_ib_gid is its image id, set at registration only when spu_lookup(G, id) returns F for every guess
 * of the TU (spu_ib_guess_register; the registry is append-only and a lookup returns the first match in
 * registration order, so that answer never changes); spu_ib_direct asks the resident overlay first, then the
 * context's image, so the guess runs only when the resident overlay is that image, or there is none and the
 * context's image is. KZ3_SPU_IBGUESS=0 = the old path (one exe for an A/B); KZ3_HOP_STATS=1 counts guess hops. */
extern int g_spu_ib_guess;                 /* 0 off/undecided, 1 on, 2 on and counted (spu_drain.c spu_hop_init) */
extern volatile unsigned long long g_spu_ib_guess_n;
extern int g_kz3_pmend_ib;                 /* spu_channels.c */
extern void* volatile g_kz3_trace_ctx;     /* spu_channels.c */
extern int g_spu_ovl_skip_any;             /* spu_channels.c */
extern uint8_t g_spu_ovl_skip[512];        /* spu_channels.c s_ovl_skip (KZ3_OVL_SKIP_MAX) */
extern uint64_t g_spu_task_entry_bits[16]; /* spu_channels.c (patch 1097 filters) */
extern uint64_t g_spu_task_pol_bits[16];
extern int g_spu_task_pol_big;
#define SPU_IBG_TASKSET_TASK_LO 0x3000u    /* = SPU_TASKSET_TASK_LO (spu_channels.c, static assert there) */
#define SPU_IBG_JOB_RETURN_LS   0x3FF00u   /* = SPU_JOB_RETURN_LS */
int spu_ib_guess_register(const uint32_t* addrs, void (SPU_ABI *const* fns)(spu_context*), int n);
static inline __attribute__((always_inline)) int spu_ib_guess_ok(const spu_context* ctx, uint32_t g, int gid)
{
    if (g == 0 || g == 0xA00u || g == SPURS_TASKSET_PM_SYSCALL_LS || g == SPU_IBG_JOB_RETURN_LS || g == 0x4A40u ||
        g == SPURS_PM_EXIT_TO_KERNEL_LS || g == SPURS_PM_SELECT_WORKLOAD_LS)
        return 0;   /* constant: folds away (the lifter does not guess these) */
    if (__builtin_expect(g_spu_ib_guess <= 0 || gid <= 0, 0)) return 0;
    if (!(ctx->resident_ovl ? ctx->resident_ovl == gid : ctx->image_id == gid)) return 0;
    if (!spu_hop_ok(ctx)) return 0;
    if (ctx->irq_saved || g_kz3_pmend_ib != 0 || g_kz3_trace_ctx == (const void*)ctx || g_kz3_wtrace != 0 ||
        ctx->image_id == SPU_RESOLVER_ONLY_IMAGE_ID || ctx->resident_task)
        return 0;
    /* patch 1043/1044 skip or entry hook: spu_ib_direct's own test (the job manager's call of a marked module) */
    if (g_spu_ovl_skip_any && ctx->resident_ovl > 0 && ctx->resident_ovl < 512 && g_spu_ovl_skip[ctx->resident_ovl] &&
        ctx->image_id == 2 && g >= 0x4000 && g < 0x3E000 && (ctx->gpr[0]._u32[0] & SPU_LS_MASK) < 0x4000)
        return 0;
    if (g >= SPU_IBG_TASKSET_TASK_LO) {
        const unsigned ov = (unsigned)ctx->resident_ovl;
        if (g_spu_task_pol_big || ov >= 1024u || (g_spu_task_pol_bits[ov / 64] >> (ov % 64) & 1)) return 0;
        if (g_spu_task_entry_bits[(g >> 2) & 15] >> ((g >> 6) & 63) & 1) return 0;
    }
    for (unsigned slot = 0; slot < 4; ++slot)
        if (ctx->resident_code[slot].image_id && g >= ctx->resident_code[slot].lsa &&
            g - ctx->resident_code[slot].lsa < ctx->resident_code[slot].size)
            return 0;
    return 1;
}
/* one guess: target G, lifted function F of this image (inside SPU_IB_HOP_G only; s_spu_ib_gid is the lifted TU's) */
#define SPU_IB_GUESS(ctx, G, F)                                                                  \
        if (((uint32_t)(ctx)->pc & SPU_LS_MASK) == (G) && spu_ib_guess_ok((ctx), (G), s_spu_ib_gid)) { \
            if (__builtin_expect(g_spu_ib_guess > 1, 0)) g_spu_ib_guess_n++;                     \
            (ctx)->pc = (G);                                                                     \
            spu_hop_note((ctx), (G));                                                            \
            SPU_HOP_TAIL(F(ctx));                                                                \
        }
/* SPU_IB_HOP with lift-time guesses (GUESSES = SPU_IB_GUESS(...) ...), tried after the bracket-return test */
#define SPU_IB_HOP_G(ctx, T, GUESSES) do {                                                       \
        (ctx)->pc = (T);                                                                         \
        if (SPU_HOP_DIRECT && g_spu_hop_on > 0) {                                                \
            if (((uint32_t)(ctx)->pc & SPU_LS_MASK) == (ctx)->hop_ret_pc && (ctx)->hop_ret_pc &&  \
                !g_kz3_wtrace) return;   /* KZ3 patch 1097: the drain would only return */      \
            if (SPU_HOP_DIRECT) { GUESSES }                                                      \
            const spu_hop_fn _hf = spu_ib_direct((ctx), (uint32_t)(ctx)->pc & SPU_LS_MASK);      \
            if (_hf) {                                                                           \
                (ctx)->pc &= SPU_LS_MASK;                                                        \
                spu_hop_note((ctx), (uint32_t)(ctx)->pc);                                        \
                SPU_HOP_TAIL(_hf(ctx));                                                          \
            }                                                                                    \
        }                                                                                        \
        g_spu_trampoline_fn = spu_indirect_branch;                                               \
        return;                                                                                  \
    } while (0)
/* SPU_PCHIST=1: bucket SPU execution by the GPU module's own symbols.
 *
 * SPU_VRAMPC showed 3.7M VRAM writes from Host2Local_Body and ZERO from
 * DrawRect/DrawEdge, i.e. the rasteriser never writes a pixel. That leaves two
 * possibilities -- the draw commands never arrive, or they arrive and main
 * never dispatches them -- and the difference is whether DrawRect/DrawEdge are
 * ENTERED at all. This counts entries rather than writes, one increment per
 * trampoline hop, which is the cheapest place that sees every transfer of
 * control.
 *
 * Extents from the .symtab embedded in ps1_netemu (firmware file offset
 * 0x171100), so they are exact rather than guessed. */
static inline void spu_pchist_tick(const spu_context* ctx)
{
    static int en = -1;
    if (en < 0) en = getenv("SPU_PCHIST") ? 1 : 0;
    if (!en) return;
    static unsigned long long b[8][8], n;
    const unsigned sp = (unsigned)(ctx->spu_id & 7u);
    const uint32_t pc = (uint32_t)ctx->pc & SPU_LS_MASK;
    const int k = pc < 0x00188u ? 0
                : pc < 0x00350u ? 1     /* BlockClear */
                : pc < 0x00758u ? 2     /* Host2Local_Body */
                : pc < 0x00928u ? 3     /* Host2Local */
                : pc < 0x010F8u ? 4     /* Local2Local */
                : pc < 0x051E8u ? 5     /* main */
                : pc < 0x08700u ? 6     /* DrawRect */
                : pc < 0x1493Cu ? 7     /* DrawEdge */
                : 0;
    b[sp][k]++;
    if ((++n % 4000000ull) == 0) {
        static const char* nm[8] = { "other", "BlockClear", "H2L_Body",
            "Host2Local", "Local2Local", "main", "DrawRect", "DrawEdge" };
        fprintf(stderr, "[pchist] %llu hops\n", n);
        for (unsigned q = 0; q < 8; q++) {
            int any = 0;
            for (int j = 0; j < 8; j++) if (b[q][j]) any = 1;
            if (!any) continue;
            fprintf(stderr, "   spu%u", q);
            for (int j = 0; j < 8; j++)
                if (b[q][j]) fprintf(stderr, " %s=%llu", nm[j], b[q][j]);
            fprintf(stderr, "\n");
        }
        fflush(stderr);
    }
}

/* Drain the pending trampoline chain: run each queued transfer target until
 * none remain. The one central hook site for the faithful execution model. */
#define SPU_DRAIN(ctx) do {                                    \
        spu_depth_guard_check(ctx);                            \
        while (g_spu_trampoline_fn) {                           \
            /* SPU_TAILRET=1: a pending transfer whose target equals the   \
             * link register IS a return. SPU_RET only recognises `bi $r0`;\
             * code returning through another register (`bi $r6`, r6 = the \
             * link) lowers as a transfer, so the host frame opened by the \
             * matching brsl/bisl never pops and a poll loop nests a frame \
             * per iteration until the host stack dies. Off by default --  \
             * this changes core dispatch for every title. */              \
            if (spu_tailret_enabled() && (ctx)->host_depth > 0 &&          \
                (((uint32_t)(ctx)->pc & SPU_LS_MASK) ==                    \
                 ((ctx)->gpr[0]._u32[0] & SPU_LS_MASK))) {                 \
                g_spu_trampoline_fn = 0;                                   \
                break;                                                     \
            }                                                              \
            void (SPU_ABI *_tf)(spu_context*) = g_spu_trampoline_fn;    \
            g_spu_trampoline_fn = 0;                            \
            if (g_yz_lockstep_on) yz_lockstep_tick(ctx);       \
            spu_task_launch_check((ctx), (void*)_tf);          \
            if ((ctx)->int_enable &&                            \
                (spu_event_load(ctx) & (ctx)->event_mask))      \
                _tf = spu_take_interrupt((ctx), _tf);          \
            else if (__builtin_expect(g_spu_irqwait_diag != 0, 0) && \
                     (ctx)->int_enable)                         \
                spu_irqwait_diag(ctx);                         \
            spu_pchist_tick(ctx);                              \
            g_spu_pch[g_spu_pch_n++ & 7u] =                    \
                (uint32_t)((ctx)->pc & SPU_LS_MASK);           \
            _tf(ctx);                                          \
        }                                                      \
    } while (0)

/* A lifted cross-function branch with a known target (br, the conditional
 * branches, a fall-through into the next function). It used to set the
 * trampoline and return, and the enclosing drain loop called the target: a
 * host return, a loop pass and an indirect call per transfer. SPU_DIRECT
 * tail-calls the target instead (no host stack growth) when nothing the drain
 * loop does per step applies: the target is not LS 0 (a job's end), this is
 * not the run's first transfer (the LS 0 check counts steps from there), the
 * target is not in the stack-reset hint table, and no interrupt is pending
 * with interrupts enabled. Anything else takes the trampoline as before. Tail calls need
 * clang's musttail; other compilers always take the trampoline.
 * PS3_SPU_DIRECT=0 = always the trampoline; the diagnostics that watch each
 * drain step (SPU_LOCKSTEP, SPU_STEPTRACE, SPURS_PM_FLOW, ...) turn it off
 * too (spu_drain.c). */
extern volatile int g_spu_direct;                /* spu_drain.c: -1 unread, 0 off, 1 on */
extern uint8_t g_spu_stack_reset_hint[1024];     /* spu_channels.c, by (entry >> 2) & 1023 */
void spu_direct_init(void);
#if defined(__clang__) && defined(__has_attribute)
#  if __has_attribute(musttail)
#    define SPU_DIRECT_TAILCALLS 1
#  endif
#endif
#ifdef SPU_DIRECT_TAILCALLS
#define SPU_DIRECT(ctx, PC, FN) do {                                          \
        const uint32_t _dpc = (uint32_t)(PC);                                 \
        (ctx)->pc = _dpc;                                                     \
        if (__builtin_expect(g_spu_direct > 0, 1) && (_dpc & SPU_LS_MASK) &&  \
            (ctx)->steps && !g_spu_stack_reset_hint[(_dpc >> 2) & 1023u] &&    \
            !((ctx)->int_enable && ((ctx)->event_status & (ctx)->event_mask))) \
            __attribute__((musttail)) return FN(ctx);                         \
        g_spu_trampoline_fn = FN;                                             \
        return;                                                               \
    } while (0)
#else
#define SPU_DIRECT(ctx, PC, FN) do {                                          \
        (ctx)->pc = (PC);                                                     \
        g_spu_trampoline_fn = FN;                                             \
        return;                                                               \
    } while (0)
#endif

/* Depth-aware SPU link return (`bi $r0`): host `return` while a matched
 * brsl/bisl frame is live (host_depth>0); at 0 the frame was destroyed (task
 * resume / restack unwind) so dispatch to the link register instead -- faithful
 * to CBEA `bi` (branch to word 0 of RA). pc set unconditionally. */
#define SPU_RET(ctx) do {                                      \
        (ctx)->pc = (ctx)->gpr[0]._u32[0];                     \
        if ((ctx)->host_depth == 0)                            \
            g_spu_trampoline_fn = spu_indirect_branch;         \
        return;                                                \
    } while (0)

/* Host return through a NON-r0 link register. Sony's SPU compiler links
 * leaf/helper calls through r4/r5/r6/r8/r78 (`brsl $r4, helper` ...
 * `bi $r4`); SPU_RET would publish r0 as the return PC, which is not where
 * the guest is going, and spu_drain_call's return-address check can then
 * never match -- it restarts dispatch from r0's stale value instead. Same
 * host-frame return as SPU_RET, publishing the register actually branched. */
#define SPU_RET_REG(ctx, n) do {                                       (ctx)->pc = (ctx)->gpr[n]._u32[0];                             if ((ctx)->host_depth == 0)                                        g_spu_trampoline_fn = spu_indirect_branch;                 return;                                                    } while (0)

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* SPU_CONTEXT_H */
