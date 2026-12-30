/* lift/spu/fesd_daz.c, built and run by exec_spu_fesd.py (the flake's spu_fesd_daz check). It calls the carried
 * spu_fesd (single to double; it reads SPU words 0 and 2, the high word of each doubleword) on edge-case singles,
 * once with x86 DAZ (MXCSR bit 6) clear and once with it set, FTZ (bit 15) clear both times. Word 0 holds a row's
 * input and word 2 the next row's, so each doubleword can be checked against its own input. Each line holds the two
 * inputs, the two result doublewords with DAZ off, the two with DAZ on, the MXCSR values the run meant to set and
 * the MXCSR read back right after each conversion. This records what the helper does on an x86 host today; it is not
 * a claim about what SPU hardware returns. Synthetic inputs only. On other architectures it prints SKIP.
 *
 * Build: -DPLANT_SKIP_DAZ makes the DAZ-on run leave DAZ clear (the runner's planted fault). */
#include <stdint.h>
#include <stdio.h>

#if defined(__x86_64__) || defined(__i386__)
#include "runtime/spu/spu_helpers.h"
#include <xmmintrin.h>

#define CSR_FLAGS 0x003Fu /* sticky exception flags */
#define CSR_DAZ 0x0040u
#define CSR_FTZ 0x8000u
#define MARKER 0x5A5A5A5Au /* the words fesd does not read (1 and 3) */

static const uint32_t inputs[] = {
    0x00000000u, 0x80000000u,                                     /* +0, -0 */
    0x00000001u, 0x80000001u, 0x007FFFFFu, 0x807FFFFFu,           /* smallest and largest subnormals */
    0x00800000u, 0x80800000u, 0x3F800000u, 0xC0200000u,           /* smallest normals, 1.0, -2.5 */
    0x7F800000u, 0xFF800000u, 0x7FC00000u, 0x7F800001u, 0xFFC00001u, /* exponent 255 */
};

/* Not inlined, and the operands and results pass through volatile memory: the compiler can't fold the conversion at
 * build time, and the call stays between the MXCSR write and the read-back around it. */
__attribute__((noinline)) static void sample(const volatile uint32_t* in, volatile uint32_t* out)
{
    u128 a, r;
    for (int i = 0; i < 4; i++) a._u32[i] = in[i];
    r = spu_fesd(a);
    for (int i = 0; i < 4; i++) out[i] = r._u32[i];
}

static unsigned run(unsigned csr, uint32_t x0, uint32_t x2, uint64_t d[2])
{
    volatile uint32_t in[4] = {x0, MARKER, x2, MARKER}, out[4];
    _mm_setcsr(csr);
    sample(in, out);
    const unsigned back = _mm_getcsr();
    for (int i = 0; i < 2; i++) d[i] = (uint64_t)out[i * 2] << 32 | out[i * 2 + 1];
    return back;
}

int main(void)
{
    const unsigned start = _mm_getcsr();
    printf("start %08x\n", start);
    const unsigned n = sizeof inputs / sizeof inputs[0];
    for (unsigned k = 0; k < n; k++) {
        const uint32_t x0 = inputs[k], x2 = inputs[(k + 1) % n]; /* each doubleword gets its own input */
        const unsigned saved = _mm_getcsr();
        const unsigned off = saved & ~(CSR_FLAGS | CSR_DAZ | CSR_FTZ), on = off | CSR_DAZ;
#ifdef PLANT_SKIP_DAZ
        const unsigned on_written = off;
#else
        const unsigned on_written = on;
#endif
        uint64_t doff[2], don[2];
        const unsigned back_off = run(off, x0, x2, doff);
        const unsigned back_on = run(on_written, x0, x2, don);
        _mm_setcsr(saved);
        printf("row %08x %08x %016llx %016llx %016llx %016llx %08x %08x %08x %08x\n", x0, x2,
               (unsigned long long)doff[0], (unsigned long long)doff[1], (unsigned long long)don[0],
               (unsigned long long)don[1], off, on, back_off, back_on);
    }
    return 0;
}
#else
int main(void)
{
    puts("SKIP MXCSR's DAZ and FTZ bits are x86 only");
    return 0;
}
#endif
