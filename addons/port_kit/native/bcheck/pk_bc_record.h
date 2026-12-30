/* addons/port_kit/native/bcheck/pk_bc_record.h  (developer-only)
 *
 * A behaviour-check record: one PKJREC01 file (devjobs/pk_jrec.h) of unit "fn:0x%08X", decoded into its blobs
 * (README, "The behaviour check (gate)": the record) and validated. Any defect is an error text the gate prints as
 * "ERROR bcheck.record <what>". */
#ifndef PK_BC_RECORD_H
#define PK_BC_RECORD_H

#include "../devjobs/pk_jrec.h"

#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace pkbc {

struct Seg {
    uint32_t ea = 0;
    std::vector<uint8_t> data;
};
/* An in.mem.tag run: class U (read first by the unit), W (written first by the unit), R (read only by host callees),
 * and k, the number of host calls that had returned before the first read (0 when all of them were exhaustive). */
struct Tag {
    uint32_t ea = 0, len = 0, k = 0;
    char cls = 0;
};
struct Host {
    uint8_t kind = 0; /* 1 syscall, 2 import, 3 native-bound, 4 opaque */
    uint64_t target = 0;
    std::vector<uint8_t> ctx, ret;
    std::vector<Seg> in, out;
};
struct FnRecord {
    std::string path, unit;
    uint32_t addr = 0;
    std::vector<uint8_t> ctx_in, ctx_out;
    std::vector<Seg> mem_in, mem_out;
    std::vector<Tag> tags;
    std::vector<uint64_t> tb;
    std::vector<Host> hosts;
    bool has_pending = false;
    uint64_t pending = 0;
    uint32_t mxcsr_in = 0, mxcsr_out = 0;
    uint64_t entry_r1 = 0, lowest_r1 = 0, lowest_addr = 0;
    std::map<std::string, std::string> capture; /* meta.capture key=value lines */
    bool trivial = false;
    /* The float mode the reference ran under (meta.capture fpmode=): "nearest" (the default) or "zero". Step 1 only
     * carries it into the result; comparing in both modes is a later step. */
    std::string fpmode = "nearest";
};

/* The end of the gate's window: a record may name guest addresses below 256 MiB only (step 1's limit). */
constexpr uint64_t kWindowEnd = 0x10000000ull;
/* The entry r1 needs its frame header (and the gate's own margin) inside the window. */
constexpr uint64_t kFrameHeader = 0x1000;
/* The lowest stack address may lie this far below the lowest r1 (the 64-bit ELF ABI's protected zone). */
constexpr uint64_t kRedZone = 288;
/* At most this much stack below the entry r1. */
constexpr uint64_t kMaxStack = 0x100000;

bool decode_fn_record(const pkdev::Record& r, FnRecord& out, std::string& err);
bool read_fn_record(const std::string& path, FnRecord& out, std::string& err);
const char* host_kind_name(uint8_t kind);

} // namespace pkbc
#endif
