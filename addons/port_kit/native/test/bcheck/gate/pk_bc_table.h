/* addons/port_kit/native/test/bcheck/gate/pk_bc_table.h  (developer-only)
 *
 * The compiled check table, loom.bcheck-rows/1 (bcheck_table.py is its only producer): one `row`, `tol` or `sig` line
 * each, space-separated key=value words. Anything else, an unknown key or a bad value is an error the gate prints as
 * "bcheck.table <what>". */
#ifndef PK_BC_TABLE_H
#define PK_BC_TABLE_H

#include "pk_bc.h"

#include <map>
#include <string>
#include <vector>

namespace pkbc {

struct Range {
    int ptr = 0;        /* GPR holding the pointer */
    int len_reg = -1;   /* GPR holding the length, or -1 */
    uint32_t len = 0;   /* the constant length when len_reg is -1 */
};
struct Sig {
    std::string key; /* sys:<n>, nid:0x%08X or fn:0x%08X */
    std::vector<int> args;
    std::vector<std::string> results;
    std::vector<Range> in, out;
    bool exhaustive = false;
    std::string kind; /* "-", "host" or "opaque" */
};
struct Tol {
    std::string where; /* an FPR name */
    bool f32 = false;
    uint32_t ulps = 0;
};
struct Row {
    uint32_t addr = 0;
    Class cls = Class::gameplay;
    Exit exit = Exit::abi;
    uint32_t slack = 4096;
    bool writeset_strict = false, fpscr_status = false, vscr_sat = false;
    std::string native;
    std::vector<std::string> returns, custom;
    std::vector<Tol> tol;
};
struct Table {
    std::vector<Row> rows;
    std::map<std::string, Sig> sigs;
    const Row* row(uint32_t addr) const;
    const Sig* sig(const std::string& key) const;
};

bool parse_table(const std::string& text, Table& t, std::string& err);
bool read_table(const std::string& path, Table& t, std::string& err);
const char* class_name(Class c);
const char* exit_name(Exit e);

} // namespace pkbc
#endif
