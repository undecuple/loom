/* addons/port_kit/native/bcheck/pk_bc.h  (developer-only: never in player builds)
 *
 * The behaviour check, gate side: a native rewrite of a lifted PPU function is run from a recorded start state and
 * compared with the lifted body's recorded outcome (memory, host calls, the pending continuation, the context under a
 * policy, the frame header, the FP environment). See README.md, "The behaviour check (gate)". Linux x86-64 only. */
#ifndef PK_BC_H
#define PK_BC_H

#include <cstddef>
#include <cstdint>

namespace pkbc {

enum class Class { gameplay, presentation, render };
enum class Exit { live, abi, strict, custom };
using Body = void (*)(void* ctx); /* the lifter's context, passed opaque */

/* loom.ppu-ctx/1: every field of the carried lifter's ppu_context (1,104 bytes), by name. */
enum Kind : uint8_t { K_GPR, K_FPR, K_VR, K_CR, K_SPR, K_FPSCR, K_VSCR, K_MISC };
enum FieldClass : uint8_t { C_PRESERVED, C_RESULT, C_VOLATILE, C_NEVER };
struct CtxField {
    const char* name;
    uint32_t offset, size;
    uint8_t kind, cls;
};
struct CtxLayout {
    const char* id;
    uint32_t size;
    const CtxField* fields;
    size_t count;
};
const CtxLayout& ppu_ctx_layout();
const CtxField* ctx_field(const char* name); /* nullptr when the layout has no such field */

/* The gate's command line (README): bc_harness gate fn:0x%08X REC... --table ROWS --body twin|lifted|noop ... */
int gate_main(int argc, char** argv);

/* What a harness links in beside the gate (bcheck_table.py harness writes it): one entry per function of the lift.
 * `sym` is the symbol the lifted code names (the binding, for an override), `lifted` the body to run as lifted code,
 * `twin` the native body of a row (or nullptr). */
enum FnClass : uint8_t { FN_LIFTED = 0, FN_HOST = 1, FN_OPAQUE = 2 };
struct FnEntry {
    uint32_t addr;
    void* sym;
    uint8_t cls;
    Body lifted;
    Body twin;
};
/* The binding of every override: the checked row's bound body, a played-back host or opaque callee, or the lifted
 * body of any other row. */
void bound_call(uint32_t addr, void* ctx);

} // namespace pkbc

extern const pkbc::FnEntry pkbc_fn_table[];
extern const size_t pkbc_fn_count;
extern const pkbc::Body pkbc_noop_body;
/* The SHA-256 (hex) of the native bodies' object, linked as a one-line unit; a row's `native` must equal it. */
extern "C" const char pkbc_native_sha256[];

#endif
