/* The behaviour check's native twins (test only): one hand-written native body per synthetic function of
 * bc_programs.py, plain C++ over the lifter's ppu_context, and a do-nothing body. Memory goes through the out-of-line
 * accessors, named in parentheses so the lift header's inline-accessor macros never apply. The comments of the form
 * name.part mark the lines plants.tsv changes. */
#include "ppu_recomp.h"
#include "ppu_overrides.h"

#include "bc_names.h"

#include <cmath>
#include <cstdlib>
#include <cstring>

extern "C" PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*);
extern "C" uint64_t ppu_timebase_now(void);
extern "C" void ps3_indirect_call(ppu_context* ctx);
#define TW_SLOT(f) (g_trampoline_fn = (void (*)(void*))(f))

extern "C" {

void twin_noop(ppu_context*) {}

void twin_leaf_mem(ppu_context* c)
{
    /* leaf_mem.body */
    const uint64_t src = c->gpr[4], out = c->gpr[3];
    const uint64_t w = (vm_read32)(src), h = (vm_read16)(src + 4);
    const uint64_t br = (uint64_t)(vm_read8)(src + 8) | (uint64_t)(vm_read8)(src + 9) << 8 |
                        (uint64_t)(vm_read8)(src + 10) << 16 | (uint64_t)(vm_read8)(src + 11) << 24;
    const uint64_t total = w + h + br;
    (vm_write8)(out + 4, (vm_read8)(src + 6));
    (vm_write16)(out + 6, (uint16_t)h);
    (vm_write32)(out, __builtin_bswap32((uint32_t)total));
    (vm_write32)(out + 12, (uint32_t)total);
    c->gpr[3] = total;
    /* leaf_mem.end */
}

void twin_tail_cont(ppu_context* c)
{
    c->gpr[5] = 7; /* tail_cont.r5 */
    c->gpr[3] += c->gpr[5]; /* tail_cont.next */
}

void twin_tail_host(ppu_context* c)
{
    c->gpr[3] += 1;
    TW_SLOT(BC_F_host_fn); /* tail_host.next */
}

void twin_ind_bctr(ppu_context* c)
{
    c->gpr[3] += 7; /* ind_bctr.body */
}

void twin_framed(ppu_context* c)
{
    const uint64_t sp = c->gpr[1], lr = c->lr, keep = c->gpr[31];
    const uint32_t cr = c->cr;
    (vm_write64)(sp + 16, lr); (vm_write32)(sp + 8, cr); /* framed.saves */
    const uint64_t fr = sp - 112; /* framed.depth */
    (vm_write64)(fr, sp);
    (vm_write64)(sp - 8, keep);
    c->gpr[1] = fr;
    const uint64_t a = c->gpr[3];
    BC_F_pure_callee(c); /* framed.call */
    c->gpr[3] += a; /* framed.sum */
    c->gpr[31] = keep; /* framed.r31 */
    c->gpr[1] = sp;
    c->gpr[0] = lr;
    c->gpr[12] = cr;
}

void twin_pure_callee(ppu_context* c)
{
    c->gpr[3] = (uint64_t)(int64_t)(int32_t)((uint32_t)c->gpr[3] * (uint32_t)c->gpr[4]) + 9;
    /* pure_callee.end */
}

void twin_svc_buf(ppu_context* c)
{
    const uint64_t out = c->gpr[3], buf = c->gpr[4];
    for (uint32_t k = 0; k < 4; k++) (vm_write32)(buf + 4 * k, (uint32_t)(c->gpr[5] + 0x100 + k)); /* svc_buf.fill */
    /* svc_buf.before */
    c->gpr[11] = 100;
    lv2_syscall(c);
    c->gpr[3] += (uint64_t)(vm_read32)(out) + (vm_read32)(out + 4);
}

void twin_svc_wait(ppu_context* c)
{
    const uint64_t b = c->gpr[4];
    /* svc_wait.before */
    c->gpr[11] = 101; lv2_syscall(c); /* svc_wait.first */
    c->gpr[3] = (vm_read8)(b);
    c->gpr[11] = 103; lv2_syscall(c); /* svc_wait.second */
}

void twin_svc_ronly(ppu_context* c)
{
    /* svc_ronly.before */
    c->gpr[11] = 102;
    lv2_syscall(c);
}

void twin_tb_read(ppu_context* c)
{
    const uint64_t a = ppu_timebase_now(); /* tb_read.first */
    const uint64_t b = ppu_timebase_now(); /* tb_read.second */
    c->gpr[3] = b - a;
}

void twin_fp_mix(ppu_context* c)
{
    const double r = (c->fpr[1] + c->fpr[2]) * c->fpr[3];
    uint64_t bits;
    std::memcpy(&bits, &r, 8);
    if (std::isnan(r)) bits = 0x7FF8000000000000ull; /* fp_mix.nan: a new NaN is the PPU's default quiet NaN */
    /* fp_mix.end */
    std::memcpy(&c->fpr[1], &bits, 8);
}

void twin_cr_set(ppu_context* c)
{
    const int32_t a = (int32_t)c->gpr[3], b = (int32_t)c->gpr[4];
    const uint32_t v = (a < b ? 8u : a > b ? 4u : 2u) | (c->xer >> 31 & 1u);
    const int field = 2; /* cr_set.field */
    const int sh = 4 * (7 - field);
    c->cr = (c->cr & ~(0xFu << sh)) | v << sh;
    /* cr_set.end */
}

void twin_chain2(ppu_context* c)
{
    c->gpr[5] = 3;
    TW_SLOT(BC_F_chain_mid); /* chain2.next: the drain runs chain_mid, then cont_add */
}

} // extern "C"
