#include "demo_jobs.h"

#include "../../spu_rt/pk_be.h"
#include "../../spu_rt/pk_spu_float.h"
#include "../../spurs/pk_job_registry.h"

#include <vector>

#ifdef PK_DEMO_TICKS
#ifndef PK_DEMO_TICK_SCALE
#define PK_DEMO_TICK_SCALE 1
#endif
static uint64_t g_ticks;
uint64_t demo_ticks_now(void*) { return g_ticks; }
#define DEMO_CHARGE(t) (g_ticks += (uint64_t)(t) * PK_DEMO_TICK_SCALE)
#else
#define DEMO_CHARGE(t) ((void)0)
#endif

namespace {

int sum_body(const pk_job_args* a, const pk_job_io* io)
{
    const uint8_t* p = a->params;
    const uint32_t src = pk_be32(p), count = pk_be32(p + 4), dst = pk_be32(p + 8), counter = pk_be32(p + 12),
                   flag = pk_be32(p + 16);
    if (count > 1024) return PK_JOB_EINVAL;
    DEMO_CHARGE(1000u + 10u * count);
    std::vector<uint8_t> words(count * 4u + 1u);
    if (count && io->get(io->user, words.data(), src, count * 4u)) return PK_JOB_EIO;
    uint32_t sum = 0, hash = 0x9E3779B9u;
    for (uint32_t i = 0; i < count; i++) {
        const uint32_t v = pk_be32(&words[i * 4u]);
        sum += v;
        hash = (hash ^ v) * 16777619u;
    }
#ifdef PK_JOB_NEGCTL
    if (count > 3) sum += 1;
#endif
    uint8_t out[8];
    pk_put_be32(out, sum);
    pk_put_be32(out + 4, hash);
    if (io->put(io->user, dst, out, 8)) return PK_JOB_EIO;
    const int st = pk_job_counter_dec(io, counter);
    if (st != PK_JOB_OK) return st;
    return pk_job_event_set(io, flag, 0x0001);
}

int scale_body(const pk_job_args* a, const pk_job_io* io)
{
    const uint32_t addr = pk_be32(a->params), count = pk_be32(a->params + 4);
    const uint32_t gain = pk_be32(a->consts->data);
    if (count > 4096) return PK_JOB_EINVAL;
    DEMO_CHARGE(500u + 20u * count);
    if (!count) return PK_JOB_OK;
    std::vector<uint8_t> v(count * 4u);
    if (io->get(io->user, v.data(), addr, count * 4u)) return PK_JOB_EIO;
    uint32_t n = count;
#ifdef PK_JOB_NEGCTL
    if (count > 1) n = count - 1;
#endif
#ifdef PK_DEMO_SPIN
    /* the same compute PK_DEMO_SPIN times over, into the same outputs; reading the output pointer through a volatile
     * keeps the compiler from dropping the repeated rounds */
    const std::vector<uint8_t> in(v);
    for (int r = 0; r < PK_DEMO_SPIN; r++) {
        uint8_t* volatile vp = v.data();
        uint8_t* out = vp;
        for (uint32_t i = 0; i < n; i++) pk_put_be32(&out[i * 4u], pk_spu_fm(pk_be32(&in[i * 4u]), gain));
    }
#else
    for (uint32_t i = 0; i < n; i++) pk_put_be32(&v[i * 4u], pk_spu_fm(pk_be32(&v[i * 4u]), gain));
#endif
    return io->put(io->user, addr, v.data(), count * 4u) ? PK_JOB_EIO : PK_JOB_OK;
}

const pk_job_desc kSum = {PK_JOB_ABI_VERSION, 1, "Demo.Sum", nullptr, sum_body, 20, 0, 0, PK_JOB_F_NATIVE};
const pk_job_desc kScale = {PK_JOB_ABI_VERSION, 2, "Demo.Scale", nullptr, scale_body, 8, 0, 4, PK_JOB_F_NATIVE};

} // namespace

int demo_jobs_register(void)
{
    int rc = pk_jobs_register(&kSum);
    if (rc == PK_JOBS_REG_OK) rc = pk_jobs_register(&kScale);
    pk_jobs_freeze();
    return rc;
}
