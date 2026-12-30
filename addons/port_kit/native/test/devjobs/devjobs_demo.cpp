/* The devjobs command line with the two synthetic demo bodies registered (demo_jobs.h). "bench" goes to the job bench
 * (pk_bench.h); under -DPK_DEMO_TICKS it reads the demo bodies' tick counter instead of the steady clock. */
#include "../../devjobs/pk_bench.h"
#include "../../devjobs/pk_gate.h"
#include "demo_jobs.h"

#include <cstdio>
#include <cstring>

int main(int argc, char** argv)
{
    if (demo_jobs_register() != 0) {
        std::fprintf(stderr, "demo_jobs_register failed\n");
        return 2;
    }
    if (argc >= 2 && !std::strcmp(argv[1], "bench")) {
#ifdef PK_DEMO_TICKS
        static const pkdev::BenchClock ticks = {"demo-ticks", demo_ticks_now, nullptr};
        return pkdev::bench_main(argc, argv, &ticks);
#else
        return pkdev::bench_main(argc, argv);
#endif
    }
    return pkdev::gate_main(argc, argv);
}
