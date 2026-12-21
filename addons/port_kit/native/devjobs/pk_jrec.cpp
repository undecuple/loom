/* addons/port_kit/native/devjobs/pk_jrec.cpp  (developer-only)
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT. */
#include "pk_jrec.h"

#include <cstdio>
#include <cstring>

namespace pkdev {

static const char kMagic[8] = {'P', 'K', 'J', 'R', 'E', 'C', '0', '1'};

const Blob* Record::find(const std::string& name) const
{
    for (const Blob& b : blobs)
        if (b.name == name) return &b;
    return nullptr;
}
Blob* Record::find(const std::string& name)
{
    for (Blob& b : blobs)
        if (b.name == name) return &b;
    return nullptr;
}
std::vector<const Blob*> Record::all(const std::string& name) const
{
    std::vector<const Blob*> v;
    for (const Blob& b : blobs)
        if (b.name == name) v.push_back(&b);
    return v;
}
std::string Record::meta(const std::string& key) const
{
    const Blob* b = find("meta." + key);
    return b ? std::string(b->data.begin(), b->data.end()) : std::string();
}
void Record::add(const std::string& name, const void* data, size_t size, uint64_t ea, uint32_t flags)
{
    Blob b;
    b.name = name;
    b.ea = ea;
    b.flags = flags;
    b.data.assign((const uint8_t*)data, (const uint8_t*)data + size);
    blobs.push_back(std::move(b));
}

namespace {
bool rd(FILE* f, void* p, size_t n) { return n == 0 || std::fread(p, 1, n, f) == n; }
bool wr(FILE* f, const void* p, size_t n) { return n == 0 || std::fwrite(p, 1, n, f) == n; }
uint32_t le32(const uint8_t* p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
uint64_t le64(const uint8_t* p) { return (uint64_t)le32(p) | (uint64_t)le32(p + 4) << 32; }
void put32(uint8_t* p, uint32_t v)
{
    for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i));
}
void put64(uint8_t* p, uint64_t v)
{
    put32(p, (uint32_t)v);
    put32(p + 4, (uint32_t)(v >> 32));
}
} // namespace

bool read_record(const std::string& path, Record& r, std::string* err)
{
    r = Record();
    r.path = path;
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) {
        if (err) *err = "cannot open";
        return false;
    }
    auto fail = [&](const char* m) {
        if (err) *err = m;
        std::fclose(f);
        return false;
    };
    char m[8];
    uint8_t h[8];
    if (!rd(f, m, 8) || std::memcmp(m, kMagic, 8)) return fail("not a PKJREC01 file");
    if (!rd(f, h, 8)) return fail("truncated header");
    const uint32_t n = le32(h), ul = le32(h + 4);
    if (n > 100000 || ul > 4096) return fail("implausible header");
    r.unit.resize(ul);
    if (!rd(f, &r.unit[0], ul)) return fail("truncated unit");
    for (uint32_t i = 0; i < n; i++) {
        uint8_t q[4];
        if (!rd(f, q, 4)) return fail("truncated blob header");
        const uint32_t nl = le32(q);
        if (nl > 4096) return fail("implausible blob name");
        Blob b;
        b.name.resize(nl);
        uint8_t t[20];
        if (!rd(f, &b.name[0], nl) || !rd(f, t, 20)) return fail("truncated blob header");
        b.flags = le32(t);
        b.ea = le64(t + 4);
        const uint64_t sz = le64(t + 12);
        if (sz > (1ull << 32)) return fail("implausible blob size");
        b.data.resize((size_t)sz);
        if (!rd(f, b.data.data(), (size_t)sz)) return fail("truncated blob data");
        r.blobs.push_back(std::move(b));
    }
    uint8_t extra;
    if (std::fread(&extra, 1, 1, f) == 1) return fail("trailing bytes");
    std::fclose(f);
    return true;
}

bool write_record(const std::string& path, const Record& r, std::string* err)
{
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) {
        if (err) *err = "cannot create";
        return false;
    }
    bool ok = wr(f, kMagic, 8);
    uint8_t h[8];
    put32(h, (uint32_t)r.blobs.size());
    put32(h + 4, (uint32_t)r.unit.size());
    ok = ok && wr(f, h, 8) && wr(f, r.unit.data(), r.unit.size());
    for (const Blob& b : r.blobs) {
        uint8_t q[4], t[20];
        put32(q, (uint32_t)b.name.size());
        put32(t, b.flags);
        put64(t + 4, b.ea);
        put64(t + 12, b.data.size());
        ok = ok && wr(f, q, 4) && wr(f, b.name.data(), b.name.size()) && wr(f, t, 20) && wr(f, b.data.data(), b.data.size());
    }
    if (std::fclose(f) != 0) ok = false;
    if (!ok && err) *err = "write failed";
    return ok;
}

} // namespace pkdev
