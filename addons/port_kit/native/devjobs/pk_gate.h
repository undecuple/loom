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

#include "pk_jrec.h"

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

/* The devjobs command line:
 *   devjobs list
 *   devjobs manifest <file.json>     the registry as "loom.job-manifest/1" (pk_jobs_write_manifest)
 *   devjobs gate <unit> <file.pkjr | dir>... [--control flip|noop] [--quiet] [--result-dir DIR]
 * --result-dir also writes the run's result as DIR/<unit>[.<control>].json ("loom.gate-result/1"), for
 * lift/spu/job_status.py; a result that cannot be written fails the run.
 * Prints one "R <record> EXACT|DIFF|ERROR ..." line per record, then
 *   "GATE <unit> PASS records=N" or "GATE <unit> FAIL records=N exact=E diff=D error=X", or for a control
 *   "CONTROL <flip|noop> <unit> PASS|FAIL detected=D/N [trivial=T]".
 * Exit 0 on PASS, 1 on FAIL, 2 on usage errors. */
int gate_main(int argc, char** argv);

} // namespace pkdev
#endif
