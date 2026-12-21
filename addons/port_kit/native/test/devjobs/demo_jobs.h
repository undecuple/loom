/* Two synthetic job bodies for the devjobs tests: no game code, no game data. Under -DPK_JOB_NEGCTL each carries a
 * planted fault that its gate must catch.
 *
 * Demo.Sum (key 1): params (20 bytes, big-endian) {src, count, dst, counter, flag}. Reads `count` big-endian u32
 *   words at src, writes {sum, hash} (8 bytes, big-endian) at dst, where hash starts at 0x9E3779B9 and takes
 *   hash = (hash ^ word) * 16777619 per word; then decrements the work counter at `counter` (0 = none) and sets
 *   event bit 0x0001 on `flag` (0 = none). count > 1024 is PK_JOB_EINVAL. Planted fault: sum + 1 when count > 3.
 * Demo.Scale (key 2): params (8 bytes) {addr, count}; consts: 4 bytes, the gain as a big-endian float. Multiplies the
 *   `count` big-endian floats at addr by the gain with the SPU multiply (pk_spu_fm) and writes them back in place.
 *   Planted fault: the last float is left alone when count > 1. */
#ifndef DEMO_JOBS_H
#define DEMO_JOBS_H
int demo_jobs_register(void);
#endif
