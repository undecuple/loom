/* The devjobs command line with the two synthetic demo bodies registered (demo_jobs.h). */
#include "../../devjobs/pk_gate.h"
#include "demo_jobs.h"

#include <cstdio>

int main(int argc, char** argv)
{
    if (demo_jobs_register() != 0) {
        std::fprintf(stderr, "demo_jobs_register failed\n");
        return 2;
    }
    return pkdev::gate_main(argc, argv);
}
