/* addons/port_kit/native/hle/pk_gcm_display.h
 *
 * The "gcm.display" service, version 1: the display state a generic module (a resolution converter's rows, say)
 * shares with the port's renderer, as an interface only. Loom has no provider: a port registers its own (over the
 * flip state its graphics layer already keeps), or a later move brings a generic one. A module takes the table
 * through a pk_service_need (pk_hle_registry.h); when the port has none, the module's rows dispatch as
 * PK_HLE_UNIMPLEMENTED, naming "gcm.display". There is no default table.
 *
 * The contract every provider keeps:
 *   - set_flip_handler(self, opd), set_vblank_handler(self, opd): the guest function descriptors (0 clears) the
 *     provider calls, with one argument, through port.guest's call (pk::hle::GuestCaller) on its own present or
 *     vblank thread, after a flip completes or at each vblank. That call runs the handler on a guest context of the
 *     provider's own (its own stack in r1 and thread-local block in r13, r2 from the descriptor; pk_guest.h).
 *     ASSUMPTION: the argument's value is open, 1 or 0; one port's running code passes 0 and its older code 1, and no
 *     source outside a port settles it yet. A handler is set on a guest thread and called on the present or vblank
 *     thread: the provider makes the setting safe to read there (an atomic word, say). The contract does not say
 *     whether a handler cleared (0) or replaced may still run once more, for a call already started; a module that
 *     frees what its handler uses must allow for that;
 *   - flip_status(self): 0 when the last flip has completed, 1 while one is waiting; read from the provider every time.
 *     The value is passed on as the provider gives it: pk::hle::GcmDisplay does not check that it is 0 or 1;
 *   - reset_flip_status(self): back to waiting (1);
 *   - last_flip_time(self): when the last flip completed, in microseconds of the port's system time (0 before one).
 *     ASSUMPTION: microseconds, from the system_time_t type; not yet checked at a call site;
 *   - queue_flip(self, request): queues one flip for the renderer to take. To a request that passes
 *     pk_flip_request_check it answers exactly one of two: PK_DISPLAY_OK (0, queued) or PK_DISPLAY_QUEUE_FULL (4, the
 *     queue is full; nothing queued). A request that fails the check (a NULL request, a size other than
 *     sizeof(pk_flip_request), an unknown kind) never reaches the provider through pk::hle::GcmDisplay; a provider
 *     called directly with one answers the check's status (1, 2 or 3) and queues nothing. So through
 *     pk::hle::GcmDisplay any answer other than 0 or 4 breaks the contract: it is reported as a fatal
 *     (PK_GUEST_FATAL_SERVICE, through port.guest) and pk::hle::GcmDisplay returns PK_DISPLAY_PROVIDER_FAULT, never
 *     the provider's value. queue_flip does not change flip_status.
 * Every function pointer in the table must be set: the registry checks only the table's size. The other functions may
 * be called from any guest thread, while the present thread completes flips: the provider makes them safe for that.
 * The functions take the table's own self pointer: ops->flip_status(ops->self). */
#ifndef PK_GCM_DISPLAY_H
#define PK_GCM_DISPLAY_H

#include <stddef.h>
#include <stdint.h>

#include "pk_guest.h"

#ifdef __cplusplus
extern "C" {
#endif

#define PK_GCM_DISPLAY_SERVICE "gcm.display"
#define PK_GCM_DISPLAY_VERSION 1u

typedef enum pk_flip_kind {
    PK_FLIP_DISPLAY_BUFFER = 1, /* flip to one of the display buffers the game set up, by id */
    PK_FLIP_RESC_SOURCE = 2     /* flip a source surface through the resolution converter */
} pk_flip_kind;

typedef struct pk_flip_resc_source {
    uint32_t format;      /* the source surface's colour format, as the game gave it */
    uint32_t pitch;       /* bytes per row */
    uint32_t width;
    uint32_t height;
    uint32_t offset;      /* the surface's offset in the graphics memory */
    uint32_t output_mode; /* the converter's output mode, as the game gave it */
    float aspect_h;       /* the converter's horizontal and vertical aspect factors */
    float aspect_v;
} pk_flip_resc_source;

/* One flip: a tagged variant. size is sizeof(pk_flip_request), kind a pk_flip_kind; u holds that kind's data. */
typedef struct pk_flip_request {
    uint32_t size;
    uint32_t kind;
    union {
        uint32_t display_buffer; /* PK_FLIP_DISPLAY_BUFFER: the buffer id */
        pk_flip_resc_source resc_source;
    } u;
} pk_flip_request;

typedef enum pk_display_status {
    PK_DISPLAY_OK = 0,
    PK_DISPLAY_NULL = 1,     /* no request */
    PK_DISPLAY_BAD_SIZE = 2, /* request.size is not sizeof(pk_flip_request) */
    PK_DISPLAY_BAD_KIND = 3, /* request.kind is not a pk_flip_kind */
    PK_DISPLAY_QUEUE_FULL = 4, /* the provider's queue is full: nothing queued */
    PK_DISPLAY_PROVIDER_FAULT = 5 /* pk::hle::GcmDisplay only, after its fatal report: the provider gave another
                                     answer */
} pk_display_status;

/* What a provider refuses before queueing anything, and what pk::hle::GcmDisplay checks before the provider sees it. */
static inline int pk_flip_request_check(const pk_flip_request* r)
{
    if (!r) return PK_DISPLAY_NULL;
    if (r->size != sizeof(pk_flip_request)) return PK_DISPLAY_BAD_SIZE;
    if (r->kind != PK_FLIP_DISPLAY_BUFFER && r->kind != PK_FLIP_RESC_SOURCE) return PK_DISPLAY_BAD_KIND;
    return PK_DISPLAY_OK;
}

typedef struct pk_gcm_display_ops {
    void* self; /* the provider's state, passed to every function */
    void (*set_flip_handler)(void* self, uint32_t opd);
    void (*set_vblank_handler)(void* self, uint32_t opd);
    uint32_t (*flip_status)(void* self);
    void (*reset_flip_status)(void* self);
    uint64_t (*last_flip_time)(void* self);
    int (*queue_flip)(void* self, const pk_flip_request* request);
} pk_gcm_display_ops;

#ifdef __cplusplus
}

#include <cstdint>
#include <cstdio>

namespace pk::hle {

// A module's view of gcm.display. It keeps no state of its own: flip_status and last_flip_time come from the provider
// every time. A NULL table is a port bug (a module using the service without a need) and traps. queue_flip takes the
// calling handler's Guest, whose fatal hook reports a provider that breaks the contract.
class GcmDisplay {
public:
    explicit GcmDisplay(const void* ops) : ops_(static_cast<const pk_gcm_display_ops*>(ops))
    {
        if (!ops_) __builtin_trap();
    }
    void set_flip_handler(std::uint32_t opd) const { ops_->set_flip_handler(ops_->self, opd); }
    void set_vblank_handler(std::uint32_t opd) const { ops_->set_vblank_handler(ops_->self, opd); }
    std::uint32_t flip_status() const { return ops_->flip_status(ops_->self); }
    void reset_flip_status() const { ops_->reset_flip_status(ops_->self); }
    std::uint64_t last_flip_time() const { return ops_->last_flip_time(ops_->self); }
    // PK_DISPLAY_OK or PK_DISPLAY_QUEUE_FULL from the provider; the check's status for a bad request (the provider
    // never sees it); PK_DISPLAY_PROVIDER_FAULT, after a fatal report, for any other answer.
    int queue_flip(const pk_flip_request& r, const Guest& g) const
    {
        const int c = pk_flip_request_check(&r);
        if (c != PK_DISPLAY_OK) return c;
        const int q = ops_->queue_flip(ops_->self, &r);
        if (q == PK_DISPLAY_OK || q == PK_DISPLAY_QUEUE_FULL) return q;
        char t[128];
        std::snprintf(t, sizeof t, "gcm.display queue_flip returned %d (a provider answers a checked request with 0 or 4)", q);
        g.fatal(PK_GUEST_FATAL_SERVICE, t);
        return PK_DISPLAY_PROVIDER_FAULT;
    }

    static pk_flip_request display_buffer(std::uint32_t id)
    {
        pk_flip_request r{};
        r.size = sizeof r;
        r.kind = PK_FLIP_DISPLAY_BUFFER;
        r.u.display_buffer = id;
        return r;
    }
    static pk_flip_request resc_source(const pk_flip_resc_source& src)
    {
        pk_flip_request r{};
        r.size = sizeof r;
        r.kind = PK_FLIP_RESC_SOURCE;
        r.u.resc_source = src;
        return r;
    }

private:
    const pk_gcm_display_ops* ops_;
};

} // namespace pk::hle
#endif
#endif
