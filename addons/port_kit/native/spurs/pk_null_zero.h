/* addons/port_kit/native/spurs/pk_null_zero.h
 *
 * NULL_ZERO placeholder bodies (flag PK_JOB_F_NULL_ZERO): a job whose native body isn't written yet, but whose
 * consumers need its outputs to exist, zeroes the outputs the title declares and then performs the job's completion.
 * It is a placeholder, not a native body: pk_jobs_list_flags(PK_JOB_F_NULL_ZERO) lists the ones left for boot
 * reports, the M3 check fails while any is registered, and each job's entry is deleted when its native body passes
 * the devjobs gate. PK_JOB_F_NULL (completion only, no outputs) is unchanged.
 *
 * What the title declares, per job:
 *   - outputs_fn: the stopgap's range callback type (pk_sg_ranges_fn), so there is one allow-list idea. It derives
 *     the output ranges from each call's parameter block. Every range must carry PK_SG_WRITE; -1 means the parameter
 *     block is unusable. Either way the job fails with PK_JOB_EINVAL before anything is written.
 *   - complete_fn: the job's completion, normally pk_job_counter_dec on the work-to-do counter whose EA it reads from
 *     the parameter block, and/or pk_job_event_set. A job that never completes hangs the title, so a NULL complete_fn
 *     is refused at registration and at run time.
 *
 * The body reads no guest memory itself: it writes zeros with io->put, in chunks, inside the declared ranges only,
 * then returns complete_fn's status. Every report names the job and its key as tt:llllll. */
#ifndef PK_NULL_ZERO_H
#define PK_NULL_ZERO_H

#include "pk_job.h"
#include "pk_job_registry.h"
#include "pk_stopgap.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef int (*pk_nz_complete_fn)(const pk_job_args* args, const pk_job_io* io);

typedef struct pk_null_zero_desc {
    const char* name;             /* the job's name, for reports */
    pk_sg_ranges_fn outputs_fn;   /* args -> the output ranges (each PK_SG_WRITE) */
    pk_nz_complete_fn complete_fn;/* the job's completion; required */
} pk_null_zero_desc;

/* Run one call: ranges, checks, zeros, completion. PK_JOB_EINVAL for a missing callback, a refused parameter block,
 * more than PK_SG_RANGES_LIMIT ranges or a range without PK_SG_WRITE (nothing is written then); PK_JOB_EIO when a put fails;
 * otherwise complete_fn's status. */
int pk_nz_run(const pk_null_zero_desc* nz, const pk_job_args* args, const pk_job_io* io);

/* Register a NULL_ZERO job: refuses (PK_JOBS_REG_BAD) a NULL outputs_fn or complete_fn, or a job without the
 * PK_JOB_F_NULL_ZERO flag; otherwise pk_jobs_register's result. */
int pk_nz_register(const pk_job_desc* job, const pk_null_zero_desc* nz);

/* Define a NULL_ZERO job in one line: `ident` (a pk_job_desc), `ident##_nz` and its body. Register it with
 * pk_nz_register(&ident, &ident##_nz). */
#define PK_NULL_ZERO_JOB(ident, KEY, NAME, IMAGE, PARAMS_SIZE, OUTPUTS_FN, COMPLETE_FN)                               \
    static const pk_null_zero_desc ident##_nz = {NAME, OUTPUTS_FN, COMPLETE_FN};                                      \
    static int ident##_body(const pk_job_args* a, const pk_job_io* io) { return pk_nz_run(&ident##_nz, a, io); }    \
    static const pk_job_desc ident = {PK_JOB_ABI_VERSION, KEY, NAME, IMAGE, ident##_body, PARAMS_SIZE, 0, 0,          \
                                      PK_JOB_F_NULL_ZERO}

#ifdef __cplusplus
}
#endif
#endif
