/* addons/port_kit/native/devjobs/pk_gate.h  (developer-only: never in player builds)
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * Bit-exact gate harness for native job bodies and kernels. A gate runs a native body on every record of a unit
 * (pk_jrec.h) and compares every reference output byte for byte; one difference fails the gate, and so does an
 * empty record set (nothing proven is not a pass). The references come from outside the native code: the frozen
 * recomp port's lifted SPU code run off-line as an oracle, recorded job I/O, or an independent implementation of a
 * public format (deflate). The oracle is test-only and never linked into a game build.
 *
 * Must-fail controls, built in (tests run them next to every gate):
 *   --control flip   one bit of each record's reference output is flipped: every record must then DIFF
 *                    (the comparator really compares, and every record has an output to compare);
 *   --control noop   a do-nothing body replaces the native one: every record not marked meta.trivial must DIFF
 *                    (the records exercise the body; a body that writes nothing cannot pass).
 * The third control is per body: each body has a planted fault under -DPK_JOB_NEGCTL, and the test script shows
 * that a build with it fails the same gate.
 *
 * Units: "job:<key>" runs registered whole bodies (pk_jobs_run) over a recorded guest memory (pk_memio.h) and
 * compares out.status, out.events and out.mem; any other unit name is an adapter a title registers (kernels with
 * typed arguments, decoded from the record by the adapter). */
#ifndef PK_GATE_H
#define PK_GATE_H

#include "../spurs/pk_job.h"
#include "pk_jrec.h"
#include "pk_memio.h"

#include <string>
#include <vector>

namespace pkdev {

enum class Mode { Normal, Noop };

/* What a run produced, in the record's blob vocabulary ("out.<x>" blobs; "out.mem" with ea). */
struct Actual {
    std::vector<Blob> outs;
    void add(const std::string& name, const void* p, size_t n, uint64_t ea = 0)
    {
        Blob b;
        b.name = name;
        b.ea = ea;
        b.data.assign((const uint8_t*)p, (const uint8_t*)p + n);
        outs.push_back(std::move(b));
    }
};

/* Returns 0 when the run happened (its outputs are in `act`), non-zero with `err` set when the record cannot be run
 * (malformed, a precondition the body rejects, a read outside the recorded memory). */
typedef int (*AdapterFn)(const Record& rec, Mode mode, Actual& act, std::string& err);

struct Adapter {
    const char* unit;
    const char* about;
    AdapterFn fn;
};

void register_adapter(const Adapter& a);
const Adapter* find_adapter(const std::string& unit);
const std::vector<Adapter>& adapters();

/* Compare a run with the record's references: "" when equal, else the first difference. */
std::string compare(const Record& rec, const Actual& act);

/* One call of a registered whole body ("job:<key>") over a record, set up apart from the call itself so a caller can
 * time pk_jobs_run alone (the job bench, pk_bench.h):
 *     JobCall c;
 *     if (prepare_job_call(key, rec, c, err) == 0) {
 *         const int st = pk_jobs_run(c.args.key, &c.args, c.mem.io());
 *         finish_job_call(c, (uint32_t)st, act, err);
 *     }
 * The record must outlive the call; a JobCall is used once (its memory keeps the call's writes). */
struct JobCall {
    const pk_job_desc* desc = nullptr;
    MemIo mem;
    std::vector<uint8_t> scratch;
    pk_job_consts consts{nullptr, 0};
    pk_job_args args{};
    JobCall() = default;
    JobCall(const JobCall&) = delete;
    JobCall& operator=(const JobCall&) = delete;
};
/* 0 when set up (in.mem readable, in.dec served, params, consts and scratch in args); non-zero with err set when the
 * record has no in.params, the key has no registered body, or in.dec is malformed. */
int prepare_job_call(uint32_t key, const Record& rec, JobCall& call, std::string& err);
/* The outputs of a finished call in the record's vocabulary (out.status, out.events, out.mem); 0, or non-zero with
 * err set when the body read outside the recorded memory or the decrementer differs. */
int finish_job_call(const JobCall& call, uint32_t status, Actual& act, std::string& err);

/* Shared with the job bench: the record files an argument names (a file as is; a folder's *.pkjr, sorted), and the
 * identities a result carries ("sha256:<hex>" of a file, "" when unreadable; the record set's digest, which depends
 * on the files' bytes only). */
void collect_records(const std::string& arg, std::vector<std::string>& out);
std::string sha256_file(const std::string& path);
std::string sha256_records(const std::vector<std::string>& files);

/* The devjobs command line:
 *   devjobs list
 *   devjobs manifest <file.json>     the registry as "loom.job-manifest/1" (pk_jobs_write_manifest)
 *   devjobs gate <unit> <file.pkjr | dir>... [--control flip|noop] [--quiet] [--result-dir DIR]
 * (and `devjobs bench`, when the tool routes it to pk_bench.h's bench_main)
 * --result-dir also writes the run's result as DIR/<unit>[.<control>].json ("loom.gate-result/1"), for
 * lift/spu/job_status.py; a result that cannot be written fails the run.
 * Prints one "R <record> EXACT|DIFF|ERROR ..." line per record, then
 *   "GATE <unit> PASS records=N" or "GATE <unit> FAIL records=N exact=E diff=D error=X", or for a control
 *   "CONTROL <flip|noop> <unit> PASS|FAIL detected=D/N [trivial=T]".
 * Exit 0 on PASS, 1 on FAIL, 2 on usage errors. */
int gate_main(int argc, char** argv);

} // namespace pkdev
#endif
