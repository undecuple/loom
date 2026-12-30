/* addons/port_kit/native/devjobs/pk_bench.h  (developer-only: never in player builds)
 *
 * The job bench: times registered whole-job bodies (units "job:<key>") over their recorded PKJREC01 inputs, off-line,
 * and compares each job's median call time with a named baseline run. A port uses it to show that a native body is
 * faster than the body it replaces (a stopgap, or an earlier native body): bench the old build into a baseline, bench
 * the new build against it, and hold each job to the port's own bar.
 *
 *   devjobs bench <file.pkjr | dir>... [--job KEY]... [--warmup N] [--iterations N] [--name NAME]
 *                 [--baseline FILE.json] [--max-ratio R | --bars FILE.json] [--out FILE.json] [--quiet]
 *
 * What it does, per selected job (key order):
 *   1. every record of the job runs once and is compared with its reference outputs, as `devjobs gate` does; a job
 *      with any record that is not EXACT is refused and not timed (timing a wrong body proves nothing);
 *   2. every record then runs N warm-up calls (default 3, untimed) and M timed calls (default 20) over flat memory:
 *      the record's in.mem and out.mem ranges laid out once in one contiguous buffer, reset from the recorded bytes
 *      before each call outside the timed span, which covers the pk_jobs_run call only (get, put and CAS are a
 *      bounds check and a copy, so the span holds the body, not the harness); a timed call that leaves that memory
 *      or returns another status than the record's fails the job;
 *   3. over the job's records x M samples: calls, min, median (the lower median, sample (n-1)/2 of the sorted list) and
 *      p95 (nearest rank, sample ceil(0.95 n) - 1), in nanoseconds of the named clock;
 *   4. with --baseline (a "loom.job-bench/1" file of an earlier run, same clock, and for each job the same records
 *      digest): ratio = median / the baseline's median for the same key; with a bar, the job passes only when
 *      ratio <= bar.
 * Bars are the port's, never a Loom default: --max-ratio R for every job, or --bars FILE ("loom.job-bench-bars/1":
 * {"schema": ..., "default": R or null, "jobs": {"tt:llllll": R, ...}}; a job with no entry takes "default", and a job
 * with neither has no bar; other fields are refused). A bar needs a baseline; a job with a bar but no timed baseline
 * entry fails, and so does a job the file names that has no records, unless --job left it out.
 *
 * Selection: --job KEY (a number, or tt:llllll; repeatable) picks jobs; without it every "job:<key>" record found is
 * benched. Records of other units, or of keys not selected, are skipped and counted.
 *
 * Output: "R <record> EXACT|DIFF|ERROR ..." per record (DIFF and ERROR only with --quiet), one
 *   "B tt:llllll <name> records=R calls=C min_ns=.. median_ns=.. p95_ns=.. [baseline_ns=.. ratio=.. bar=..] PASS|FAIL [why]"
 * line per job, and last the verdict: "BENCH PASS jobs=J calls=C clock=<clock>" or "BENCH FAIL jobs=J failed=F ...
 * (<first reason>)". --out writes the run as JSON ("loom.job-bench/1", the verdict line included) through a temporary
 * file and a rename; a result that cannot be written fails the run.
 * Exit 0 PASS; 1 FAIL (a job refused or over its bar, no records, an empty selection, a result not written); 2 usage
 * (bad arguments, a bar without a baseline, a missing or unreadable baseline or bars file, a baseline of another clock
 * or of another record set for a job, the job named).
 *
 * A title's devjobs tool that builds pk_bench.cpp routes the subcommand here before calling gate_main:
 *     if (argc >= 2 && !std::strcmp(argv[1], "bench")) return pkdev::bench_main(argc, argv);
 * See test/devjobs/devjobs_demo.cpp. pk_bench.cpp uses standard headers and std::chrono only (its includes are
 * checked by the test; it is not built with clang-cl there). */
#ifndef PK_BENCH_H
#define PK_BENCH_H

#include <cstdint>

namespace pkdev {

/* The clock a bench reads around each timed call. The name goes into the output and the JSON, and a baseline must
 * carry the same one. */
struct BenchClock {
    const char* name;
    uint64_t (*now_ns)(void* user);
    void* user;
};

/* std::chrono::steady_clock (monotonic), the default. */
const BenchClock& steady_bench_clock();

/* `devjobs bench ...` (argv[1] == "bench"). clock NULL = steady_bench_clock(); tests inject a deterministic one. */
int bench_main(int argc, char** argv, const BenchClock* clock = nullptr);

} // namespace pkdev
#endif
