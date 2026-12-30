/* addons/port_kit/native/hle/pk_hle_registry.cpp
 *
 * The NID dispatch table and the service registry (see pk_hle_registry.h). Rows are kept sorted by NID and services
 * by name; registration takes a mutex and inserts in order. After pk_hle_freeze nothing changes, so lookups and
 * pk_hle_call are a lock-free binary search (the frozen flag is published with release/acquire ordering, and with it
 * each row's resolved service, each row's failed need and each need's slot). The state
 * lives in a function-local static, so modules registered at static initialisation find it ready in any order. */
#include "pk_hle_registry.h"

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <mutex>
#include <string>
#include <system_error>
#include <vector>

namespace {

struct Row {
    uint32_t nid;
    const pk_nid_row* row;
    const pk_nid_module* module;
    const pk_service_desc* service; // resolved at the freeze
    int need_why;                   // the module's first failed need, resolved at the freeze (0 when none)
    const char* need_service;       // that need's service
};

struct State {
    std::mutex mu;
    std::vector<Row> rows;                       // sorted by NID
    std::vector<const pk_service_desc*> services; // sorted by name
    std::vector<const pk_service_need*> needs;    // in registration order
    std::atomic<int> frozen{0};
    int first_err = PK_HLE_OK; // the first failed registration since the last reset
    std::string first_err_text;
    std::mutex miss_mu;
    bool missed = false;
    pk_hle_miss miss{};
    std::atomic<uint64_t> misses{0};
};

State& st()
{
    static State s;
    return s;
}

bool abi_ok(uint32_t abi)
{
    return abi == PK_HLE_ABI_VERSION;
}

std::string hex_nid(uint32_t nid)
{
    char b[16];
    std::snprintf(b, sizeof b, "0x%08X", nid);
    return b;
}

std::string row_text(const pk_nid_row* r, const pk_nid_module* m)
{
    return std::string(r->name) + " (module " + m->name + ")";
}

size_t copy_out(const std::string& j, char* out, size_t cap)
{
    if (out && cap) {
        const size_t n = j.size() < cap - 1 ? j.size() : cap - 1;
        std::memcpy(out, j.data(), n);
        out[n] = 0;
    }
    return j.size();
}

// Refuse: keep the first failure for pk_hle_freeze, and hand the message to the caller. Called under s.mu.
int refuse(State& s, int status, const std::string& text, char* err, size_t cap)
{
    if (s.first_err == PK_HLE_OK) {
        s.first_err = status;
        s.first_err_text = text;
    }
    copy_out(text, err, cap);
    return status;
}

size_t lower_bound_nid(const std::vector<Row>& rows, uint32_t nid)
{
    size_t lo = 0, hi = rows.size();
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2;
        if (rows[mid].nid < nid)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

const Row* find_row(const State& s, uint32_t nid)
{
    const size_t i = lower_bound_nid(s.rows, nid);
    return (i < s.rows.size() && s.rows[i].nid == nid) ? &s.rows[i] : nullptr;
}

size_t lower_bound_service(const std::vector<const pk_service_desc*>& v, const char* name)
{
    size_t lo = 0, hi = v.size();
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2;
        if (std::strcmp(v[mid]->name, name) < 0)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

const pk_service_desc* find_service(const State& s, const char* name)
{
    if (!name) return nullptr;
    const size_t i = lower_bound_service(s.services, name);
    return (i < s.services.size() && std::strcmp(s.services[i]->name, name) == 0) ? s.services[i] : nullptr;
}

// pk_service_ops's answer for a found (or NULL) descriptor: the one check of state, version and table size.
int ops_of(const pk_service_desc* d, uint32_t version, uint32_t ops_size, const void** ops)
{
    if (ops) *ops = nullptr;
    if (!d) return PK_HLE_UNKNOWN_SERVICE;
    if (d->state == PK_SERVICE_UNIMPLEMENTED) return PK_HLE_UNIMPLEMENTED;
    if (d->version != version || d->ops_size != ops_size) return PK_HLE_VERSION;
    if (ops) *ops = d->ops;
    return PK_HLE_OK;
}

// The miss a failed need gives (0 for none).
int need_miss_why(int status)
{
    switch (status) {
    case PK_HLE_OK: return 0;
    case PK_HLE_UNKNOWN_SERVICE: return PK_HLE_MISS_SERVICE_MISSING;
    case PK_HLE_UNIMPLEMENTED: return PK_HLE_MISS_SERVICE_UNIMPLEMENTED;
    }
    return PK_HLE_MISS_SERVICE_VERSION;
}

// The first of module m's needs that fails, in service-name order (ties: the first registered), from the services
// registered so far: its miss, and its service in *svc. 0 when every need holds. Called under s.mu or after the freeze.
int need_why(const State& s, const pk_nid_module* m, const char** svc)
{
    const pk_service_need* first = nullptr;
    int why = 0;
    for (const pk_service_need* n : s.needs) {
        if (n->module != m) continue;
        const int w = need_miss_why(ops_of(find_service(s, n->service), n->version, n->ops_size, nullptr));
        if (w && (!first || std::strcmp(n->service, first->service) < 0)) {
            first = n;
            why = w;
        }
    }
    if (svc) *svc = first ? first->service : nullptr;
    return why;
}

// "need of module m for service s (version v, table size n)", for messages.
std::string need_text(const pk_service_need* n)
{
    const char* m = n->module && n->module->name ? n->module->name : "(null)";
    const char* sv = n->service ? n->service : "(null)";
    return std::string("need of module ") + m + " for service " + sv + " (version " +
           std::to_string(n->version) + ", table size " + std::to_string(n->ops_size) + ")";
}

bool same_need(const pk_service_need* a, const pk_service_need* b)
{
    return std::strcmp(a->service, b->service) == 0 && a->version == b->version && a->ops_size == b->ops_size;
}

// A registered need that writes the same slot as n but asks for another service, version or table size, else NULL.
// Two such needs would get different answers at the freeze, and the later one's would overwrite the earlier one's
// table while that module's rows still run. Called under s.mu.
const pk_service_need* slot_conflict(const State& s, const pk_service_need* n)
{
    if (!n->slot) return nullptr;
    for (const pk_service_need* o : s.needs)
        if (o->slot == n->slot && !same_need(o, n)) return o;
    return nullptr;
}

// The first registered need whose module descriptor no registered row uses, and in *text why, else NULL. Rows find
// their module's needs by the descriptor's address, so such a need holds nothing back: a static const descriptor in a
// header that two files include is two descriptors, and the need may name the one whose rows were never registered.
// A module registered with no rows has nothing a need could hold back either. Called under s.mu.
const pk_service_need* need_without_rows(const State& s, std::string* text)
{
    for (const pk_service_need* n : s.needs) {
        bool rows = false;
        const pk_nid_module* twin = nullptr;
        for (const Row& r : s.rows) {
            if (r.module == n->module) {
                rows = true;
                break;
            }
            if (!twin && std::strcmp(r.module->name, n->module->name) == 0) twin = r.module;
        }
        if (rows) continue;
        *text = need_text(n) + ": its module descriptor has no registered rows";
        if (twin)
            *text += std::string("; the rows of module ") + n->module->name +
                     " were registered from another descriptor with the same name (define the descriptor once, in "
                     "one file, and name that one in the module and the need)";
        else
            *text += std::string("; no module named ") + n->module->name + " has registered rows";
        return n;
    }
    return nullptr;
}

// A row as a call would see it before the freeze: its service and its needs from what is registered so far.
Row resolved(const State& s, Row r)
{
    r.service = find_service(s, r.row->service);
    r.need_why = need_why(s, r.module, &r.need_service);
    return r;
}

// A message naming both rows when m gives an NID twice, or gives one that is already registered; else empty.
std::string duplicate_of(const State& s, const pk_nid_module* m)
{
    std::vector<const pk_nid_row*> mine;
    for (size_t i = 0; i < m->count; i++) mine.push_back(&m->rows[i]);
    std::stable_sort(mine.begin(), mine.end(), [](const pk_nid_row* a, const pk_nid_row* b) { return a->nid < b->nid; });
    for (size_t i = 1; i < mine.size(); i++)
        if (mine[i]->nid == mine[i - 1]->nid)
            return "NID " + hex_nid(mine[i]->nid) + " given twice: " + row_text(mine[i - 1], m) + " and " +
                   row_text(mine[i], m);
    for (const pk_nid_row* r : mine)
        if (const Row* old = find_row(s, r->nid))
            return "NID " + hex_nid(r->nid) + " given twice: " + row_text(old->row, old->module) + " and " +
                   row_text(r, m);
    return {};
}

// What a call to this row does: 0 when the handler runs, else the pk_hle_miss_why. *svc (may be NULL) receives the
// service the miss is about: the row's own, or its module's failed need.
int row_why(const Row& r, const char** svc = nullptr)
{
    if (svc) *svc = r.row->service;
    if (!r.row->fn) return PK_HLE_MISS_NO_HANDLER;
    if (r.row->service) {
        if (!r.service) return PK_HLE_MISS_SERVICE_MISSING;
        if (r.service->state == PK_SERVICE_UNIMPLEMENTED) return PK_HLE_MISS_SERVICE_UNIMPLEMENTED;
    }
    if (svc && r.need_why) *svc = r.need_service;
    return r.need_why;
}

// The call's own miss goes to out (when given); the process-wide first miss is kept only if none is yet.
int note_miss(State& s, int status, int why, uint32_t nid, const Row* r, const char* service, pk_hle_miss* out)
{
    pk_hle_miss mine{};
    mine.status = status;
    mine.why = why;
    mine.nid = nid;
    mine.name = r ? r->row->name : nullptr;
    mine.module = r ? r->module->name : nullptr;
    mine.service = service;
    mine.count = s.misses.fetch_add(1, std::memory_order_relaxed) + 1;
    {
        std::lock_guard<std::mutex> lk(s.miss_mu);
        if (!s.missed) {
            s.missed = true;
            s.miss = mine;
        }
    }
    if (out) *out = mine;
    return status;
}

void json_string(std::string& o, const char* s)
{
    if (!s) {
        o += "null";
        return;
    }
    o += '"';
    for (const unsigned char* p = (const unsigned char*)s; *p; p++) {
        if (*p == '"' || *p == '\\') {
            o += '\\';
            o += (char)*p;
        } else if (*p < 0x20) {
            char b[8];
            std::snprintf(b, sizeof b, "\\u%04x", *p);
            o += b;
        } else
            o += (char)*p;
    }
    o += '"';
}

const char* state_name(uint32_t state)
{
    switch (state) {
    case PK_SERVICE_NATIVE: return "native";
    case PK_SERVICE_STUB: return "reviewed-stub";
    case PK_SERVICE_UNIMPLEMENTED: return "unimplemented";
    }
    return "?";
}

std::string registry_json(const char* title)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    std::string o = "{\"schema\": \"loom.import-registry/1\", \"title\": ";
    json_string(o, title);
    o += ", \"abi\": " + std::to_string(PK_HLE_ABI_VERSION);
    o += ", \"frozen\": ";
    o += s.frozen.load(std::memory_order_relaxed) ? "true" : "false";
    o += ",\n \"services\": [";
    for (size_t i = 0; i < s.services.size(); i++) {
        const pk_service_desc* d = s.services[i];
        o += i ? ",\n  " : "\n  ";
        o += "{\"name\": ";
        json_string(o, d->name);
        o += ", \"version\": " + std::to_string(d->version) + ", \"state\": \"" + state_name(d->state) + "\"}";
    }
    o += s.services.empty() ? "],\n \"imports\": [" : "\n ],\n \"imports\": [";
    for (size_t i = 0; i < s.rows.size(); i++) {
        const Row r = resolved(s, s.rows[i]); // the same answer before and after the freeze
        const int why = row_why(r);
        const char* status = why == PK_HLE_MISS_SERVICE_MISSING          ? "service-missing"
                             : why                                       ? "unimplemented"
                             : (r.row->flags & PK_NID_F_STUB) || (r.service && r.service->state == PK_SERVICE_STUB)
                                 ? "reviewed-stub"
                                 : "native";
        o += i ? ",\n  " : "\n  ";
        o += "{\"nid\": \"" + hex_nid(r.nid) + "\", \"module\": ";
        json_string(o, r.module->name);
        o += ", \"name\": ";
        json_string(o, r.row->name);
        o += ", \"service\": ";
        json_string(o, r.row->service);
        o += ", \"status\": \"";
        o += status;
        o += "\"}";
    }
    o += s.rows.empty() ? "],\n \"syscalls\": []}\n" : "\n ],\n \"syscalls\": []}\n";
    return o;
}

} // namespace

extern "C" {

int pk_nid_register_module(const pk_nid_module* m, char* err, size_t cap)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    if (s.frozen.load(std::memory_order_relaxed))
        return refuse(s, PK_HLE_FROZEN,
                      std::string("module ") + (m && m->name ? m->name : "(null)") + ": registration after the freeze",
                      err, cap);
    if (!m) return refuse(s, PK_HLE_BAD, "NULL module", err, cap);
    const std::string mname = m->name ? m->name : "(null)";
    if (!abi_ok(m->abi))
        return refuse(s, PK_HLE_ABI,
                      "module " + mname + ": ABI version " + std::to_string(m->abi) + ", this build is " +
                          std::to_string(PK_HLE_ABI_VERSION),
                      err, cap);
    if (!m->name || !*m->name) return refuse(s, PK_HLE_BAD, "a module without a name", err, cap);
    if (m->count && !m->rows) return refuse(s, PK_HLE_BAD, "module " + mname + ": NULL rows", err, cap);
    for (size_t i = 0; i < m->count; i++) {
        const pk_nid_row& r = m->rows[i];
        const std::string where = "module " + mname + " row " + std::to_string(i) + " (" + hex_nid(r.nid) + ")";
        if (!r.name || !*r.name) return refuse(s, PK_HLE_BAD, where + ": no name", err, cap);
        if (r.service && !*r.service) return refuse(s, PK_HLE_BAD, where + ": an empty service name", err, cap);
        if (r.flags & ~PK_NID_F_STUB)
            return refuse(s, PK_HLE_BAD, where + ": unknown flag bits " + std::to_string(r.flags & ~PK_NID_F_STUB), err, cap);
    }
    std::string dup = duplicate_of(s, m);
    if (!dup.empty()) return refuse(s, PK_HLE_DUP, dup, err, cap);
    for (size_t i = 0; i < m->count; i++) {
        const Row r{m->rows[i].nid, &m->rows[i], m, nullptr, 0, nullptr};
        s.rows.insert(s.rows.begin() + (std::ptrdiff_t)lower_bound_nid(s.rows, r.nid), r);
    }
    copy_out("", err, cap);
    return PK_HLE_OK;
}

int pk_service_register(const pk_service_desc* d, char* err, size_t cap)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    if (s.frozen.load(std::memory_order_relaxed))
        return refuse(s, PK_HLE_FROZEN,
                      std::string("service ") + (d && d->name ? d->name : "(null)") + ": registration after the freeze",
                      err, cap);
    if (!d) return refuse(s, PK_HLE_BAD, "NULL service", err, cap);
    const std::string name = d->name ? d->name : "(null)";
    if (!abi_ok(d->abi))
        return refuse(s, PK_HLE_ABI,
                      "service " + name + ": ABI version " + std::to_string(d->abi) + ", this build is " +
                          std::to_string(PK_HLE_ABI_VERSION),
                      err, cap);
    if (!d->name || !*d->name) return refuse(s, PK_HLE_BAD, "a service without a name", err, cap);
    if (d->state < PK_SERVICE_NATIVE || d->state > PK_SERVICE_UNIMPLEMENTED)
        return refuse(s, PK_HLE_BAD, "service " + name + ": unknown state " + std::to_string(d->state), err, cap);
    if (!d->ops != !d->ops_size)
        return refuse(s, PK_HLE_BAD, "service " + name + ": ops and ops_size must both be set or both be 0", err, cap);
    if (const pk_service_desc* old = find_service(s, d->name))
        return refuse(s, PK_HLE_DUP,
                      "service " + name + " registered twice (versions " + std::to_string(old->version) + " and " +
                          std::to_string(d->version) + ")",
                      err, cap);
    s.services.insert(s.services.begin() + (std::ptrdiff_t)lower_bound_service(s.services, d->name), d);
    copy_out("", err, cap);
    return PK_HLE_OK;
}

int pk_service_need_register(const pk_service_need* n, char* err, size_t cap)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    const std::string what = std::string("need of module ") +
                             (n && n->module && n->module->name ? n->module->name : "(null)") + " for service " +
                             (n && n->service ? n->service : "(null)");
    if (s.frozen.load(std::memory_order_relaxed))
        return refuse(s, PK_HLE_FROZEN, what + ": registration after the freeze", err, cap);
    if (!n) return refuse(s, PK_HLE_BAD, "NULL need", err, cap);
    if (!abi_ok(n->abi))
        return refuse(s, PK_HLE_ABI,
                      what + ": ABI version " + std::to_string(n->abi) + ", this build is " +
                          std::to_string(PK_HLE_ABI_VERSION),
                      err, cap);
    if (!n->module) return refuse(s, PK_HLE_BAD, what + ": no module", err, cap);
    if (!n->module->name || !*n->module->name) return refuse(s, PK_HLE_BAD, what + ": its module has no name", err, cap);
    if (!n->service || !*n->service) return refuse(s, PK_HLE_BAD, what + ": no service name", err, cap);
    if (n->ops_size == 0)
        return refuse(s, PK_HLE_BAD, need_text(n) + ": a table size of 0 (a need asks for a service's table)", err, cap);
    if (const pk_service_need* o = slot_conflict(s, n))
        return refuse(s, PK_HLE_DUP,
                      need_text(n) + ": its slot is already the slot of the " + need_text(o) +
                          "; needs that share a slot must ask for the same service, version and table size",
                      err, cap);
    s.needs.push_back(n);
    copy_out("", err, cap);
    return PK_HLE_OK;
}

int pk_hle_freeze(char* err, size_t cap)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    if (s.first_err != PK_HLE_OK) { // before the freeze it stops the freeze; after it, a late registration was refused
        copy_out(s.first_err_text, err, cap);
        return s.first_err;
    }
    if (s.frozen.load(std::memory_order_relaxed)) {
        copy_out("", err, cap);
        return PK_HLE_OK;
    }
    std::string why; // reported, not kept: the next freeze checks again, so rows registered since then count
    if (need_without_rows(s, &why)) {
        copy_out(why, err, cap);
        return PK_HLE_BAD;
    }
    for (const pk_service_need* n : s.needs)
        if (n->slot) ops_of(find_service(s, n->service), n->version, n->ops_size, n->slot); // NULL if it fails
    for (Row& r : s.rows) r = resolved(s, r);
    s.frozen.store(1, std::memory_order_release);
    copy_out("", err, cap);
    return PK_HLE_OK;
}

int pk_hle_frozen(void) { return st().frozen.load(std::memory_order_acquire); }

int pk_nid_lookup(uint32_t nid, pk_nid_entry* out)
{
    State& s = st();
    Row r{};
    if (s.frozen.load(std::memory_order_acquire)) {
        const Row* p = find_row(s, nid);
        if (!p) return PK_HLE_UNKNOWN_NID;
        r = *p;
    } else {
        std::lock_guard<std::mutex> lk(s.mu);
        const Row* p = find_row(s, nid);
        if (!p) return PK_HLE_UNKNOWN_NID;
        r = resolved(s, *p); // what the freeze will resolve, from the services so far
    }
    const char* svc = nullptr;
    const int why = row_why(r, &svc);
    if (out) *out = {r.row, r.module, r.service, why, why ? svc : nullptr};
    return why ? PK_HLE_UNIMPLEMENTED : PK_HLE_OK;
}

int pk_hle_call_ex(uint32_t nid, pk_guest_ctx* ctx, pk_hle_miss* out)
{
    State& s = st();
    if (!s.frozen.load(std::memory_order_acquire)) {
        if (out) { // not a boot miss: the first-miss record and the count are left alone
            *out = pk_hle_miss{};
            out->status = PK_HLE_NOT_FROZEN;
            out->nid = nid;
        }
        return PK_HLE_NOT_FROZEN;
    }
    const Row* r = find_row(s, nid);
    if (!r) return note_miss(s, PK_HLE_UNKNOWN_NID, PK_HLE_MISS_NO_ROW, nid, nullptr, nullptr, out);
    const char* svc = nullptr;
    if (const int why = row_why(*r, &svc)) return note_miss(s, PK_HLE_UNIMPLEMENTED, why, nid, r, svc, out);
    r->row->fn(ctx);
    return PK_HLE_OK;
}

int pk_hle_call(uint32_t nid, pk_guest_ctx* ctx) { return pk_hle_call_ex(nid, ctx, nullptr); }

void pk_hle_clear_first_miss(void)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.miss_mu);
    s.missed = false;
    s.miss = pk_hle_miss{};
    s.misses.store(0, std::memory_order_relaxed);
}

int pk_hle_first_miss(pk_hle_miss* out)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.miss_mu);
    if (!s.missed) return 0;
    if (out) {
        *out = s.miss;
        out->count = s.misses.load(std::memory_order_relaxed);
    }
    return 1;
}

size_t pk_hle_miss_text(const pk_hle_miss* m, char* out, size_t cap)
{
    if (!m) return copy_out("", out, cap);
    if (m->status == PK_HLE_NOT_FROZEN)
        return copy_out("NID " + hex_nid(m->nid) + " was called before the table was frozen (pk_hle_freeze)", out, cap);
    if (m->status == PK_HLE_UNKNOWN_NID || !m->name) return copy_out("NID " + hex_nid(m->nid) + " has no row", out, cap);
    std::string t = "NID " + hex_nid(m->nid) + " " + m->name + " (module " + (m->module ? m->module : "?") + "): ";
    const std::string svc = m->service ? m->service : "?";
    switch (m->why) {
    case PK_HLE_MISS_NO_HANDLER: t += "the row has no handler"; break;
    case PK_HLE_MISS_SERVICE_MISSING: t += "service " + svc + " is not registered"; break;
    case PK_HLE_MISS_SERVICE_UNIMPLEMENTED: t += "service " + svc + " is unimplemented"; break;
    case PK_HLE_MISS_SERVICE_VERSION: t += "service " + svc + " has another interface version or table size"; break;
    default: t += "unimplemented"; break;
    }
    return copy_out(t, out, cap);
}

const pk_service_desc* pk_service_find(const char* name)
{
    State& s = st();
    if (s.frozen.load(std::memory_order_acquire)) return find_service(s, name);
    std::lock_guard<std::mutex> lk(s.mu);
    return find_service(s, name);
}

int pk_service_ops(const char* name, uint32_t version, uint32_t ops_size, const void** ops)
{
    return ops_of(pk_service_find(name), version, ops_size, ops);
}

size_t pk_nid_count(void)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    return s.rows.size();
}

int pk_nid_at(size_t i, pk_nid_entry* out)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    if (i >= s.rows.size()) return PK_HLE_BAD;
    const Row r = resolved(s, s.rows[i]);
    const char* svc = nullptr;
    const int why = row_why(r, &svc);
    if (out) *out = {r.row, r.module, r.service, why, why ? svc : nullptr};
    return PK_HLE_OK;
}

size_t pk_service_count(void)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    return s.services.size();
}

const pk_service_desc* pk_service_at(size_t i)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    return i < s.services.size() ? s.services[i] : nullptr;
}

const char* pk_hle_status_name(int status)
{
    switch (status) {
    case PK_HLE_OK: return "ok";
    case PK_HLE_DUP: return "dup";
    case PK_HLE_ABI: return "abi";
    case PK_HLE_BAD: return "bad";
    case PK_HLE_FROZEN: return "frozen";
    case PK_HLE_NOT_FROZEN: return "not-frozen";
    case PK_HLE_UNKNOWN_NID: return "unknown-nid";
    case PK_HLE_UNIMPLEMENTED: return "unimplemented";
    case PK_HLE_UNKNOWN_SERVICE: return "unknown-service";
    case PK_HLE_VERSION: return "version";
    }
    return "?";
}

const char* pk_hle_fatal_kind(int status)
{
    return (status == PK_HLE_UNKNOWN_NID || status == PK_HLE_UNIMPLEMENTED) ? "import-unresolved" : nullptr;
}

size_t pk_hle_registry_json(const char* title, char* out, size_t cap) { return copy_out(registry_json(title), out, cap); }

int pk_hle_write_registry(const char* title, const char* path)
{
    if (!path || !*path) return -1;
    const std::string j = registry_json(title);
    const std::string tmp = std::string(path) + ".tmp";
    FILE* f = std::fopen(tmp.c_str(), "wb");
    if (!f) return -1;
    const bool written = std::fwrite(j.data(), 1, j.size(), f) == j.size();
    const bool closed = std::fclose(f) == 0; // a full disk may show only here
    std::error_code ec;
    if (written && closed) std::filesystem::rename(tmp, path, ec); // replaces an older file (std::rename may not)
    if (!written || !closed || ec) { // the older file is still there, whole
        std::remove(tmp.c_str());
        return -1;
    }
    return 0;
}

void pk_hle_reset_for_tests(void)
{
    State& s = st();
    std::lock_guard<std::mutex> lk(s.mu);
    s.rows.clear();
    s.services.clear();
    for (const pk_service_need* n : s.needs)
        if (n->slot) *n->slot = nullptr;
    s.needs.clear();
    s.frozen.store(0, std::memory_order_release);
    s.first_err = PK_HLE_OK;
    s.first_err_text.clear();
    std::lock_guard<std::mutex> lk2(s.miss_mu);
    s.missed = false;
    s.miss = pk_hle_miss{};
    s.misses.store(0, std::memory_order_relaxed);
}

} // extern "C"
