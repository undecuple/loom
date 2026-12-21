/* addons/port_kit/native/spurs/pk_job_registry.h
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * Registry of native job bodies, called by the native job manager (and by the devjobs gate harness).
 * Registration happens once at extension start, from one thread; `pk_jobs_freeze` then closes it, after which
 * lookups are lock-free and safe from any worker. A key that is not registered is a "missing native job": the
 * manager reports it and stops. There is no fallback path. */
#ifndef PK_JOB_REGISTRY_H
#define PK_JOB_REGISTRY_H

#include "pk_job.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Result of pk_jobs_register. */
typedef enum pk_jobs_reg_status {
    PK_JOBS_REG_OK = 0,
    PK_JOBS_REG_DUP = 1,     /* the key is already registered */
    PK_JOBS_REG_ABI = 2,     /* desc->abi != PK_JOB_ABI_VERSION */
    PK_JOBS_REG_BAD = 3,     /* NULL desc, NULL body or NULL name */
    PK_JOBS_REG_FULL = 4,    /* PK_JOBS_MAX bodies already registered */
    PK_JOBS_REG_FROZEN = 5   /* pk_jobs_freeze was called */
} pk_jobs_reg_status;

#define PK_JOBS_MAX 512u

/* The desc must outlive the registry (static storage). */
int pk_jobs_register(const pk_job_desc* desc);
/* Close registration; lookups after this never lock. Idempotent. */
void pk_jobs_freeze(void);
int pk_jobs_frozen(void);
/* NULL when not registered. */
const pk_job_desc* pk_jobs_find(uint32_t key);
/* Validate args against the desc (params/consts/scratch sizes) and run the body. PK_JOB_ENOJOB when the key is not
 * registered, PK_JOB_EINVAL when the args do not fit the desc. */
int pk_jobs_run(uint32_t key, const pk_job_args* args, const pk_job_io* io);
/* Registered bodies in key order (for the M3 stopgap check and reports). */
size_t pk_jobs_count(void);
const pk_job_desc* pk_jobs_at(size_t i);
/* Count of registered bodies with any of `flags` (e.g. PK_JOB_F_STOPGAP). */
size_t pk_jobs_count_flags(uint32_t flags);
/* Registered bodies with any of `flags`, in key order: writes up to `max` of them to `out` (may be NULL when max is 0)
 * and returns how many there are in all. Lists the jobs still on the stopgap (PK_JOB_F_STOPGAP) for boot reports. */
size_t pk_jobs_list_flags(uint32_t flags, const pk_job_desc** out, size_t max);
/* The registry as JSON (schema "loom.job-manifest/1"): every registered body in key order with its key (tt:llllll),
 * name, image, flags and sizes, plus whether the registry is frozen. lift/spu/job_status.py reads it to build the job
 * status table. snprintf-style: writes at most cap - 1 bytes and a NUL (out may be NULL when cap is 0) and returns the
 * full length. A port writes it after pk_jobs_freeze, into its ignored local/ folder; it holds key numbers and job
 * names only, never game data. */
size_t pk_jobs_manifest_json(char* out, size_t cap);
/* pk_jobs_manifest_json written to `path` (through `path`.tmp and a rename). 0 on success, -1 on failure. */
int pk_jobs_write_manifest(const char* path);
/* Tests only: empty and unfreeze the registry (and stop and clear the job profiler). */
void pk_jobs_reset_for_tests(void);

/* ---- The job profiler (off by default) -----------------------------------------------------------------------------
 * While it runs, every pk_jobs_run / pk_jobs_run_queued call on a frozen registry adds to its key's counters for the
 * open frame: calls, time in the body, the longest call, bytes the body read (io->get) and wrote (io->put), atomics
 * (both CASes, event flag sets), time spent queued before a worker took the job, and calls that returned an error.
 * pk_jobprof_frame_end closes the frame into a bounded history; pk_jobprof_write dumps it as JSON (schema
 * "loom.job-profile/1"), which lift/spu/job_profile.py reads and ranks.
 *
 * Cost: off, one relaxed atomic load per call. On, two steady-clock reads, a counting copy of the io table and a few
 * relaxed atomic adds per call, nothing per byte. Calls before pk_jobs_freeze or for an unregistered key are not
 * counted. Call pk_jobprof_frame_end where the frame's jobs are done (the manager's frame sync point): a call still
 * running then is counted in the frame its counters land in. The dump holds key numbers, job names and counts only. */
typedef struct pk_jobprof_row {
    uint32_t key;
    uint64_t calls, time_ns, max_ns, bytes_in, bytes_out, atomics, wait_ns, errors;
} pk_jobprof_row;

#define PK_JOBPROF_DEFAULT_FRAMES 3600u /* a minute at 60 frames a second */

/* Start profiling with a history of max_frames closed frames (0 = PK_JOBPROF_DEFAULT_FRAMES; the oldest frames are
 * dropped first). Clears any earlier history and counters; frames are numbered from 1. */
void pk_jobprof_start(uint32_t max_frames);
/* PK_JOB_PROFILE in the environment: unset, empty or 0 leaves the profiler off; 1 starts it with the default history;
 * a larger number starts it with that many frames. Returns 1 when it started. */
int pk_jobprof_start_from_env(void);
/* Stop counting. The history stays until the next start, for a final dump. */
void pk_jobprof_stop(void);
int pk_jobprof_active(void);
/* Close the open frame (no-op when off). Every key with calls gets a row; a frame with no calls is kept, empty. */
void pk_jobprof_frame_end(void);
/* A steady-clock time in nanoseconds, for the manager to stamp a job when it queues it (pk_jobs_run_queued). */
uint64_t pk_jobprof_now_ns(void);
/* pk_jobs_run for a job queued at queued_ns (pk_jobprof_now_ns at submit; 0 = unknown): the time from then to the
 * start of the body is the job's thread-pool wait. */
int pk_jobs_run_queued(uint32_t key, const pk_job_args* args, const pk_job_io* io, uint64_t queued_ns);
/* Closed frames kept, and frames dropped from the front of the history since the start. */
size_t pk_jobprof_frames(void);
uint64_t pk_jobprof_dropped(void);
/* The row of key in kept frame i (0 = oldest kept): 0 and *out filled, or -1 when the key had no calls then. *number
 * (may be NULL) receives the frame's number. */
int pk_jobprof_row_get(size_t i, uint32_t key, pk_jobprof_row* out, uint64_t* number);
/* The history as JSON ("loom.job-profile/1"), snprintf-style like pk_jobs_manifest_json. */
size_t pk_jobprof_json(char* out, size_t cap);
/* pk_jobprof_json written to `path` (through `path`.tmp and a rename). 0 on success, -1 on failure. */
int pk_jobprof_write(const char* path);

#ifdef __cplusplus
}
#endif
#endif
