/* addons/port_kit/native/devjobs/pk_capture.cpp  (developer-only) -- see pk_capture.h. */
#include "pk_capture.h"

#include "../spu_rt/pk_be.h"
#include "../spurs/pk_job_registry.h"

#include <cstdio>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace pkdev {

namespace {

struct Recorder {
    const pk_job_io* inner;
    std::map<uint64_t, uint8_t> before; /* the value each touched byte had before the call */
    std::map<uint64_t, uint8_t> after;  /* the final value of each byte the call wrote */
    std::vector<uint8_t> events;
    std::vector<uint8_t> dec_reads, dec_writes; /* "in.dec" and "meta.dec_writes", little-endian */

    void saw(uint64_t ea, const uint8_t* p, size_t n)
    {
        for (size_t i = 0; i < n; i++) before.emplace(ea + i, p[i]); /* the first sighting is the old value */
    }
    /* A read (or a CAS's seen value): bytes this call already wrote show its own write, not the old value, so they
     * only count when their old value is not known yet and they were never written. */
    void saw_read(uint64_t ea, const uint8_t* p, size_t n)
    {
        for (size_t i = 0; i < n; i++)
            if (!after.count(ea + i)) before.emplace(ea + i, p[i]);
    }
    /* Before a write: the old bytes, read through the caller's io. A range it can't read stays unknown. */
    void before_write(uint64_t ea, uint32_t n)
    {
        bool known = true;
        for (uint32_t i = 0; i < n && known; i++) known = before.count(ea + i) != 0;
        if (known || !inner->get) return;
        std::vector<uint8_t> old(n);
        if (!inner->get(inner->user, old.data(), ea, n)) saw_read(ea, old.data(), n);
    }
    void wrote(uint64_t ea, const uint8_t* p, size_t n)
    {
        for (size_t i = 0; i < n; i++) after[ea + i] = p[i];
    }
};

int r_get(void* u, void* dst, uint64_t ea, uint32_t size)
{
    auto* r = (Recorder*)u;
    const int rc = r->inner->get(r->inner->user, dst, ea, size);
    if (!rc) r->saw_read(ea, (const uint8_t*)dst, size);
    return rc;
}
int r_put(void* u, uint64_t ea, const void* src, uint32_t size)
{
    auto* r = (Recorder*)u;
    r->before_write(ea, size);
    const int rc = r->inner->put(r->inner->user, ea, src, size);
    if (!rc) r->wrote(ea, (const uint8_t*)src, size);
    return rc;
}
int r_cas32(void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old)
{
    auto* r = (Recorder*)u;
    const int rc = r->inner->atomic_cas_be32(r->inner->user, ea, expect, desired, old);
    if (rc) return rc;
    uint8_t seen[4], put[4];
    pk_put_be32(seen, *old);
    r->saw_read(ea, seen, 4);
    if (*old == expect) {
        pk_put_be32(put, desired);
        r->wrote(ea, put, 4);
    }
    return rc;
}
int r_cas64(void* u, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old)
{
    auto* r = (Recorder*)u;
    const int rc = r->inner->atomic_cas_be64(r->inner->user, ea, expect, desired, old);
    if (rc) return rc;
    uint8_t seen[8], put[8];
    pk_put_be64(seen, *old);
    r->saw_read(ea, seen, 8);
    if (*old == expect) {
        pk_put_be64(put, desired);
        r->wrote(ea, put, 8);
    }
    return rc;
}
int r_event(void* u, uint64_t ea, uint16_t bits)
{
    auto* r = (Recorder*)u;
    const int rc = r->inner->event_flag_set(r->inner->user, ea, bits);
    if (!rc) {
        uint8_t q[10];
        pk_put_be64(q, ea);
        pk_put_be16(q + 8, bits);
        r->events.insert(r->events.end(), q, q + 10);
    }
    return rc;
}
int r_submit(void* u, const struct pk_job_submit* s)
{
    auto* r = (Recorder*)u;
    return r->inner->submit(r->inner->user, s);
}
void r_log(void* u, const char* msg)
{
    auto* r = (Recorder*)u;
    r->inner->log(r->inner->user, msg);
}

/* Contiguous runs of a byte map, as (ea, bytes). */
std::vector<std::pair<uint64_t, std::vector<uint8_t>>> runs(const std::map<uint64_t, uint8_t>& m)
{
    std::vector<std::pair<uint64_t, std::vector<uint8_t>>> out;
    for (const auto& kv : m) {
        if (out.empty() || out.back().first + out.back().second.size() != kv.first) out.push_back({kv.first, {}});
        out.back().second.push_back(kv.second);
    }
    return out;
}

uint64_t fnv1a(const std::vector<uint8_t>& b)
{
    uint64_t h = 1469598103934665603ull;
    for (uint8_t c : b) h = (h ^ c) * 1099511628211ull;
    return h;
}

void put_le32(std::vector<uint8_t>& v, uint32_t x)
{
    for (int i = 0; i < 4; i++) v.push_back((uint8_t)(x >> (8 * i)));
}
/* A test decrementer source on the caller's io is passed through and recorded, so the record replays its values. */
int r_dec_read(void* u, uint32_t* v)
{
    auto* r = (Recorder*)u;
    const int rc = r->inner->dec_read(r->inner->user, v);
    if (!rc) put_le32(r->dec_reads, *v);
    return rc;
}
int r_dec_write(void* u, uint32_t v)
{
    auto* r = (Recorder*)u;
    const int rc = r->inner->dec_write ? r->inner->dec_write(r->inner->user, v) : 0;
    if (!rc) {
        put_le32(r->dec_writes, (uint32_t)(r->dec_reads.size() / 4));
        put_le32(r->dec_writes, v);
    }
    return rc;
}

} // namespace

int capture_job_record(uint32_t key, const pk_job_args* a, const pk_job_io* io, Record& out)
{
    Recorder rec{io, {}, {}, {}, {}, {}};
    pk_job_io w{};
    w.user = &rec;
    w.get = io->get ? r_get : nullptr;
    w.put = io->put ? r_put : nullptr;
    w.atomic_cas_be32 = io->atomic_cas_be32 ? r_cas32 : nullptr;
    w.event_flag_set = io->event_flag_set ? r_event : nullptr;
    w.submit = io->submit ? r_submit : nullptr;
    w.log = io->log ? r_log : nullptr;
    w.atomic_cas_be64 = io->atomic_cas_be64 ? r_cas64 : nullptr;
    w.dec_read = io->dec_read ? r_dec_read : nullptr;
    w.dec_write = io->dec_read ? r_dec_write : nullptr; /* writes are recorded only beside a read source */
    const int status = pk_jobs_run(key, a, &w);

    out = Record();
    out.unit = "job:" + std::to_string(key);
    if (a && a->params) out.add("in.params", a->params, a->params_size);
    else out.add("in.params", nullptr, 0);
    if (a && a->consts && a->consts->data) out.add("in.consts", a->consts->data, a->consts->size);
    for (const auto& s : runs(rec.before)) out.add("in.mem", s.second.data(), s.second.size(), s.first);
    for (const auto& s : runs(rec.after)) out.add("out.mem", s.second.data(), s.second.size(), s.first);
    uint8_t st[4];
    pk_put_be32(st, (uint32_t)status);
    out.add("out.status", st, 4);
    out.add("out.events", rec.events.data(), rec.events.size());
    if (io->dec_read) {
        out.add("in.dec", rec.dec_reads.data(), rec.dec_reads.size());
        if (!rec.dec_writes.empty()) out.add("meta.dec_writes", rec.dec_writes.data(), rec.dec_writes.size());
    }
    return status;
}

int capture_job(uint32_t key, const pk_job_args* a, const pk_job_io* io, const std::string& dir, std::string* path,
                std::string* err)
{
    Record r;
    const int status = capture_job_record(key, a, io, r);
    /* the name: the key, then a hash of every blob, so identical calls give one file */
    std::vector<uint8_t> all;
    for (const Blob& b : r.blobs) {
        all.insert(all.end(), b.name.begin(), b.name.end());
        for (int i = 0; i < 8; i++) all.push_back((uint8_t)(b.ea >> (8 * i)));
        all.insert(all.end(), b.data.begin(), b.data.end());
        all.push_back(0);
    }
    char name[64];
    std::snprintf(name, sizeof name, "job_%02x_%06x-%016llx.pkjr", key >> 24, key & 0xFFFFFFu,
                  (unsigned long long)fnv1a(all));
    const std::string file = dir + "/" + name;
    std::string e;
    if (write_record(file, r, &e)) {
        if (path) *path = file;
    } else {
        if (path) path->clear();
        if (err) *err = e.empty() ? "cannot write " + file : e;
    }
    return status;
}

} // namespace pkdev
