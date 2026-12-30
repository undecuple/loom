/* addons/port_kit/native/hle/pk_hle_registry.h
 *
 * The NID dispatch table and the service registry (types in pk_hle.h). Registration happens at extension start,
 * from one thread, or at static initialisation through PK_NID_MODULE, PK_HLE_SERVICE and PK_SERVICE_NEED. pk_hle_freeze
 * then closes registration, resolves each row's service and each module's needs, and fails start when any registration
 * failed. After it, lookups and pk_hle_call never lock and are safe from any guest thread.
 *
 * Refusals are typed (pk_hle_status) and never silent:
 *   - a second row for one NID, in the same module or another, is PK_HLE_DUP, and the message names both rows;
 *   - a descriptor of another ABI version is PK_HLE_ABI;
 *   - a failed registration is also kept: pk_hle_freeze returns the first one and its message, whenever it is
 *     called. So a registration made at static initialisation, where no one sees the return value, still fails
 *     start, and one refused after the freeze (a library loaded late, say) shows at the port's next pk_hle_freeze.
 *     A refused module registers none of its rows.
 *
 * At run time, an NID without a row is PK_HLE_UNKNOWN_NID, and a row without a working service is
 * PK_HLE_UNIMPLEMENTED; neither runs anything or writes the register block. pk_hle_call_ex hands the call its own
 * miss: that is what the boot report names. The port then stops with its fatal report:
 *   [<title>] FATAL <pk_hle_fatal_kind(status)> on guest thread '<t>': <pk_hle_miss_text>
 * Every miss text starts with "NID 0x" and the NID's eight hex digits, the field lift/imports/import_status.py reads.
 * pk_hle_first_miss is a process-wide convenience only (the first miss in time since the freeze or the last
 * pk_hle_clear_first_miss, from any thread): with several threads or a second run in one process it may name
 * another call's import.
 *
 * pk_hle_registry_json lists every row and service in a fixed order, as "loom.import-registry/1", the input of
 * lift/imports/import_status.py --registry. */
#ifndef PK_HLE_REGISTRY_H
#define PK_HLE_REGISTRY_H

#include "pk_hle.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Registration. err (may be NULL) receives a message naming the refused row or service, snprintf-style. The module
 * and the descriptor, with everything they point to, must outlive the registry (static storage). */
int pk_nid_register_module(const pk_nid_module* m, char* err, size_t cap);
int pk_service_register(const pk_service_desc* d, char* err, size_t cap);
/* A module's need for a service (pk_hle.h). Refused: another ABI version (PK_HLE_ABI); a NULL module, a module
 * without a name (NULL or empty), a NULL or empty service name, a table size of 0 (PK_HLE_BAD); a slot that an
 * already registered need writes but for another service, version or table size (PK_HLE_DUP, naming both needs: they
 * would get different answers at the freeze, and a NULL could land on a slot whose other module's rows still run);
 * after the freeze (PK_HLE_FROZEN). Needs that share a slot with the same service, version and size are fine. The
 * need is resolved by pk_hle_freeze. */
int pk_service_need_register(const pk_service_need* n, char* err, size_t cap);

/* Close registration, resolve each row's service and each module's needs (their slots are written here). PK_HLE_OK,
 * or the first registration failure since the last reset (its status, and its message in err). It also refuses a
 * need whose module descriptor has no registered rows (PK_HLE_BAD, naming the need and the module, and saying when a
 * module of that name was registered from another descriptor): rows find their needs by the descriptor's address, so
 * that need would hold nothing back. This is checked here, not at registration, since modules and needs may register
 * in any order, and at each freeze without being kept: after the rows are registered, a later freeze starts. A module
 * registered with no rows, plus a need of it, is refused the same way and stops start-up. A failure before the freeze
 * keeps the registry open, and nothing dispatches. Called again after the freeze, it returns OK, or the first
 * registration refused since then (PK_HLE_FROZEN, naming the module or service); the table stays frozen and in use. */
int pk_hle_freeze(char* err, size_t cap);
int pk_hle_frozen(void);

/* One row, as the table resolves it. */
typedef struct pk_nid_entry {
    const pk_nid_row* row;
    const pk_nid_module* module;
    const pk_service_desc* service; /* NULL when the row names none, or names one that is not registered */
    int why;                        /* 0 when a call would run the handler, else the pk_hle_miss_why it would miss with */
    const char* miss_service;       /* when why is not 0: the service the miss is about, as pk_hle_miss.service (the
                                     * row's own, or a needed one that failed); NULL otherwise */
} pk_nid_entry;

/* What a call to nid would do, without calling it: PK_HLE_OK (the handler would run), PK_HLE_UNIMPLEMENTED (a row
 * that can't run: why says which), or PK_HLE_UNKNOWN_NID. *out is filled for both kinds of row. Before the freeze the
 * service comes from the services registered so far. */
int pk_nid_lookup(uint32_t nid, pk_nid_entry* out);

/* Why a call missed. */
typedef enum pk_hle_miss_why {
    PK_HLE_MISS_NO_ROW = 1,               /* no row for the NID (PK_HLE_UNKNOWN_NID) */
    PK_HLE_MISS_NO_HANDLER = 2,           /* the row's handler is NULL */
    PK_HLE_MISS_SERVICE_MISSING = 3,      /* the row names a service that is not registered */
    PK_HLE_MISS_SERVICE_UNIMPLEMENTED = 4, /* the row's service is registered as PK_SERVICE_UNIMPLEMENTED */
    PK_HLE_MISS_SERVICE_VERSION = 5        /* a service the row's module needs has another version or table size */
} pk_hle_miss_why;
/* A service its module needs (pk_service_need) gives the same misses as the row's own service: not registered
 * (PK_HLE_MISS_SERVICE_MISSING), unimplemented (PK_HLE_MISS_SERVICE_UNIMPLEMENTED), or of another interface version or
 * table size (PK_HLE_MISS_SERVICE_VERSION); the miss's service is then the needed one. The row's handler and its own
 * service are checked first, then the module's needs in service-name order: the first that fails is the miss. */

/* One call's miss. */
typedef struct pk_hle_miss {
    int status;            /* PK_HLE_UNKNOWN_NID, PK_HLE_UNIMPLEMENTED, or PK_HLE_NOT_FROZEN before the freeze */
    int why;               /* pk_hle_miss_why; 0 for PK_HLE_NOT_FROZEN */
    uint32_t nid;
    const char* name;      /* the row's name, NULL for an unknown NID */
    const char* module;    /* the row's module, NULL for an unknown NID */
    const char* service;   /* the service the miss is about (the row's own, or one its module needs), NULL when none */
    uint64_t count;        /* misses since the freeze or the last pk_hle_clear_first_miss, this one included */
} pk_hle_miss;

/* The dispatch the lifted code's import stubs call. PK_HLE_OK once the row's handler has run; otherwise
 * PK_HLE_NOT_FROZEN, PK_HLE_UNKNOWN_NID or PK_HLE_UNIMPLEMENTED, with nothing run and ctx untouched. On any of
 * the three, *out (may be NULL) receives this call's own miss: the boot report's fatal line comes from it. A call
 * before the freeze gets status PK_HLE_NOT_FROZEN, its NID, why 0, no row and count 0, and is no boot miss: the
 * first-miss record and the count are unchanged. */
int pk_hle_call_ex(uint32_t nid, pk_guest_ctx* ctx, pk_hle_miss* out);
/* pk_hle_call_ex without the per-call miss. */
int pk_hle_call(uint32_t nid, pk_guest_ctx* ctx);

/* A process-wide convenience: 1 and *out filled with the first miss in time, from any thread, since the freeze or the
 * last pk_hle_clear_first_miss, else 0. Not for the boot report: with several threads, or a second run in one
 * process, it may be another call's miss. */
int pk_hle_first_miss(pk_hle_miss* out);
/* Forget the first miss and the miss count, for a new run in the same process. The table is unchanged. */
void pk_hle_clear_first_miss(void);
/* The miss as one line for the fatal report, snprintf-style. Every kind starts with "NID 0x" and eight hex digits:
 *   NID 0x00000009 has no row
 *   NID 0x00000001 was called before the table was frozen (pk_hle_freeze)
 *   NID 0x00000004 demo.Todo (module demo): the row has no handler
 *   NID 0x00000003 demo.Open (module demo): service demo.fs is not registered
 *   NID 0x00000010 other.Read (module other): service other.io is unimplemented
 *   NID 0x00000030 used.Show (module used): service demo.view has another interface version or table size */
size_t pk_hle_miss_text(const pk_hle_miss* m, char* out, size_t cap);

/* Services. pk_service_find: the descriptor, or NULL. pk_service_ops: PK_HLE_OK and *ops when the service is
 * registered, not unimplemented, and has the caller's interface version and table size; else
 * PK_HLE_UNKNOWN_SERVICE, PK_HLE_UNIMPLEMENTED or PK_HLE_VERSION, and *ops is NULL. */
const pk_service_desc* pk_service_find(const char* name);
int pk_service_ops(const char* name, uint32_t version, uint32_t ops_size, const void** ops);

/* Counts, and entries in NID order (services in name order). pk_nid_at: PK_HLE_OK, or PK_HLE_BAD when i is out of
 * range. pk_service_at: NULL when i is out of range. */
size_t pk_nid_count(void);
int pk_nid_at(size_t i, pk_nid_entry* out);
size_t pk_service_count(void);
const pk_service_desc* pk_service_at(size_t i);

/* "dup", "unknown-nid" ... for any pk_hle_status; "?" for another value. */
const char* pk_hle_status_name(int status);
/* The fatal kind a port prints for a failed call: "import-unresolved" for PK_HLE_UNKNOWN_NID and
 * PK_HLE_UNIMPLEMENTED (the call has no working handler either way; the text tells which), NULL otherwise. */
const char* pk_hle_fatal_kind(int status);

/* The table as JSON (schema "loom.import-registry/1", lift/imports/import_status.py --registry): "title", "abi",
 * "frozen", every service in name order {name, version, state}, every row in NID order {nid, module, name, service,
 * status}, and "syscalls": [] (no syscall rows here yet). A row's status: "native"; "reviewed-stub" for a
 * PK_NID_F_STUB row or a row of a PK_SERVICE_STUB service; "unimplemented" for a NULL handler or an unimplemented
 * service, or a needed service that is unimplemented or of another version or size; "service-missing" when its
 * service, or one its module needs, is not registered. The output does not depend on the order things were
 * registered in. snprintf-style: writes at most cap - 1 bytes and a NUL (out may be NULL when cap is 0) and returns
 * the full length. It holds NIDs and names only. */
size_t pk_hle_registry_json(const char* title, char* out, size_t cap);
/* pk_hle_registry_json written to `path` (through `path`.tmp and a rename), replacing an older file. 0 on success; -1
 * on failure, with the older file left as it was. */
int pk_hle_write_registry(const char* title, const char* path);

/* Tests only: empty and unfreeze the registry, and forget the misses and the kept registration failure. */
void pk_hle_reset_for_tests(void);

#ifdef __cplusplus
}

/* Registration at static initialisation, in the module's own source file, so ports working on separate modules never
 * edit a shared table. A failure is kept and returned by pk_hle_freeze. */
struct pk_hle_registrar {
    explicit pk_hle_registrar(const pk_nid_module* m) { pk_nid_register_module(m, nullptr, 0); }
    explicit pk_hle_registrar(const pk_service_desc* d) { pk_service_register(d, nullptr, 0); }
    explicit pk_hle_registrar(const pk_service_need* n) { pk_service_need_register(n, nullptr, 0); }
};
#define PK_NID_MODULE(ident, name, rows)                                                                               \
    static const pk_nid_module ident##_nid_module = {PK_HLE_ABI_VERSION, name, rows, sizeof(rows) / sizeof((rows)[0])}; \
    static const pk_hle_registrar ident##_nid_registrar(&ident##_nid_module)
#define PK_HLE_SERVICE(ident, desc) static const pk_hle_registrar ident##_service_registrar(&(desc))
/* The module made by PK_NID_MODULE(module_ident, ...) needs the service: its table goes to slot (a const void*) at the
 * freeze. */
#define PK_SERVICE_NEED(ident, module_ident, service, version, ops_size, slot)                                         \
    static const pk_service_need ident##_service_need = {PK_HLE_ABI_VERSION, &module_ident##_nid_module, service,      \
                                                         version, ops_size, &(slot)};                                 \
    static const pk_hle_registrar ident##_need_registrar(&ident##_service_need)
#endif
#endif
