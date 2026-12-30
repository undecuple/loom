/* addons/port_kit/native/test/bcheck/gate/pk_bc_arena.h  (developer-only)
 *
 * The sparse arena a gate run rebuilds for every record: the whole guest window reserved with no access (plus one
 * guard page), and only the pages that hold record bytes and the stack window committed, adjacent pages coalesced.
 * Every committed byte the record gives no value is filled with the run's poison. An access to a page that is not
 * committed faults; the fault net (a SIGSEGV/SIGBUS handler on its own signal stack) names a fault inside the arena
 * and ends the worker, and reports any other fault as a host fault before letting it kill the worker. Also the MXCSR
 * the run restores and reads. */
#ifndef PK_BC_ARENA_H
#define PK_BC_ARENA_H

#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace pkbc {

constexpr uint32_t kPage = 4096;
constexpr uint32_t kVmSize = 0x10000000u; /* the guest window the gate reserves: 256 MiB */

using Ranges = std::vector<std::pair<uint32_t, uint32_t>>; /* [lo, hi), sorted */

/* The pages that hold the given byte ranges, rounded out to whole pages and coalesced. */
Ranges commit_set(const Ranges& bytes);

struct Poison {
    enum Mode { ZERO, ONES, SEED } mode = SEED;
    uint32_t seed = 0;
    uint8_t at(uint32_t ea) const;
    std::string name() const;                         /* "00", "ff" or "seed:N" */
    static bool parse(const std::string& s, Poison& p);
};

class Arena {
  public:
    Arena() = default;
    Arena(const Arena&) = delete;
    Arena& operator=(const Arena&) = delete;
    ~Arena();
    bool reserve(uint32_t size = kVmSize);
    uint8_t* base() const { return base_; }
    uint32_t size() const { return size_; }
    /* Decommit everything, then commit `pages` (from commit_set) and fill them with the poison. */
    bool commit(const Ranges& pages, const Poison& p);
    void decommit();
    bool committed(uint32_t ea, uint32_t n = 1) const;
    const Ranges& pages() const { return pages_; }

  private:
    uint8_t* base_ = nullptr;
    uint32_t size_ = 0;
    Ranges pages_;
};

/* The fault net. install() once per process; arm() names the arena and the record a fault is reported against. */
void fault_net_install(int fd = 1); /* the fault net writes its line to fd */
void fault_net_arm(const uint8_t* lo, size_t n, const char* label);
void fault_net_disarm();

uint32_t mxcsr_get();
void mxcsr_set(uint32_t v);

} // namespace pkbc
#endif
