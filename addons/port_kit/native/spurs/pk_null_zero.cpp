/* addons/port_kit/native/spurs/pk_null_zero.cpp: NULL_ZERO placeholder bodies (see pk_null_zero.h). Written for
 * Loom. */
#include "pk_null_zero.h"

namespace {

constexpr uint32_t kChunk = 4096;
const uint8_t kZeros[kChunk] = {};

}  // namespace

extern "C" {

int pk_nz_run(const pk_null_zero_desc* nz, const pk_job_args* args, const pk_job_io* io) {
    const uint32_t key = args ? args->key : 0;
    const unsigned tt = key >> 24, local = key & 0xFFFFFFu;
    const char* name = nz && nz->name ? nz->name : "?";
    if (!nz || !nz->outputs_fn || !nz->complete_fn) {
        pk_job_logf(io, "null-zero %s (key %02x:%06x): no %s declared", name, tt, local,
                    nz && nz->outputs_fn ? "completion" : "outputs");
        return PK_JOB_EINVAL;
    }
    pk_sg_range ranges[PK_SG_MAX_RANGES + 1];
    int n = nz->outputs_fn(args, ranges, PK_SG_MAX_RANGES + 1);
    if (n < 0) {
        pk_job_logf(io, "null-zero %s (key %02x:%06x): the outputs callback refused the parameter block", name, tt,
                    local);
        return PK_JOB_EINVAL;
    }
    if ((size_t)n > PK_SG_MAX_RANGES) {
        pk_job_logf(io, "null-zero %s (key %02x:%06x): more than %u output ranges", name, tt, local,
                    (unsigned)PK_SG_MAX_RANGES);
        return PK_JOB_EINVAL;
    }
    for (int i = 0; i < n; i++) {
        if (!(ranges[i].rights & PK_SG_WRITE)) {
            pk_job_logf(io, "null-zero %s (key %02x:%06x): output range %d at 0x%llx size %llu has no WRITE right",
                        name, tt, local, i, (unsigned long long)ranges[i].ea, (unsigned long long)ranges[i].size);
            return PK_JOB_EINVAL;
        }
        if (ranges[i].ea + ranges[i].size < ranges[i].ea) {
            pk_job_logf(io, "null-zero %s (key %02x:%06x): output range %d wraps around", name, tt, local, i);
            return PK_JOB_EINVAL;
        }
    }
    for (int i = 0; i < n; i++) {
        for (uint64_t done = 0; done < ranges[i].size;) {
            uint32_t step = ranges[i].size - done < kChunk ? (uint32_t)(ranges[i].size - done) : kChunk;
            if (io->put(io->user, ranges[i].ea + done, kZeros, step) != 0) {
                pk_job_logf(io, "null-zero %s (key %02x:%06x): zeroing 0x%llx size %u failed", name, tt, local,
                            (unsigned long long)(ranges[i].ea + done), step);
                return PK_JOB_EIO;
            }
            done += step;
        }
    }
    int status = nz->complete_fn(args, io);
    if (status != PK_JOB_OK)
        pk_job_logf(io, "null-zero %s (key %02x:%06x): completion failed with status %d", name, tt, local, status);
    return status;
}

int pk_nz_register(const pk_job_desc* job, const pk_null_zero_desc* nz) {
    if (!job || !nz || !nz->outputs_fn || !nz->complete_fn || !(job->flags & PK_JOB_F_NULL_ZERO))
        return PK_JOBS_REG_BAD;
    return pk_jobs_register(job);
}

}  // extern "C"
