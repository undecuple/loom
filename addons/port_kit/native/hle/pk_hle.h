/* addons/port_kit/native/hle/pk_hle.h
 *
 * The native HLE ABI for route B ports: the types a title uses to hand Loom its firmware import rows (NID dispatch)
 * and its platform services (pad, save data, dialogs, file system ...). The lifter turns each firmware import stub
 * into one call by NID; the port resolves that call through the dispatch table (pk_hle_registry.h) to a native
 * handler. Nothing here interprets guest code: a handler is a plain host function over the guest register block.
 *
 * Two descriptors, both versioned with PK_HLE_ABI_VERSION:
 *   - pk_nid_module: a named set of import rows {nid, name, handler, service, flags};
 *   - pk_service_desc: one platform service, by name, with its own interface version, its state (native, reviewed
 *     stub, unimplemented) and its function table.
 * A row may name the service it belongs to. A call to a row whose service is not registered, or is registered as
 * unimplemented, or whose handler is NULL, runs nothing and returns PK_HLE_UNIMPLEMENTED, so a boot report can name
 * the first missing service. There is no log-and-continue default: an unresolved call is a fatal report.
 *
 * A third descriptor, pk_service_need, says that every row of one module uses another service's table (the port's
 * guest access, a display service ...). The freeze looks each one up with the version and table size the module was
 * written against and hands the table to the module; when it is missing, unimplemented or of another version or
 * size, the module's rows dispatch as PK_HLE_UNIMPLEMENTED, naming that service.
 *
 * Header is C (usable from C and C++), no dependencies beyond <stdint.h>/<stddef.h>. */
#ifndef PK_HLE_H
#define PK_HLE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PK_HLE_ABI_VERSION 1u

/* Every result of the registry, the dispatch and the service lookups (pk_hle_registry.h). */
typedef enum pk_hle_status {
    PK_HLE_OK = 0,
    PK_HLE_DUP = 1,             /* registration: the NID or the service name is already registered, or a need's slot
                                 * is another need's with a different request (both named) */
    PK_HLE_ABI = 2,             /* registration: descriptor abi != PK_HLE_ABI_VERSION */
    PK_HLE_BAD = 3,             /* registration: a NULL or empty name, NULL rows with a count, a bad state or flag, a
                                 * need with table size 0; the freeze: a need whose module has no registered rows */
    PK_HLE_FROZEN = 4,          /* registration after pk_hle_freeze */
    PK_HLE_NOT_FROZEN = 5,      /* dispatch before pk_hle_freeze */
    PK_HLE_UNKNOWN_NID = 6,     /* dispatch or lookup: no row for the NID */
    PK_HLE_UNIMPLEMENTED = 7,   /* dispatch: the row exists, but its handler is NULL, or its service is missing or
                                 * registered as unimplemented */
    PK_HLE_UNKNOWN_SERVICE = 8, /* service lookup: no service of that name */
    PK_HLE_VERSION = 9          /* service lookup: the service's interface version or table size is not the caller's */
} pk_hle_status;

/* The guest register block a handler reads its arguments from and writes its result to. Loom never looks inside:
 * the port defines it (or converts its lifter's context to it), so one handler type serves every port. */
typedef struct pk_guest_ctx pk_guest_ctx;

/* An import handler. It returns nothing: the guest's result goes into the register block. Define every handler with
 * exactly this type, taking pk_guest_ctx*, and convert the pointer inside it to the port's own context type:
 *   static void my_sum(pk_guest_ctx* c) { auto* ctx = reinterpret_cast<my_ctx*>(c); ... }
 * Never cast a function of another type (one taking the lifter's context, say) to pk_nid_fn: calling through a cast
 * function pointer is undefined behaviour, and UBSan (-fsanitize=function) reports it. */
typedef void (*pk_nid_fn)(pk_guest_ctx* ctx);

/* Row flags (pk_nid_row.flags). */
#define PK_NID_F_STUB 0x1u /* a reviewed stub: a fixed answer someone reviewed, with a note in the port saying why */

typedef struct pk_nid_row {
    uint32_t nid;        /* the import's NID; unique over every registered module */
    const char* name;    /* the function's name, for reports (e.g. "demo.Sum") */
    pk_nid_fn fn;        /* NULL: declared but not implemented, a call returns PK_HLE_UNIMPLEMENTED */
    const char* service; /* the service the row belongs to (pk_service_desc.name), or NULL for none */
    uint32_t flags;      /* PK_NID_F_* */
} pk_nid_row;

typedef struct pk_nid_module {
    uint32_t abi;            /* PK_HLE_ABI_VERSION */
    const char* name;        /* the firmware module's name, for reports (e.g. "demo") */
    const pk_nid_row* rows;  /* must outlive the registry (static storage) */
    size_t count;
} pk_nid_module;

/* Service states (pk_service_desc.state). */
typedef enum pk_service_state {
    PK_SERVICE_NATIVE = 1,       /* a native implementation */
    PK_SERVICE_STUB = 2,         /* reviewed fixed answers; its rows list as reviewed stubs */
    PK_SERVICE_UNIMPLEMENTED = 3 /* named so the table is complete, but calls into it are PK_HLE_UNIMPLEMENTED */
} pk_service_state;

typedef struct pk_service_desc {
    uint32_t abi;        /* PK_HLE_ABI_VERSION */
    const char* name;    /* unique, e.g. "demo.pad" */
    uint32_t version;    /* the service's own interface version: what its ops table looks like */
    uint32_t state;      /* pk_service_state */
    const void* ops;     /* the service's function table, its type defined by the service's own header; may be NULL */
    uint32_t ops_size;   /* sizeof that table (0 when ops is NULL); a need takes it only when the size is exactly
                          * the need's, bigger or smaller refused, as the version must be the need's. The registry
                          * checks only the size: every function pointer in the table must be set */
} pk_service_desc;

/* A module's need for a service's table. At the freeze, pk_hle_freeze looks the service up as pk_service_ops does,
 * with this version and table size, and writes the table to *slot (NULL when the lookup fails). When it fails, every
 * row of the module dispatches as PK_HLE_UNIMPLEMENTED, and the miss names this service. A module declares one need
 * per service its handlers use; a handler then reads the table from its slot, which is never NULL when it runs.
 * module must be the very descriptor the module's rows were registered from: the freeze refuses a need whose
 * descriptor has no registered rows (PK_HLE_BAD, naming the need and the module), since it would hold nothing back. A
 * descriptor that is static const in a header is one per file: define it once, in one file. */
typedef struct pk_service_need {
    uint32_t abi;                /* PK_HLE_ABI_VERSION */
    const pk_nid_module* module; /* the module whose rows need the service (the descriptor itself, not its name) */
    const char* service;         /* pk_service_desc.name */
    uint32_t version;            /* the interface version the module was written against */
    uint32_t ops_size;           /* sizeof the table the module was written against; 0 is refused */
    const void** slot;           /* receives the table at the freeze, NULL when the need fails; may be NULL */
} pk_service_need;

#ifdef __cplusplus
}
#endif
#endif
