/* The behaviour check's layout check (test only): pk_bc_layout.cpp's loom.ppu-ctx/1 table against the lifter's
 * emitted ppu_context. Every named field's offset and size must equal offsetof and sizeof in the header, the padding
 * entries must fill exactly the header's gaps, and the entries must cover all 1,104 bytes once, in order. Every field's
 * class and kind must also be the one written here from the PPU ABI (independently of the gate's table: the flip
 * control builds its locations from that table, so it cannot catch a field put in the wrong class).
 * Prints "FAIL bcheck.layout <field> ..." per defect and "LAYOUT PASS fields=N bytes=1104" or "LAYOUT FAIL n". */
#include "ppu_recomp.h"

#include "pk_bc.h"

#include <cctype>
#include <cstddef>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

static_assert(sizeof(ppu_context) == 1104, "loom.ppu-ctx/1 is the 1,104-byte ppu_context");

struct Want {
    std::string name;
    size_t offset, size;
};

/* The 64-bit PowerPC ELF ABI's classes, written out here: preserved r1, r2, r13-r31, f14-f31, v20-v31, CR (its
 * fields 2-4, which the compare takes from the one cr field), LR and VRSAVE; results r3, r4, f1-f4 and v2; never
 * compared CIA, the reservation and the padding; everything else volatile. */
static pkbc::FieldClass abi_class(const std::string& n)
{
    using namespace pkbc;
    const char k = n[0];
    const bool reg = (k == 'r' || k == 'f' || k == 'v') && n.size() > 1 && std::isdigit((unsigned char)n[1]);
    if (reg) {
        const int i = std::atoi(n.c_str() + 1);
        if (k == 'r') return i == 1 || i == 2 || i >= 13 ? C_PRESERVED : i == 3 || i == 4 ? C_RESULT : C_VOLATILE;
        if (k == 'f') return i >= 14 ? C_PRESERVED : i >= 1 && i <= 4 ? C_RESULT : C_VOLATILE;
        return i >= 20 ? C_PRESERVED : i == 2 ? C_RESULT : C_VOLATILE;
    }
    if (n == "cr" || n == "lr" || n == "vrsave") return C_PRESERVED;
    if (n == "cia" || n.compare(0, 8, "reserve_") == 0 || n.compare(0, 3, "pad") == 0) return C_NEVER;
    return C_VOLATILE;
}

static pkbc::Kind abi_kind(const std::string& n)
{
    using namespace pkbc;
    if (n.size() > 1 && std::isdigit((unsigned char)n[1])) return n[0] == 'r' ? K_GPR : n[0] == 'f' ? K_FPR : K_VR;
    if (n == "cr") return K_CR;
    if (n == "lr" || n == "ctr" || n == "xer" || n == "vrsave") return K_SPR;
    if (n == "fpscr") return K_FPSCR;
    if (n == "vscr") return K_VSCR;
    return K_MISC;
}

int main()
{
    std::vector<Want> want;
    ppu_context c;
    for (int i = 0; i < 32; i++) want.push_back({"r" + std::to_string(i), offsetof(ppu_context, gpr) + i * sizeof c.gpr[0], sizeof c.gpr[0]});
    for (int i = 0; i < 32; i++) want.push_back({"f" + std::to_string(i), offsetof(ppu_context, fpr) + i * sizeof c.fpr[0], sizeof c.fpr[0]});
    for (int i = 0; i < 32; i++) want.push_back({"v" + std::to_string(i), offsetof(ppu_context, vr) + i * sizeof c.vr[0], sizeof c.vr[0]});
#define F(m) want.push_back({#m, offsetof(ppu_context, m), sizeof c.m})
    F(cr);
    F(lr);
    F(ctr);
    F(xer);
    F(fpscr);
    F(vscr);
    F(cia);
    F(thread_id);
    F(reserve_addr);
    F(reserve_value);
    F(reserve_valid);
    F(vrsave);
#undef F
    const pkbc::CtxLayout& L = pkbc::ppu_ctx_layout();
    int bad = 0;
    auto fail = [&](const std::string& what) {
        bad++;
        std::printf("FAIL bcheck.layout %s\n", what.c_str());
    };
    if (L.size != sizeof(ppu_context)) fail("size " + std::to_string(L.size) + " != sizeof(ppu_context) " + std::to_string(sizeof(ppu_context)));
    for (const Want& w : want) {
        const pkbc::CtxField* f = pkbc::ctx_field(w.name.c_str());
        if (!f) {
            fail(w.name + " missing from the table");
            continue;
        }
        if (f->offset != w.offset || f->size != w.size)
            fail(w.name + " table=" + std::to_string(f->offset) + "+" + std::to_string(f->size) + " header=" + std::to_string(w.offset) + "+" +
                 std::to_string(w.size));
    }
    /* every byte once, in table order; only the padding entries may be absent from the header's members */
    size_t at = 0;
    for (size_t i = 0; i < L.count; i++) {
        const pkbc::CtxField& f = L.fields[i];
        if (f.offset != at) fail(std::string(f.name) + " starts at " + std::to_string(f.offset) + ", the table so far ends at " + std::to_string(at));
        at = f.offset + f.size;
        bool member = false;
        for (const Want& w : want) member |= w.name == f.name;
        if (!member && std::strncmp(f.name, "pad", 3) != 0) fail(std::string(f.name) + " is no field of ppu_context");
        if (!member && f.cls != pkbc::C_NEVER) fail(std::string(f.name) + " is padding but compared");
        if (f.cls != abi_class(f.name)) fail(std::string(f.name) + " has class " + std::to_string(f.cls) + ", the ABI's is " + std::to_string(abi_class(f.name)));
        if (f.kind != abi_kind(f.name)) fail(std::string(f.name) + " has kind " + std::to_string(f.kind) + ", expected " + std::to_string(abi_kind(f.name)));
    }
    if (at != sizeof(ppu_context)) fail("the table ends at " + std::to_string(at));
    if (L.count != want.size() + 2) fail("the table has " + std::to_string(L.count) + " entries, the header " + std::to_string(want.size()) + " fields and 2 gaps");
    if (bad) {
        std::printf("LAYOUT FAIL %d\n", bad);
        return 1;
    }
    std::printf("LAYOUT PASS fields=%zu bytes=%zu\n", L.count, sizeof(ppu_context));
    return 0;
}
