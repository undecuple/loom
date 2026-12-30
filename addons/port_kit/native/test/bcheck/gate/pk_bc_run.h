/* addons/port_kit/native/test/bcheck/gate/pk_bc_run.h  (developer-only)
 *
 * One gate run of one record (internal to the gate): the start state rebuilt in the arena, the byte states the
 * accessors and the playback keep (held, host output not yet applied, known, written), the host and timebase cursors,
 * the pending target, and the findings in the order they were made. pk_bc_rt.cpp runs it, pk_bc_compare.cpp compares
 * its end state, pk_bc_gate.cpp drives both. */
#ifndef PK_BC_RUN_H
#define PK_BC_RUN_H

#include "pk_bc.h"
#include "pk_bc_arena.h"
#include "pk_bc_record.h"
#include "pk_bc_table.h"

#include <set>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace pkbc {

/* One difference or refusal. verdict is DIFF, ERROR or TOLERANT; check is the name (bcheck.mem, ...); where is the
 * byte address (0x%08X) or the field name; text is the rest of the result line. */
struct Finding {
    std::string verdict, check, where, lifted, native, text;
};

struct Run {
    const FnRecord* rec = nullptr;
    const Row* row = nullptr;
    const Table* table = nullptr;
    Arena* arena = nullptr;
    Poison poison;
    Body body = nullptr;
    uint32_t unit = 0;
    void* ctx = nullptr; /* the ppu_context the body runs on */
    size_t host_n = 0, tb_n = 0;
    std::unordered_map<uint32_t, uint32_t> held;  /* ea -> k: poison until host call k returns */
    std::unordered_map<uint32_t, uint32_t> hpend; /* ea -> n: host call n's output, not applied yet */
    std::unordered_map<uint32_t, uint8_t> start;  /* every in.mem byte's recorded value */
    std::unordered_set<uint32_t> known;           /* bytes a read through the accessors may see */
    std::set<uint32_t> written;                   /* bytes written through the accessors or by the playback */
    bool has_pending = false;
    uint32_t pending = 0;
    bool stopped = false;
    uint32_t mxcsr_end = 0;
    std::vector<Finding> found;
};
/* Thrown by stop(), caught by run_record(). */
struct StopRun {};

extern Run* g_run;

/* Record a finding and end the run here: throws StopRun through the body's frames (lifted code and native bodies are
 * C++ with unwind tables), which run_record() catches. */
[[noreturn]] void stop(const char* verdict, const char* check, const char* where, const char* fmt, ...)
    __attribute__((format(printf, 4, 5)));
void note(const char* verdict, const char* check, const char* where, const char* fmt, ...) __attribute__((format(printf, 4, 5)));

/* Set up the arena and context from r.rec and run r.body plus the drain (pk_bc_rt.cpp). ctx_out receives the
 * context bytes at the end. False with err when the record cannot be run at all. */
bool run_record(Run& r, std::vector<uint8_t>& ctx_out, std::string& err);

/* The function table the harness links in. */
const FnEntry* fn_by_addr(uint32_t addr);
const FnEntry* fn_by_sym(const void* sym);
extern "C" const char* const pkbc_lift_switches; /* "check" or "production" */

/* The end-state compare, in the order of the README (pk_bc_compare.cpp): memory, write set, pending target, context
 * under the row's policy, frame header, MXCSR. `ref` is the record compared against (a flipped copy under the flip
 * control). Appends to `out`. */
void compare(const Run& r, const FnRecord& ref, const uint8_t* ctx_final, std::vector<Finding>& out);
/* The verdict of a finding list: the first DIFF or ERROR, else TOLERANT when there is one, else EXACT (nullptr). */
const Finding* verdict_of(const std::vector<Finding>& f);

/* The flip control's locations: every compared byte of out.mem, one bit of every compared byte of out.ctx, the
 * pending target and the MXCSR. `name` is what a compare must name when that location alone is flipped. */
struct FlipLoc {
    enum What { MEM, CTX, PENDING, FPENV } what;
    uint32_t at;
    uint8_t bit;
    std::string name;
};
std::vector<FlipLoc> flip_locations(const FnRecord& rec, const Row& row);
/* True, with the first such address, when out.mem lists a byte inside the stack window the compare skips: the record
 * says the byte matters and the compare would never look at it, so the gate refuses the record. */
bool out_mem_in_stack(const FnRecord& rec, const Row& row, uint32_t& at);

/* The CPU seconds a worker may use (RLIMIT_CPU, soft) for a batch of `records` records under a per-record deadline:
 * the deadline for every record plus a minute for start-up, so the limit never ends a batch the deadline allows (the
 * deadline is what stops a stuck record). */
inline uint64_t worker_cpu_seconds(int deadline, size_t records) { return (uint64_t)(deadline > 0 ? deadline : 1) * (records ? records : 1) + 60; }
void apply_flip(FnRecord& rec, const FlipLoc& f);

/* The observable outcome of a run (verdict, context, recorded and changed bytes, cursors), for the poison and repeat
 * controls. */
std::vector<std::pair<std::string, std::string>> outcome(const Run& r, const uint8_t* ctx_final,
                                                     const std::vector<Finding>& found);

} // namespace pkbc
#endif
