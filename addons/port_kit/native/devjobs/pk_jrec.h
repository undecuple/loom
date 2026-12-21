/* addons/port_kit/native/devjobs/pk_jrec.h  (developer-only: never in player builds)
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * Job I/O record ("PKJREC01"): one call of a native body or kernel, with its inputs and the reference outputs a
 * bit-exact gate compares against. Records made from game data (captures, oracle runs, archive blocks) hold game
 * bytes: they live under the port's ignored local/ folder and are never committed or shipped.
 *
 * File layout (header integers little-endian; blob payloads are raw bytes, guest byte order where they are guest data):
 *   char magic[8] = "PKJREC01"
 *   u32 nblobs; u32 unit_len; char unit[unit_len]          unit = what the record gates, e.g. "job:44", "kz3.snd.k3"
 *   nblobs x { u32 name_len; char name[name_len]; u32 flags; u64 ea; u64 size; u8 data[size] }
 * Blob names: "in.<x>" inputs, "out.<x>" reference outputs (every one is compared), "meta.<x>" notes (not compared).
 * "in.mem" / "out.mem" are guest memory segments at `ea` (several allowed): readable memory before the call / every
 * byte the call must leave written (and nothing else). "meta.trivial" = "1" marks a record whose expected output a
 * do-nothing body would also produce (excluded from the no-op control). */
#ifndef PK_JREC_H
#define PK_JREC_H

#include <cstdint>
#include <string>
#include <vector>

namespace pkdev {

struct Blob {
    std::string name;
    uint32_t flags = 0;
    uint64_t ea = 0;
    std::vector<uint8_t> data;
};

struct Record {
    std::string path; /* where it was read from (not stored) */
    std::string unit;
    std::vector<Blob> blobs;

    const Blob* find(const std::string& name) const;
    Blob* find(const std::string& name);
    std::vector<const Blob*> all(const std::string& name) const;
    std::string meta(const std::string& key) const; /* "meta.<key>" as text, "" when absent */
    void add(const std::string& name, const void* data, size_t size, uint64_t ea = 0, uint32_t flags = 0);
};

bool read_record(const std::string& path, Record& r, std::string* err);
bool write_record(const std::string& path, const Record& r, std::string* err);

} // namespace pkdev
#endif
