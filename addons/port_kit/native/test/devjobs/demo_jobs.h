/* Two synthetic job bodies for the devjobs tests: no game code, no game data. Under -DPK_JOB_NEGCTL each carries a
 * planted fault that its gate must catch.
 *
 * Demo.Sum (key 1): params (20 bytes, big-endian) {src, count, dst, counter, flag}. Reads `count` big-endian u32
 *   words at src, writes {sum, hash} (8 bytes, big-endian) at dst, where hash starts at 0x9E3779B9 and takes
 *   hash = (hash ^ word) * 16777619 per word; then decrements the work counter at `counter` (0 = none) and sets
 *   event bit 0x0001 on `flag` (0 = none). count > 1024 is PK_JOB_EINVAL. Planted fault: sum + 1 when count > 3.
 * Demo.Scale (key 2): params (8 bytes) {addr, count}; consts: 4 bytes, the gain as a big-endian float. Multiplies the
 *   `count` big-endian floats at addr by the gain with the SPU multiply (pk_spu_fm) and writes them back in place.
 *   Planted fault: the last float is left alone when count > 1.
 *
 * Under -DPK_DEMO_TICKS each call also adds a fixed cost to a tick counter, a stand-in for time that the bench tests
 * read as their clock, so their verdicts never depend on the machine's load: Demo.Sum costs 1000 + 10 * count ticks,
 * Demo.Scale 500 + 20 * count, both times PK_DEMO_TICK_SCALE (default 1; the tests' "slow" build uses 3).
 *
 * Under -DPK_DEMO_SPIN=N, Demo.Scale does its multiplies N times over (the same outputs): real compute that scales
 * with N, for the bench test that the timed span measures the body rather than the harness. */
#ifndef DEMO_JOBS_H
#define DEMO_JOBS_H
int demo_jobs_register(void);
#ifdef PK_DEMO_TICKS
#include <stdint.h>
uint64_t demo_ticks_now(void* user); /* the tick counter, as a pkdev::BenchClock reads it */
#endif
#endif
