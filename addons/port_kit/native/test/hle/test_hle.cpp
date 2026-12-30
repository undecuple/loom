// The NID dispatch table and the service registry (hle/pk_hle_registry.*) on synthetic modules and services: static
// registration, refusals (duplicates, another ABI version, bad descriptors, after the freeze), dispatch, the typed
// misses and the first one kept for the boot report, service lookups, a listing that does not depend on the order of
// registration, and dispatch from several threads. Prints "PASS name" / "FAIL name: what" per check and
// "HLE checks=N fails=M"; exit 0 only when every check passes.
//   test_hle OUTDIR   also writes OUTDIR/registry_full.json, OUTDIR/registry_complete.json and OUTDIR/fatal.txt for
//                     run_test.sh to read with lift/imports/import_status.py.
#include <atomic>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

#include <sys/stat.h>
#include <unistd.h>

#include "pk_hle_registry.h"

struct pk_guest_ctx {
    uint64_t gpr[32];
};

static int g_checks = 0, g_fails = 0;
static void check(const char* test, bool ok, const std::string& what)
{
    g_checks++;
    if (ok)
        std::printf("PASS %s: %s\n", test, what.c_str());
    else {
        g_fails++;
        std::printf("FAIL %s: %s\n", test, what.c_str());
    }
}
#define CHECK(test, cond) check(test, (cond), #cond)

// ---------------------------------------------------------------------------------------------- handlers and rows
static std::atomic<int> g_runs{0};
static void h_sum(pk_guest_ctx* c) { g_runs++; c->gpr[3] = c->gpr[3] + c->gpr[4]; }
static void h_neg(pk_guest_ctx* c) { g_runs++; c->gpr[3] = (uint64_t)(-(int64_t)c->gpr[3]); }
static void h_open(pk_guest_ctx* c) { g_runs++; c->gpr[3] = 0; }
static void h_fixed(pk_guest_ctx* c) { g_runs++; c->gpr[3] = 7; }
static void h_read(pk_guest_ctx* c) { g_runs++; c->gpr[3] = 1; }
static void h_ping(pk_guest_ctx* c) { g_runs++; c->gpr[3] = 2; }
static void h_poll(pk_guest_ctx* c) { g_runs++; c->gpr[3] = 3; }

// Rows deliberately out of NID order.
static const pk_nid_row k_demo_rows[] = {
    {0x00000005, "demo.Fixed", h_fixed, nullptr, PK_NID_F_STUB},
    {0x00000001, "demo.Sum", h_sum, "demo.math", 0},
    {0x00000004, "demo.Todo", nullptr, nullptr, 0},
    {0x00000002, "demo.Neg", h_neg, "demo.math", 0},
    {0x00000003, "demo.Open", h_open, "demo.fs", 0}, // demo.fs is never registered
};
static const pk_nid_row k_other_rows[] = {
    {0x00000020, "other.Poll", h_poll, "demo.pad", 0},
    {0x00000010, "other.Read", h_read, "other.io", 0},
    {0x00000011, "other.Ping", h_ping, nullptr, 0},
};
static const pk_nid_module k_demo = {PK_HLE_ABI_VERSION, "demo", k_demo_rows, 5};
static const pk_nid_module k_other = {PK_HLE_ABI_VERSION, "other", k_other_rows, 3};

struct MathOps {
    int (*add)(int, int);
};
static int ops_add(int a, int b) { return a + b; }
static const MathOps k_math_ops = {ops_add};
static const pk_service_desc k_math = {PK_HLE_ABI_VERSION, "demo.math", 1, PK_SERVICE_NATIVE, &k_math_ops,
                                       (uint32_t)sizeof k_math_ops};
static const pk_service_desc k_pad = {PK_HLE_ABI_VERSION, "demo.pad", 2, PK_SERVICE_STUB, nullptr, 0};
static const pk_service_desc k_io = {PK_HLE_ABI_VERSION, "other.io", 1, PK_SERVICE_UNIMPLEMENTED, nullptr, 0};

// Registered at static initialisation, before main.
static const pk_nid_row k_boot_rows[] = {{0x00000100, "boot.Init", h_ping, "boot.svc", 0}};
PK_NID_MODULE(boot, "boot", k_boot_rows);
static const pk_service_desc k_boot_svc = {PK_HLE_ABI_VERSION, "boot.svc", 1, PK_SERVICE_NATIVE, nullptr, 0};
PK_HLE_SERVICE(boot, k_boot_svc);

static char g_err[512];

static bool reg_all_a()
{
    return pk_nid_register_module(&k_demo, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_nid_register_module(&k_other, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(&k_math, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(&k_pad, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(&k_io, g_err, sizeof g_err) == PK_HLE_OK;
}
static bool reg_all_b() // the same, in another order
{
    return pk_service_register(&k_io, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(&k_pad, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_nid_register_module(&k_other, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_service_register(&k_math, g_err, sizeof g_err) == PK_HLE_OK &&
           pk_nid_register_module(&k_demo, g_err, sizeof g_err) == PK_HLE_OK;
}
static bool has(const char* text, const char* part) { return std::strstr(text, part) != nullptr; }
static std::string json(const char* title)
{
    std::string o(pk_hle_registry_json(title, nullptr, 0), '\0');
    char* buf = new char[o.size() + 1];
    pk_hle_registry_json(title, buf, o.size() + 1);
    o.assign(buf);
    delete[] buf;
    return o;
}

// Written by hand from the rows above: services by name, rows by NID, each row's status from its handler, its flags
// and its service.
static const char k_golden[] =
    "{\"schema\": \"loom.import-registry/1\", \"title\": \"demo\", \"abi\": 1, \"frozen\": true,\n"
    " \"services\": [\n"
    "  {\"name\": \"demo.math\", \"version\": 1, \"state\": \"native\"},\n"
    "  {\"name\": \"demo.pad\", \"version\": 2, \"state\": \"reviewed-stub\"},\n"
    "  {\"name\": \"other.io\", \"version\": 1, \"state\": \"unimplemented\"}\n"
    " ],\n"
    " \"imports\": [\n"
    "  {\"nid\": \"0x00000001\", \"module\": \"demo\", \"name\": \"demo.Sum\", \"service\": \"demo.math\", \"status\": \"native\"},\n"
    "  {\"nid\": \"0x00000002\", \"module\": \"demo\", \"name\": \"demo.Neg\", \"service\": \"demo.math\", \"status\": \"native\"},\n"
    "  {\"nid\": \"0x00000003\", \"module\": \"demo\", \"name\": \"demo.Open\", \"service\": \"demo.fs\", \"status\": \"service-missing\"},\n"
    "  {\"nid\": \"0x00000004\", \"module\": \"demo\", \"name\": \"demo.Todo\", \"service\": null, \"status\": \"unimplemented\"},\n"
    "  {\"nid\": \"0x00000005\", \"module\": \"demo\", \"name\": \"demo.Fixed\", \"service\": null, \"status\": \"reviewed-stub\"},\n"
    "  {\"nid\": \"0x00000010\", \"module\": \"other\", \"name\": \"other.Read\", \"service\": \"other.io\", \"status\": \"unimplemented\"},\n"
    "  {\"nid\": \"0x00000011\", \"module\": \"other\", \"name\": \"other.Ping\", \"service\": null, \"status\": \"native\"},\n"
    "  {\"nid\": \"0x00000020\", \"module\": \"other\", \"name\": \"other.Poll\", \"service\": \"demo.pad\", \"status\": \"reviewed-stub\"}\n"
    " ],\n"
    " \"syscalls\": []}\n";

// ---------------------------------------------------------------------------------------------- tests
static void t_static_registration()
{
    const char* T = "static_registration";
    pk_nid_entry e{};
    CHECK(T, pk_nid_lookup(0x00000100, &e) == PK_HLE_OK && e.row && std::strcmp(e.row->name, "boot.Init") == 0 &&
                 e.module && std::strcmp(e.module->name, "boot") == 0);
    CHECK(T, pk_service_find("boot.svc") == &k_boot_svc);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_nid_lookup(0x00000100, &e) == PK_HLE_OK && e.service == &k_boot_svc);
    pk_hle_reset_for_tests();
}

static void t_dup_same_module()
{
    const char* T = "duplicate_refused_same_module";
    pk_hle_reset_for_tests();
    static const pk_nid_row rows[] = {{0x00000001, "dup.A", h_sum, nullptr, 0},
                                      {0x00000002, "dup.B", h_sum, nullptr, 0},
                                      {0x00000001, "dup.C", h_neg, nullptr, 0}};
    static const pk_nid_module m = {PK_HLE_ABI_VERSION, "dup", rows, 3};
    CHECK(T, pk_nid_register_module(&m, g_err, sizeof g_err) == PK_HLE_DUP);
    CHECK(T, has(g_err, "0x00000001") && has(g_err, "dup.A (module dup)") && has(g_err, "dup.C (module dup)"));
    CHECK(T, pk_nid_count() == 0); // a refused module registers none of its rows
    char fz[512];
    CHECK(T, pk_hle_freeze(fz, sizeof fz) == PK_HLE_DUP && std::strcmp(fz, g_err) == 0 && !pk_hle_frozen());
    pk_guest_ctx c{};
    CHECK(T, pk_hle_call(0x00000001, &c) == PK_HLE_NOT_FROZEN);
}

static void t_dup_across_modules()
{
    const char* T = "duplicate_refused_across_modules";
    pk_hle_reset_for_tests();
    static const pk_nid_row rows[] = {{0x00000030, "clash.New", h_sum, nullptr, 0},
                                      {0x00000002, "clash.Neg", h_neg, nullptr, 0}};
    static const pk_nid_module m = {PK_HLE_ABI_VERSION, "clash", rows, 2};
    CHECK(T, pk_nid_register_module(&k_demo, g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_nid_register_module(&m, g_err, sizeof g_err) == PK_HLE_DUP);
    CHECK(T, has(g_err, "0x00000002") && has(g_err, "demo.Neg (module demo)") && has(g_err, "clash.Neg (module clash)"));
    CHECK(T, pk_nid_count() == 5 && pk_nid_lookup(0x00000030, nullptr) == PK_HLE_UNKNOWN_NID);
    pk_nid_entry e{};
    CHECK(T, pk_nid_lookup(0x00000002, &e) == PK_HLE_UNIMPLEMENTED && e.row && e.row->fn == h_neg && e.module == &k_demo &&
                 e.why == PK_HLE_MISS_SERVICE_MISSING);
    CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_DUP && !pk_hle_frozen());
}

static void t_dup_service()
{
    const char* T = "duplicate_refused_service";
    pk_hle_reset_for_tests();
    static const pk_service_desc again = {PK_HLE_ABI_VERSION, "demo.math", 3, PK_SERVICE_NATIVE, nullptr, 0};
    CHECK(T, pk_service_register(&k_math, g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_service_register(&again, g_err, sizeof g_err) == PK_HLE_DUP);
    CHECK(T, has(g_err, "demo.math") && has(g_err, "versions 1 and 3"));
    CHECK(T, pk_service_find("demo.math") == &k_math && pk_service_count() == 1);
    CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_DUP);
}

static void t_abi()
{
    const char* T = "abi_mismatch_refused";
    for (uint32_t abi : {0u, PK_HLE_ABI_VERSION + 1}) {
        pk_hle_reset_for_tests();
        const pk_nid_module m = {abi, "future", k_demo_rows, 5};
        CHECK(T, pk_nid_register_module(&m, g_err, sizeof g_err) == PK_HLE_ABI);
        CHECK(T, has(g_err, "module future") && has(g_err, ("ABI version " + std::to_string(abi)).c_str()));
        CHECK(T, pk_nid_count() == 0);
        CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_ABI);
        pk_hle_reset_for_tests();
        const pk_service_desc d = {abi, "future.svc", 1, PK_SERVICE_NATIVE, nullptr, 0};
        CHECK(T, pk_service_register(&d, g_err, sizeof g_err) == PK_HLE_ABI);
        CHECK(T, has(g_err, "service future.svc") && pk_service_find("future.svc") == nullptr);
        CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_ABI);
    }
}

static void t_bad()
{
    const char* T = "bad_descriptors_refused";
    pk_hle_reset_for_tests();
    static const pk_nid_row no_name[] = {{0x00000001, nullptr, h_sum, nullptr, 0}};
    static const pk_nid_row empty_svc[] = {{0x00000001, "x.A", h_sum, "", 0}};
    static const pk_nid_row bad_flag[] = {{0x00000001, "x.A", h_sum, nullptr, 0x80}};
    const pk_nid_module mods[] = {{PK_HLE_ABI_VERSION, nullptr, k_demo_rows, 5}, {PK_HLE_ABI_VERSION, "", k_demo_rows, 5},
                                  {PK_HLE_ABI_VERSION, "x", nullptr, 1},        {PK_HLE_ABI_VERSION, "x", no_name, 1},
                                  {PK_HLE_ABI_VERSION, "x", empty_svc, 1},      {PK_HLE_ABI_VERSION, "x", bad_flag, 1}};
    CHECK(T, pk_nid_register_module(nullptr, g_err, sizeof g_err) == PK_HLE_BAD);
    for (const pk_nid_module& m : mods) CHECK(T, pk_nid_register_module(&m, g_err, sizeof g_err) == PK_HLE_BAD);
    const pk_service_desc svcs[] = {{PK_HLE_ABI_VERSION, nullptr, 1, PK_SERVICE_NATIVE, nullptr, 0},
                                    {PK_HLE_ABI_VERSION, "s", 1, 0, nullptr, 0},
                                    {PK_HLE_ABI_VERSION, "s", 1, 4, nullptr, 0},
                                    {PK_HLE_ABI_VERSION, "s", 1, PK_SERVICE_NATIVE, &k_math_ops, 0},
                                    {PK_HLE_ABI_VERSION, "s", 1, PK_SERVICE_NATIVE, nullptr, 8}};
    CHECK(T, pk_service_register(nullptr, g_err, sizeof g_err) == PK_HLE_BAD);
    for (const pk_service_desc& d : svcs) CHECK(T, pk_service_register(&d, g_err, sizeof g_err) == PK_HLE_BAD);
    // An empty module is fine.
    pk_hle_reset_for_tests();
    const pk_nid_module empty = {PK_HLE_ABI_VERSION, "empty", nullptr, 0};
    CHECK(T, pk_nid_register_module(&empty, g_err, sizeof g_err) == PK_HLE_OK && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
}

static void t_frozen()
{
    const char* T = "registration_after_freeze_refused";
    pk_hle_reset_for_tests();
    CHECK(T, pk_nid_register_module(&k_demo, g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK && pk_hle_frozen());
    CHECK(T, pk_nid_register_module(&k_other, g_err, sizeof g_err) == PK_HLE_FROZEN && has(g_err, "module other"));
    CHECK(T, pk_service_register(&k_math, g_err, sizeof g_err) == PK_HLE_FROZEN && has(g_err, "service demo.math"));
    char fz[512];
    CHECK(T, pk_nid_count() == 5 && pk_service_count() == 0);
    CHECK(T, pk_hle_freeze(fz, sizeof fz) == PK_HLE_FROZEN && has(fz, "module other: registration after the freeze") &&
                 pk_hle_frozen());
    pk_guest_ctx c{};
    c.gpr[3] = 5;
    CHECK(T, pk_hle_call(0x00000002, &c) == PK_HLE_UNIMPLEMENTED && pk_hle_call(0x00000005, &c) == PK_HLE_OK && c.gpr[3] == 7);
}

static void t_dispatch()
{
    const char* T = "dispatch_runs_handler";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a());
    pk_guest_ctx c{};
    c.gpr[3] = 2;
    c.gpr[4] = 40;
    CHECK(T, pk_hle_call(0x00000001, &c) == PK_HLE_NOT_FROZEN && c.gpr[3] == 2);
    CHECK(T, pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    CHECK(T, pk_hle_call(0x00000001, &c) == PK_HLE_OK && c.gpr[3] == 42);
    CHECK(T, pk_hle_call(0x00000005, &c) == PK_HLE_OK && c.gpr[3] == 7);   // a reviewed stub row runs
    CHECK(T, pk_hle_call(0x00000020, &c) == PK_HLE_OK && c.gpr[3] == 3);   // a row of a stub service runs
    CHECK(T, pk_hle_call(0x00000011, &c) == PK_HLE_OK && c.gpr[3] == 2);   // a row without a service runs
    CHECK(T, pk_hle_first_miss(nullptr) == 0);
}

static void t_unknown_nid()
{
    const char* T = "unknown_nid_typed_error";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    pk_guest_ctx c{}, before{};
    for (int i = 0; i < 32; i++) c.gpr[i] = before.gpr[i] = 0x1111u * (uint64_t)i;
    const int runs = g_runs;
    const int r = pk_hle_call(0x00000009, &c);
    CHECK(T, r == PK_HLE_UNKNOWN_NID);
    CHECK(T, std::memcmp(&c, &before, sizeof c) == 0 && g_runs == runs); // nothing ran, no result written
    CHECK(T, pk_nid_lookup(0x00000009, nullptr) == PK_HLE_UNKNOWN_NID);
    CHECK(T, std::strcmp(pk_hle_status_name(r), "unknown-nid") == 0);
    CHECK(T, pk_hle_fatal_kind(r) && std::strcmp(pk_hle_fatal_kind(r), "import-unresolved") == 0);
    CHECK(T, pk_hle_fatal_kind(PK_HLE_OK) == nullptr && pk_hle_fatal_kind(PK_HLE_DUP) == nullptr);
    pk_hle_miss m{};
    CHECK(T, pk_hle_first_miss(&m) == 1 && m.status == PK_HLE_UNKNOWN_NID && m.why == PK_HLE_MISS_NO_ROW &&
                 m.nid == 0x00000009 && !m.name && !m.module && m.count == 1);
    char text[256];
    pk_hle_miss_text(&m, text, sizeof text);
    CHECK(T, std::strcmp(text, "NID 0x00000009 has no row") == 0);
}

static void t_unimplemented()
{
    const char* T = "unimplemented_names_service";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    pk_guest_ctx c{}, before{};
    c.gpr[3] = before.gpr[3] = 0x55;
    const int runs = g_runs;
    CHECK(T, pk_hle_call(0x00000003, &c) == PK_HLE_UNIMPLEMENTED); // service not registered
    CHECK(T, pk_hle_call(0x00000004, &c) == PK_HLE_UNIMPLEMENTED); // no handler
    CHECK(T, pk_hle_call(0x00000010, &c) == PK_HLE_UNIMPLEMENTED); // service unimplemented
    CHECK(T, pk_hle_call(0x00000009, &c) == PK_HLE_UNKNOWN_NID);
    CHECK(T, std::memcmp(&c, &before, sizeof c) == 0 && g_runs == runs);
    CHECK(T, pk_hle_fatal_kind(PK_HLE_UNIMPLEMENTED) && std::strcmp(pk_hle_fatal_kind(PK_HLE_UNIMPLEMENTED), "import-unresolved") == 0);
    pk_hle_miss m{};
    char text[256];
    CHECK(T, pk_hle_first_miss(&m) == 1 && m.status == PK_HLE_UNIMPLEMENTED && m.why == PK_HLE_MISS_SERVICE_MISSING &&
                 m.nid == 0x00000003 && m.count == 4 && m.service && std::strcmp(m.service, "demo.fs") == 0);
    pk_hle_miss_text(&m, text, sizeof text);
    CHECK(T, std::strcmp(text, "NID 0x00000003 demo.Open (module demo): service demo.fs is not registered") == 0);
    pk_hle_miss other = {PK_HLE_UNIMPLEMENTED, PK_HLE_MISS_NO_HANDLER, 0x00000004, "demo.Todo", "demo", nullptr, 1};
    pk_hle_miss_text(&other, text, sizeof text);
    CHECK(T, std::strcmp(text, "NID 0x00000004 demo.Todo (module demo): the row has no handler") == 0);
    other = {PK_HLE_UNIMPLEMENTED, PK_HLE_MISS_SERVICE_UNIMPLEMENTED, 0x00000010, "other.Read", "other", "other.io", 1};
    pk_hle_miss_text(&other, text, sizeof text);
    CHECK(T, std::strcmp(text, "NID 0x00000010 other.Read (module other): service other.io is unimplemented") == 0);
    // The first miss in time is kept, whatever kind comes after.
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_b() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    CHECK(T, pk_hle_call(0x00000010, &c) == PK_HLE_UNIMPLEMENTED && pk_hle_call(0x00000009, &c) == PK_HLE_UNKNOWN_NID);
    CHECK(T, pk_hle_first_miss(&m) == 1 && m.nid == 0x00000010 && m.why == PK_HLE_MISS_SERVICE_UNIMPLEMENTED && m.count == 2);
}

static void t_services()
{
    const char* T = "service_lookup";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(g_err, sizeof g_err) == PK_HLE_OK);
    static const int sentinel = 0;
    const void* ops = &sentinel;
    CHECK(T, pk_service_ops("demo.math", 1, sizeof(MathOps), &ops) == PK_HLE_OK && ops == &k_math_ops &&
                 ((const MathOps*)ops)->add(2, 3) == 5);
    CHECK(T, pk_service_ops("demo.math", 2, sizeof(MathOps), &ops) == PK_HLE_VERSION && ops == nullptr);
    CHECK(T, pk_service_ops("demo.math", 1, sizeof(MathOps) + 8, &ops) == PK_HLE_VERSION && ops == nullptr);
    CHECK(T, pk_service_ops("demo.fs", 1, 0, &ops) == PK_HLE_UNKNOWN_SERVICE && pk_service_find("demo.fs") == nullptr);
    CHECK(T, pk_service_ops("other.io", 1, 0, &ops) == PK_HLE_UNIMPLEMENTED);
    CHECK(T, pk_service_ops("demo.pad", 2, 0, &ops) == PK_HLE_OK && ops == nullptr);
    pk_nid_entry e{};
    CHECK(T, pk_nid_lookup(0x00000002, &e) == PK_HLE_OK && e.service == &k_math);
    CHECK(T, pk_nid_lookup(0x00000003, &e) == PK_HLE_UNIMPLEMENTED && e.service == nullptr);
    CHECK(T, pk_service_count() == 3 && pk_service_at(0) == &k_math && pk_service_at(1) == &k_pad &&
                 pk_service_at(2) == &k_io && pk_service_at(3) == nullptr);
    CHECK(T, std::strcmp(pk_hle_status_name(PK_HLE_VERSION), "version") == 0 && std::strcmp(pk_hle_status_name(99), "?") == 0);
}

static void t_listing(const char* outdir)
{
    const char* T = "listing_stable";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a());
    std::string open_a = json("demo");
    CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    const std::string a = json("demo");
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_b());
    const std::string open_b = json("demo");
    CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    const std::string b = json("demo");
    CHECK(T, a == b && open_a == open_b);
    CHECK(T, a == k_golden);
    if (a != k_golden) std::printf("got:\n%s", a.c_str());
    const size_t at = open_a.find("\"frozen\": false");
    CHECK(T, at != std::string::npos && open_a.replace(at, 15, "\"frozen\": true") == a);
    // Entries in NID order.
    bool ordered = pk_nid_count() == 8;
    pk_nid_entry prev{}, e{};
    for (size_t i = 0; i < pk_nid_count(); i++) {
        ordered = ordered && pk_nid_at(i, &e) == PK_HLE_OK && (i == 0 || prev.row->nid < e.row->nid);
        prev = e;
    }
    CHECK(T, ordered && pk_nid_at(8, &e) == PK_HLE_BAD);
    // snprintf-style: a short buffer is cut and terminated, the full length returned.
    char small[16];
    CHECK(T, pk_hle_registry_json("demo", small, sizeof small) == a.size() && std::strlen(small) == 15 &&
                 a.compare(0, 15, small) == 0);
    CHECK(T, json(nullptr).find("\"title\": null") != std::string::npos);
    if (outdir) {
        CHECK(T, pk_hle_write_registry("demo", (std::string(outdir) + "/registry_full.json").c_str()) == 0);
        CHECK(T, pk_hle_write_registry("demo", (std::string(outdir) + "/registry_full.json").c_str()) == 0); // replaces
        // One boot's fatal line per kind of miss, for import_status to parse (run_test.sh).
        static const struct {
            uint32_t nid;
            const char* file;
        } kinds[] = {{0x00000009, "fatal_no_row.txt"},
                     {0x00000004, "fatal_no_handler.txt"},
                     {0x00000003, "fatal_service_missing.txt"},
                     {0x00000010, "fatal_service_unimplemented.txt"}};
        for (const auto& k : kinds) {
            pk_hle_reset_for_tests();
            CHECK(T, reg_all_a() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
            pk_guest_ctx c{};
            const int r = pk_hle_call(k.nid, &c);
            pk_hle_miss m{};
            char text[256];
            CHECK(T, r != PK_HLE_OK && pk_hle_first_miss(&m) == 1 && m.nid == k.nid);
            pk_hle_miss_text(&m, text, sizeof text);
            FILE* f = std::fopen((std::string(outdir) + "/" + k.file).c_str(), "w");
            CHECK(T, f != nullptr);
            if (f) {
                std::fprintf(f, "[demo] boot\n[demo] FATAL %s on guest thread 'main': %s\n", pk_hle_fatal_kind(r), text);
                std::fclose(f);
            }
        }
        // A registry with native and reviewed-stub rows only.
        pk_hle_reset_for_tests();
        static const pk_nid_row ok_rows[] = {{0x00000001, "ok.Sum", h_sum, "demo.math", 0},
                                             {0x00000005, "ok.Fixed", h_fixed, nullptr, PK_NID_F_STUB}};
        static const pk_nid_module ok = {PK_HLE_ABI_VERSION, "ok", ok_rows, 2};
        CHECK(T, pk_nid_register_module(&ok, nullptr, 0) == PK_HLE_OK && pk_service_register(&k_math, nullptr, 0) == PK_HLE_OK &&
                     pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
        CHECK(T, pk_hle_write_registry("demo", (std::string(outdir) + "/registry_complete.json").c_str()) == 0);
    }
    CHECK(T, pk_hle_write_registry("demo", "") == -1);
}

static void t_threads()
{
    const char* T = "dispatch_from_threads";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    std::atomic<int> bad{0};
    std::vector<std::thread> th;
    for (int t = 0; t < 4; t++)
        th.emplace_back([t, &bad] {
            for (int i = 0; i < 5000; i++) {
                pk_guest_ctx c{};
                c.gpr[3] = (uint64_t)i;
                c.gpr[4] = (uint64_t)t;
                if (pk_hle_call(0x00000001, &c) != PK_HLE_OK || c.gpr[3] != (uint64_t)(i + t)) bad++;
                if (i % 100 == 0 && pk_hle_call(0x00000004, &c) != PK_HLE_UNIMPLEMENTED) bad++;
            }
        });
    for (auto& x : th) x.join();
    pk_hle_miss m{};
    CHECK(T, bad == 0);
    CHECK(T, pk_hle_first_miss(&m) == 1 && m.nid == 0x00000004 && m.count == 4 * 50);
}

static void t_lookup_typed()
{
    const char* T = "lookup_typed";
    for (int frozen = 0; frozen < 2; frozen++) { // the same answers before and after the freeze
        pk_hle_reset_for_tests();
        CHECK(T, reg_all_a());
        if (frozen) CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
        pk_nid_entry e{};
        CHECK(T, pk_nid_lookup(0x00000001, &e) == PK_HLE_OK && e.why == 0 && e.service == &k_math);
        CHECK(T, pk_nid_lookup(0x00000005, &e) == PK_HLE_OK && e.why == 0 && e.service == nullptr);
        CHECK(T, pk_nid_lookup(0x00000020, &e) == PK_HLE_OK && e.why == 0 && e.service == &k_pad);
        CHECK(T, pk_nid_lookup(0x00000003, &e) == PK_HLE_UNIMPLEMENTED && e.why == PK_HLE_MISS_SERVICE_MISSING &&
                     e.row && std::strcmp(e.row->name, "demo.Open") == 0);
        CHECK(T, pk_nid_lookup(0x00000004, &e) == PK_HLE_UNIMPLEMENTED && e.why == PK_HLE_MISS_NO_HANDLER);
        CHECK(T, pk_nid_lookup(0x00000010, &e) == PK_HLE_UNIMPLEMENTED && e.why == PK_HLE_MISS_SERVICE_UNIMPLEMENTED &&
                     e.service == &k_io);
        CHECK(T, pk_nid_lookup(0x00000009, &e) == PK_HLE_UNKNOWN_NID);
        CHECK(T, pk_nid_at(2, &e) == PK_HLE_OK && e.row->nid == 0x00000003 && e.why == PK_HLE_MISS_SERVICE_MISSING);
    }
}

static void t_call_ex()
{
    const char* T = "call_ex_own_miss";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    pk_guest_ctx c{};
    pk_hle_miss a{}, b{}, n{};
    n.nid = 0xDEAD0000u;
    CHECK(T, pk_hle_call_ex(0x00000009, &c, &a) == PK_HLE_UNKNOWN_NID && a.nid == 0x00000009 && a.why == PK_HLE_MISS_NO_ROW &&
                 a.count == 1 && !a.name);
    CHECK(T, pk_hle_call_ex(0x00000003, &c, &b) == PK_HLE_UNIMPLEMENTED && b.nid == 0x00000003 &&
                 b.why == PK_HLE_MISS_SERVICE_MISSING && b.count == 2 && b.name && std::strcmp(b.name, "demo.Open") == 0);
    char text[256];
    pk_hle_miss_text(&b, text, sizeof text);
    CHECK(T, std::strcmp(text, "NID 0x00000003 demo.Open (module demo): service demo.fs is not registered") == 0);
    c.gpr[3] = 1;
    c.gpr[4] = 2;
    CHECK(T, pk_hle_call_ex(0x00000001, &c, &n) == PK_HLE_OK && c.gpr[3] == 3 && n.nid == 0xDEAD0000u); // no miss, out untouched
    CHECK(T, pk_hle_call_ex(0x00000004, &c, nullptr) == PK_HLE_UNIMPLEMENTED);                         // out may be NULL
    pk_hle_miss f{};
    CHECK(T, pk_hle_first_miss(&f) == 1 && f.nid == 0x00000009 && f.count == 3); // the process-wide one is the first
}

// A call before the freeze fills *out too, so a caller that prints the miss never reads an unset record: the
// status is PK_HLE_NOT_FROZEN, the NID is the call's, there is no row, and the text says the table wasn't frozen.
// It is not a boot miss: the first-miss record and the count stay as they were.
static void t_call_ex_before_freeze()
{
    const char* T = "call_ex_before_freeze_fills_out";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && !pk_hle_frozen());
    pk_guest_ctx c{};
    c.gpr[3] = 7;
    pk_hle_miss m;
    std::memset(&m, 0xA5, sizeof m); // what an uninitialised record may hold
    CHECK(T, pk_hle_call_ex(0x00000001, &c, &m) == PK_HLE_NOT_FROZEN && c.gpr[3] == 7);
    CHECK(T, m.status == PK_HLE_NOT_FROZEN && m.why == 0 && m.nid == 0x00000001 && !m.name && !m.module && !m.service &&
                 m.count == 0);
    char text[256];
    pk_hle_miss_text(&m, text, sizeof text);
    CHECK(T, std::strcmp(text, "NID 0x00000001 was called before the table was frozen (pk_hle_freeze)") == 0);
    CHECK(T, pk_hle_call_ex(0x00000001, &c, nullptr) == PK_HLE_NOT_FROZEN); // out may be NULL
    CHECK(T, pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    pk_hle_miss f{};
    CHECK(T, pk_hle_first_miss(&f) == 0); // nothing before the freeze counts as a miss
}

static void t_clear_first_miss()
{
    const char* T = "clear_first_miss_new_run";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    pk_guest_ctx c{};
    pk_hle_miss m{};
    CHECK(T, pk_hle_call(0x00000009, &c) == PK_HLE_UNKNOWN_NID && pk_hle_first_miss(&m) == 1 && m.nid == 0x00000009);
    pk_hle_clear_first_miss(); // a new run in the same process
    CHECK(T, pk_hle_first_miss(&m) == 0 && pk_hle_frozen() && pk_nid_count() == 8);
    CHECK(T, pk_hle_call(0x00000010, &c) == PK_HLE_UNIMPLEMENTED && pk_hle_call(0x00000004, &c) == PK_HLE_UNIMPLEMENTED);
    CHECK(T, pk_hle_first_miss(&m) == 1 && m.nid == 0x00000010 && m.why == PK_HLE_MISS_SERVICE_UNIMPLEMENTED && m.count == 2);
    // A second start in one process: a new table, frozen again, then a clear for its run.
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_b() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    pk_hle_clear_first_miss();
    CHECK(T, pk_hle_call(0x00000003, &c) == PK_HLE_UNIMPLEMENTED && pk_hle_first_miss(&m) == 1 && m.nid == 0x00000003 && m.count == 1);
}

static void t_call_ex_threads()
{
    const char* T = "call_ex_threads";
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    const int rounds = 2000;
    int wrong = 0;
    for (int round = 0; round < rounds; round++) {
        pk_hle_clear_first_miss();
        std::atomic<int> ready{0};
        pk_hle_miss got[2] = {};
        const uint32_t nids[2] = {0x00000009, 0x00000004};
        std::thread th[2];
        for (int t = 0; t < 2; t++)
            th[t] = std::thread([&, t] {
                ready++;
                while (ready.load() < 2) {
                }
                pk_guest_ctx c{};
                pk_hle_call_ex(nids[t], &c, &got[t]);
            });
        for (auto& x : th) x.join();
        wrong += got[0].nid != nids[0] || got[1].nid != nids[1];
    }
    if (wrong) std::printf("     call_ex_threads: %d of %d rounds named another thread's NID\n", wrong, rounds);
    CHECK(T, wrong == 0);
}

// A small file's bytes. A faulty registry can leave the listing as a link to /dev/full, which has no end when read, so
// anything over the limit fails by name and is read no further.
static std::string slurp(const std::string& path)
{
    const size_t limit = 4u << 20;
    std::string s;
    if (FILE* f = std::fopen(path.c_str(), "rb")) {
        char b[4096];
        for (size_t n; s.size() <= limit && (n = std::fread(b, 1, sizeof b, f)) > 0;) s.append(b, n);
        std::fclose(f);
    }
    if (s.size() > limit) {
        check("read_limit", false, path + " is over 4 MB");
        s.clear();
    }
    return s;
}

// A listing that can't be written leaves the older one whole and no .tmp behind. /dev/full takes the bytes into the
// stream's buffer and refuses them when the file is closed, as a full disk does with a short file.
static void t_listing_write_fails(const char* outdir)
{
    const char* T = "listing_write_keeps_old";
    if (!outdir) return;
    pk_hle_reset_for_tests();
    CHECK(T, reg_all_a() && pk_hle_freeze(nullptr, 0) == PK_HLE_OK);
    const std::string path = std::string(outdir) + "/replace.json", tmp = path + ".tmp";
    struct stat sb;
    CHECK(T, pk_hle_write_registry("first", path.c_str()) == 0 && slurp(path) == json("first"));
    CHECK(T, symlink("/dev/full", tmp.c_str()) == 0);
    CHECK(T, pk_hle_write_registry("second", path.c_str()) == -1);
    CHECK(T, slurp(path) == json("first"));
    CHECK(T, lstat(tmp.c_str(), &sb) != 0);
    CHECK(T, pk_hle_write_registry("second", path.c_str()) == 0 && slurp(path) == json("second"));
    const std::string dir = std::string(outdir) + "/folder.json"; // the rename fails: the target is a folder
    CHECK(T, mkdir(dir.c_str(), 0777) == 0 && pk_hle_write_registry("first", dir.c_str()) == -1);
    CHECK(T, lstat((dir + ".tmp").c_str(), &sb) != 0 && stat(dir.c_str(), &sb) == 0 && S_ISDIR(sb.st_mode));
}

int main(int argc, char** argv)
{
    std::setvbuf(stdout, nullptr, _IOLBF, 0); // every line out before a crash
    t_static_registration();
    t_dup_same_module();
    t_dup_across_modules();
    t_dup_service();
    t_abi();
    t_bad();
    t_frozen();
    t_dispatch();
    t_unknown_nid();
    t_unimplemented();
    t_services();
    t_listing(argc > 1 ? argv[1] : nullptr);
    t_listing_write_fails(argc > 1 ? argv[1] : nullptr);
    t_threads();
    t_lookup_typed();
    t_call_ex();
    t_call_ex_before_freeze();
    t_clear_first_miss();
    t_call_ex_threads();
    pk_hle_reset_for_tests();
    std::printf("HLE checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
