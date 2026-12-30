/* addons/port_kit/native/spurs/pk_stopgap_lifted.hpp
 *
 * The lifted-body entry of the SPU stopgap adapter (pk_stopgap.h). A ps3recomp SPU lift is a function taking the
 * lifter's context type, which holds the register file and the local store (`ls`), and it reaches the outside only
 * through spu_rdch / spu_wrch / spu_rchcnt. The adapter does not know that type, so a title supplies, once, in its
 * own translation unit with the lifter's header (the u128 preferred slot is the lifter's to define):
 *
 *     extern "C" u128 spu_rdch(spu_context* c, uint32_t ch)       { return lane0(pk_sg_rdch(pk_sg_current(), ch)); }
 *     extern "C" void spu_wrch(spu_context* c, uint32_t ch, u128 v) { pk_sg_wrch(pk_sg_current(), ch, lane0_of(v)); }
 *     extern "C" uint32_t spu_rchcnt(spu_context* c, uint32_t ch)  { return pk_sg_rchcnt(pk_sg_current(), ch); }
 *
 * and wraps each lifted job entry as a pk_job body flagged PK_JOB_F_STOPGAP:
 *
 *     static int body(const pk_job_args* a, const pk_job_io* io)
 *     { return pk_sg_run_lifted<spu_context>(&kDesc, a, io, lifted_entry, set_registers, nullptr); }
 *
 * pk_sg_run_lifted allocates a zeroed context, copies the parameter block into its LS at desc->params_lsa, lets
 * `prepare` set the registers the job's ABI passes, calls the entry, and returns PK_JOB_OK or the
 * first fatal report's status. A fatal report leaves the lifted code at once by longjmp, so lifted code (C) must not
 * hold resources across channel accesses. Never nested: one lifted body per thread at a time. */
#ifndef PK_STOPGAP_LIFTED_HPP
#define PK_STOPGAP_LIFTED_HPP

#include "pk_stopgap.h"

#include <csetjmp>
#include <cstdlib>
#include <cstring>
#include <new>

template <class Ctx>
int pk_sg_run_lifted(const pk_sg_desc* desc, const pk_job_args* args, const pk_job_io* io, void (*entry)(Ctx*),
                     void (*prepare)(Ctx*, pk_stopgap*, const pk_job_args*), pk_sg_result* result)
{
    static_assert(sizeof(((Ctx*)nullptr)->ls) >= 1, "the lifter's context needs an ls array");
    const uint32_t ls_size = (uint32_t)sizeof(((Ctx*)nullptr)->ls);
    if (pk_sg_current()) return PK_JOB_EPROTO; /* nested lifted bodies are not supported */
    Ctx* ctx = (Ctx*)std::calloc(1, sizeof(Ctx));
    pk_stopgap* sg = (pk_stopgap*)std::calloc(1, sizeof(pk_stopgap));
    jmp_buf* escape = (jmp_buf*)std::calloc(1, sizeof(jmp_buf));
    int st = PK_JOB_EIO;
    if (ctx && sg && escape) {
        st = pk_sg_begin(sg, desc, args, io, (uint8_t*)ctx->ls, desc->ls_size ? desc->ls_size : ls_size);
        if (st == PK_JOB_OK && desc->ls_size > ls_size) st = pk_sg_fatal(sg, PK_JOB_EINVAL, "ls_size over the context's LS");
        if (st == PK_JOB_OK) {
            pk_sg_set_current(sg);
            sg->escape = escape;
            if (setjmp(*escape) == 0) {
                if (prepare) prepare(ctx, sg, args);
                entry(ctx);
            }
            sg->escape = nullptr;
            pk_sg_set_current(nullptr);
            st = pk_sg_end(sg);
        }
        if (result) pk_sg_take_result(sg, result);
        pk_sg_release(sg);
    }
    std::free(escape);
    std::free(sg);
    std::free(ctx);
    return st;
}

#endif
