/* addons/port_kit/native/bcheck/pk_bc_layout.h  (developer-only)
 *
 * loom.ppu-ctx/1, the context layout table (pk_bc.h's CtxLayout), and the bit fields the compare names inside the
 * condition register, XER, FPSCR and VSCR. The offsets are written out by hand; test/bcheck/layout_check.cpp checks
 * every one against offsetof and sizeof in the lifter's emitted ppu_context. */
#ifndef PK_BC_LAYOUT_H
#define PK_BC_LAYOUT_H

#include "pk_bc.h"

namespace pkbc {

constexpr uint32_t kCtxSize = 1104;
constexpr const char* kCtxLayoutId = "loom.ppu-ctx/1";

/* CR field i (0..7) is bits (7 - i) * 4 .. +3 of the 32-bit CR, LT GT EQ SO from the top. */
inline uint32_t cr_mask(int i) { return 0xFu << (4 * (7 - i)); }
/* XER: SO, OV, CA and the byte count of the string instructions. */
constexpr uint32_t kXerSo = 0x80000000u, kXerOv = 0x40000000u, kXerCa = 0x20000000u, kXerCount = 0x7Fu;
/* FPSCR (PowerISA bit 0 is the top bit): the control fields RN (bits 30-31), NI (29) and the enables VE OE UE ZE XE
 * (24-28) are the low byte; everything above is status (FX FEX VX OX UX ZX XX, the VX* bits, FR FI FPRF). */
constexpr uint32_t kFpscrRn = 0x3u, kFpscrNi = 0x4u, kFpscrEnables = 0xF8u, kFpscrControl = 0xFFu;
constexpr uint32_t kFpscrStatus = 0xFFFFFF00u;
/* VSCR: NJ (bit 15) is control, SAT (bit 31) status. */
constexpr uint32_t kVscrNj = 0x00010000u, kVscrSat = 0x1u;

/* The preserved CR fields of the ABI. */
inline bool cr_preserved(int i) { return i >= 2 && i <= 4; }

} // namespace pkbc
#endif
