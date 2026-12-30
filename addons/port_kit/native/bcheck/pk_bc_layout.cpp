/* addons/port_kit/native/bcheck/pk_bc_layout.cpp  (developer-only)
 *
 * loom.ppu-ctx/1. Classes: preserved (r1, r2, r13-r31, f14-f31, v20-v31, LR, VRSAVE; and CR fields 2-4, which the
 * compare takes from the one cr field), result (r3, r4, f1-f4, v2), volatile, and never compared (CIA, the reservation
 * fields, the struct's padding). */
#include "pk_bc_layout.h"

#include <cstring>

namespace pkbc {

namespace {
const CtxField kFields[] = {
    {"r0", 0, 8, K_GPR, C_VOLATILE},
    {"r1", 8, 8, K_GPR, C_PRESERVED},
    {"r2", 16, 8, K_GPR, C_PRESERVED},
    {"r3", 24, 8, K_GPR, C_RESULT},
    {"r4", 32, 8, K_GPR, C_RESULT},
    {"r5", 40, 8, K_GPR, C_VOLATILE},
    {"r6", 48, 8, K_GPR, C_VOLATILE},
    {"r7", 56, 8, K_GPR, C_VOLATILE},
    {"r8", 64, 8, K_GPR, C_VOLATILE},
    {"r9", 72, 8, K_GPR, C_VOLATILE},
    {"r10", 80, 8, K_GPR, C_VOLATILE},
    {"r11", 88, 8, K_GPR, C_VOLATILE},
    {"r12", 96, 8, K_GPR, C_VOLATILE},
    {"r13", 104, 8, K_GPR, C_PRESERVED},
    {"r14", 112, 8, K_GPR, C_PRESERVED},
    {"r15", 120, 8, K_GPR, C_PRESERVED},
    {"r16", 128, 8, K_GPR, C_PRESERVED},
    {"r17", 136, 8, K_GPR, C_PRESERVED},
    {"r18", 144, 8, K_GPR, C_PRESERVED},
    {"r19", 152, 8, K_GPR, C_PRESERVED},
    {"r20", 160, 8, K_GPR, C_PRESERVED},
    {"r21", 168, 8, K_GPR, C_PRESERVED},
    {"r22", 176, 8, K_GPR, C_PRESERVED},
    {"r23", 184, 8, K_GPR, C_PRESERVED},
    {"r24", 192, 8, K_GPR, C_PRESERVED},
    {"r25", 200, 8, K_GPR, C_PRESERVED},
    {"r26", 208, 8, K_GPR, C_PRESERVED},
    {"r27", 216, 8, K_GPR, C_PRESERVED},
    {"r28", 224, 8, K_GPR, C_PRESERVED},
    {"r29", 232, 8, K_GPR, C_PRESERVED},
    {"r30", 240, 8, K_GPR, C_PRESERVED},
    {"r31", 248, 8, K_GPR, C_PRESERVED},
    {"f0", 256, 8, K_FPR, C_VOLATILE},
    {"f1", 264, 8, K_FPR, C_RESULT},
    {"f2", 272, 8, K_FPR, C_RESULT},
    {"f3", 280, 8, K_FPR, C_RESULT},
    {"f4", 288, 8, K_FPR, C_RESULT},
    {"f5", 296, 8, K_FPR, C_VOLATILE},
    {"f6", 304, 8, K_FPR, C_VOLATILE},
    {"f7", 312, 8, K_FPR, C_VOLATILE},
    {"f8", 320, 8, K_FPR, C_VOLATILE},
    {"f9", 328, 8, K_FPR, C_VOLATILE},
    {"f10", 336, 8, K_FPR, C_VOLATILE},
    {"f11", 344, 8, K_FPR, C_VOLATILE},
    {"f12", 352, 8, K_FPR, C_VOLATILE},
    {"f13", 360, 8, K_FPR, C_VOLATILE},
    {"f14", 368, 8, K_FPR, C_PRESERVED},
    {"f15", 376, 8, K_FPR, C_PRESERVED},
    {"f16", 384, 8, K_FPR, C_PRESERVED},
    {"f17", 392, 8, K_FPR, C_PRESERVED},
    {"f18", 400, 8, K_FPR, C_PRESERVED},
    {"f19", 408, 8, K_FPR, C_PRESERVED},
    {"f20", 416, 8, K_FPR, C_PRESERVED},
    {"f21", 424, 8, K_FPR, C_PRESERVED},
    {"f22", 432, 8, K_FPR, C_PRESERVED},
    {"f23", 440, 8, K_FPR, C_PRESERVED},
    {"f24", 448, 8, K_FPR, C_PRESERVED},
    {"f25", 456, 8, K_FPR, C_PRESERVED},
    {"f26", 464, 8, K_FPR, C_PRESERVED},
    {"f27", 472, 8, K_FPR, C_PRESERVED},
    {"f28", 480, 8, K_FPR, C_PRESERVED},
    {"f29", 488, 8, K_FPR, C_PRESERVED},
    {"f30", 496, 8, K_FPR, C_PRESERVED},
    {"f31", 504, 8, K_FPR, C_PRESERVED},
    {"v0", 512, 16, K_VR, C_VOLATILE},
    {"v1", 528, 16, K_VR, C_VOLATILE},
    {"v2", 544, 16, K_VR, C_RESULT},
    {"v3", 560, 16, K_VR, C_VOLATILE},
    {"v4", 576, 16, K_VR, C_VOLATILE},
    {"v5", 592, 16, K_VR, C_VOLATILE},
    {"v6", 608, 16, K_VR, C_VOLATILE},
    {"v7", 624, 16, K_VR, C_VOLATILE},
    {"v8", 640, 16, K_VR, C_VOLATILE},
    {"v9", 656, 16, K_VR, C_VOLATILE},
    {"v10", 672, 16, K_VR, C_VOLATILE},
    {"v11", 688, 16, K_VR, C_VOLATILE},
    {"v12", 704, 16, K_VR, C_VOLATILE},
    {"v13", 720, 16, K_VR, C_VOLATILE},
    {"v14", 736, 16, K_VR, C_VOLATILE},
    {"v15", 752, 16, K_VR, C_VOLATILE},
    {"v16", 768, 16, K_VR, C_VOLATILE},
    {"v17", 784, 16, K_VR, C_VOLATILE},
    {"v18", 800, 16, K_VR, C_VOLATILE},
    {"v19", 816, 16, K_VR, C_VOLATILE},
    {"v20", 832, 16, K_VR, C_PRESERVED},
    {"v21", 848, 16, K_VR, C_PRESERVED},
    {"v22", 864, 16, K_VR, C_PRESERVED},
    {"v23", 880, 16, K_VR, C_PRESERVED},
    {"v24", 896, 16, K_VR, C_PRESERVED},
    {"v25", 912, 16, K_VR, C_PRESERVED},
    {"v26", 928, 16, K_VR, C_PRESERVED},
    {"v27", 944, 16, K_VR, C_PRESERVED},
    {"v28", 960, 16, K_VR, C_PRESERVED},
    {"v29", 976, 16, K_VR, C_PRESERVED},
    {"v30", 992, 16, K_VR, C_PRESERVED},
    {"v31", 1008, 16, K_VR, C_PRESERVED},
    {"cr", 1024, 4, K_CR, C_PRESERVED},
    {"pad0", 1028, 4, K_MISC, C_NEVER},
    {"lr", 1032, 8, K_SPR, C_PRESERVED},
    {"ctr", 1040, 8, K_SPR, C_VOLATILE},
    {"xer", 1048, 4, K_SPR, C_VOLATILE},
    {"fpscr", 1052, 4, K_FPSCR, C_VOLATILE},
    {"vscr", 1056, 4, K_VSCR, C_VOLATILE},
    {"pad1", 1060, 4, K_MISC, C_NEVER},
    {"cia", 1064, 8, K_MISC, C_NEVER},
    {"thread_id", 1072, 8, K_MISC, C_VOLATILE},
    {"reserve_addr", 1080, 8, K_MISC, C_NEVER},
    {"reserve_value", 1088, 8, K_MISC, C_NEVER},
    {"reserve_valid", 1096, 4, K_MISC, C_NEVER},
    {"vrsave", 1100, 4, K_SPR, C_PRESERVED},
};
} // namespace

const CtxLayout& ppu_ctx_layout()
{
    static const CtxLayout l = {kCtxLayoutId, kCtxSize, kFields, sizeof kFields / sizeof kFields[0]};
    return l;
}

const CtxField* ctx_field(const char* name)
{
    for (const CtxField& f : kFields)
        if (!std::strcmp(f.name, name)) return &f;
    return nullptr;
}

} // namespace pkbc
