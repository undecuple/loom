/* addons/port_kit/native/devjobs/pk_memio.h  (developer-only)
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * A recorded guest memory behind a pk_job_io, for gating whole job bodies off-line: the record's "in.mem" segments
 * are the only readable guest bytes (reading anything else is a MISS: the record is incomplete or the body reads
 * what the original did not), every put / CAS store is kept as a byte write, and event-flag sets are logged in
 * order. Not a DMA or MFC model: copies happen at once, in program order, and nothing else is simulated. */
#ifndef PK_MEMIO_H
#define PK_MEMIO_H

#include "../spurs/pk_job.h"

#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace pkdev {

class MemIo {
  public:
    MemIo();
    void add_readable(uint64_t ea, const uint8_t* p, size_t n);
    const pk_job_io* io() const { return &io_; }

    /* results */
    const std::map<uint64_t, uint8_t>& writes() const { return writes_; }
    /* writes coalesced into contiguous segments (ea, bytes) */
    std::vector<std::pair<uint64_t, std::vector<uint8_t>>> write_segments() const;
    const std::vector<std::pair<uint64_t, uint16_t>>& events() const { return events_; }
    const std::vector<std::string>& log() const { return log_; }
    int misses() const { return misses_; }
    uint64_t first_miss() const { return first_miss_; }

    /* The decrementer a record captured (stopgap bodies, PK_SG_TEST_DECREMENTER builds): `reads` are the values the
     * SPU_RdDec reads returned, in order ("in.dec"); `writes` are the SPU_WrDec writes as (reads made before it,
     * value) ("meta.dec_writes"). Sets io()'s dec_read and dec_write. Without it the stopgap uses the host clock. */
    void set_decrementer(std::vector<uint32_t> reads, std::vector<std::pair<uint32_t, uint32_t>> writes);
    /* "" or the first decrementer difference: a read past the captured ones, a write whose value or position
     * differs, or captured reads or writes the call left unused. */
    std::string decrementer_difference() const;

  private:
    bool read_byte(uint64_t ea, uint8_t* v) const;
    static int s_get(void* u, void* dst, uint64_t ea, uint32_t size);
    static int s_put(void* u, uint64_t ea, const void* src, uint32_t size);
    static int s_cas(void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old);
    static int s_cas64(void* u, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old);
    static int s_event(void* u, uint64_t ea, uint16_t bits);
    static void s_log(void* u, const char* msg);
    static int s_dec_read(void* u, uint32_t* v);
    static int s_dec_write(void* u, uint32_t v);

    pk_job_io io_;
    std::vector<std::pair<uint64_t, std::vector<uint8_t>>> readable_;
    std::map<uint64_t, uint8_t> writes_;
    std::vector<std::pair<uint64_t, uint16_t>> events_;
    std::vector<std::string> log_;
    int misses_ = 0;
    uint64_t first_miss_ = 0;
    bool dec_set_ = false;
    std::vector<uint32_t> dec_reads_;
    std::vector<std::pair<uint32_t, uint32_t>> dec_writes_;
    size_t dec_read_n_ = 0, dec_write_n_ = 0;
    std::string dec_error_;
};

} // namespace pkdev
#endif
