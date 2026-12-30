/* addons/port_kit/native/test/bcheck/gate/pk_bc_compare.h  (developer-only)
 *
 * The context fields a row's exit policy compares, by name (README, "The behaviour check (gate)": policies). The
 * compare itself, the flip locations and the run outcome are declared in pk_bc_run.h. */
#ifndef PK_BC_COMPARE_H
#define PK_BC_COMPARE_H

#include "pk_bc_run.h"

#include <string>
#include <vector>

namespace pkbc {

/* One compared field or bit field of the context: `mask` 0 compares the whole field, otherwise the bits of the
 * 32-bit field under the mask (CR fields, XER's SO/OV/CA/count, FPSCR and VSCR fields). */
struct Cmp {
    std::string name;
    uint32_t offset, size, mask;
    uint8_t kind;
};
/* The fields compared under the row's policy; `strict` forces the strict policy (a unit that ends pending). */
std::vector<Cmp> compared_fields(const Row& row, bool strict);

/* The frame-header slot of guest address ea, relative to the entry r1: "cr-save" 8(r1), "lr-save" 16(r1), "toc" 40(r1),
 * "param-save" 48(r1) to 112(r1); nullptr elsewhere. */
const char* frame_slot(uint32_t ea, uint32_t entry_r1);

} // namespace pkbc
#endif
