/* Host tests for the stopgap's test decrementer source (io->dec_read, io->dec_write; pk_job.h), on synthetic memory:
 *   built with -DPK_SG_TEST_DECREMENTER (a test build):
 *     - MemIo serves a capture's reads in order and checks its writes; each kind of difference is named: a read past
 *       the captured ones, a write with another value or at another position, captured reads or writes left unused;
 *     - with no source, SPU_RdDec still counts down from the host clock;
 *     - the gate end to end ("in.dec", "meta.dec_writes"): a matching record passes, a short one fails, a record
 *       without "in.dec" runs on the host clock as before;
 *     - the capture wrapper records a source's reads and writes, and the gate passes its record;
 *   built without it (a player build):
 *     - an io with a source set is refused at pk_sg_begin with a named fatal; one without runs.
 * Build with -DPK_SG_TEST_PROFILED too to run the same checks with the registry frozen and the job profiler on, so
 * jobs go through the profiler's counting io: the test build must still serve every captured read and write (the
 * counting io forwards dec_read and dec_write with the caller's own user pointer), and the player build must still
 * refuse a source that arrives through the registry.
 * Build with -DPK_STOPGAP_PLANT too for a planted wrong expectation (the runner requires that build to FAIL). */
#include "../../devjobs/pk_capture.h"
#include "../../devjobs/pk_gate.h"
#include "../../devjobs/pk_jrec.h"
#include "../../devjobs/pk_memio.h"
#include "../../spu_rt/pk_be.h"
#include "../../spurs/pk_job_registry.h"
#include "../../spurs/pk_stopgap.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <unistd.h>
#include <vector>

static int g_ok, g_n;
#define CHECK(name, cond)                                                                                              \
    do {                                                                                                               \
        g_n++;                                                                                                         \
        if (cond) {                                                                                                    \
            g_ok++;                                                                                                    \
            std::printf("ok %s\n", name);                                                                              \
        } else                                                                                                         \
            std::printf("FAIL %s (%s:%d)\n", name, __FILE__, __LINE__);                                               \
    } while (0)

static const uint64_t OUT = 0x50000;
static const uint32_t KEY = 7, LS = 0x1000, RELOAD = 0x1000;
static const pk_sg_range k_ranges[] = {{OUT, 0x100, PK_SG_WRITE}};
static const pk_sg_desc k_desc{"Test.Dec", 64 * 1024, 0x100, k_ranges, 1, nullptr};

/* Three decrementer reads, a reload (SPU_WrDec), two more reads. Mode 0 puts the five values (big-endian) at OUT;
 * mode 1 puts a constant, so its output doesn't depend on the clock. */
static int sg_body(pk_stopgap* sg)
{
    uint8_t* ls = sg->ls + LS;
    for (int i = 0; i < 3; i++) pk_put_be32(ls + 4 * i, pk_sg_rdch(sg, PK_SPU_RdDec));
    pk_sg_wrch(sg, PK_SPU_WrDec, RELOAD);
    for (int i = 3; i < 5; i++) pk_put_be32(ls + 4 * i, pk_sg_rdch(sg, PK_SPU_RdDec));
    if (sg->status != PK_JOB_OK) return sg->status;
    uint32_t mode = 0;
    if (sg->args->params_size >= 4) mode = pk_be32(sg->ls + 0x100);
    if (mode == 1)
        for (int i = 0; i < 5; i++) pk_put_be32(ls + 4 * i, 0xC0DEu);
    return pk_sg_put(sg, LS, OUT, 20);
}

static const std::vector<uint32_t> k_reads = {0xFFFFFF00u, 0xFFFFFE00u, 0xFFFFFD00u, 0x00000FF0u, 0x00000FE0u};
static const std::vector<std::pair<uint32_t, uint32_t>> k_writes = {{3, RELOAD}};

static int run(pkdev::MemIo& m, pk_sg_result* r, const uint8_t* params = nullptr, uint32_t psize = 0)
{
    pk_job_args a{};
    a.key = KEY;
    a.params = params;
    a.params_size = psize;
    return pk_sg_run(&k_desc, &a, m.io(), sg_body, r);
}
static std::vector<uint32_t> written(const pkdev::MemIo& m)
{
    std::vector<uint32_t> v;
    for (const auto& s : m.write_segments())
        for (size_t i = 0; i + 4 <= s.second.size(); i += 4) v.push_back(pk_be32(s.second.data() + i));
    return v;
}
static bool has(const std::string& s, const char* needle) { return s.find(needle) != std::string::npos; }

static int job_body(const pk_job_args* a, const pk_job_io* io) { return pk_sg_run(&k_desc, a, io, sg_body, nullptr); }
static const pk_job_desc k_job{PK_JOB_ABI_VERSION, KEY, "Test.Dec", nullptr, job_body, 0, 0, 0, 0};
/* Registers the job; in a profiled build also freezes the registry and starts the profiler, which is when the
 * registry runs jobs through the counting io. */
static void register_job()
{
    pk_jobs_register(&k_job);
#ifdef PK_SG_TEST_PROFILED
    pk_jobs_freeze();
    pk_jobprof_start(8);
#endif
}
/* In a profiled build: the profiler saw `calls` runs of the job (so the checks above really went through it). */
static void check_profiled(uint32_t calls)
{
#ifdef PK_SG_TEST_PROFILED
    pk_jobprof_frame_end();
    pk_jobprof_row row{};
    const int got = pk_jobprof_row_get(0, KEY, &row, nullptr);
    if (got != 0 || row.calls != calls)
        std::printf("profiler: row %d, %llu calls, expected %u\n", got, (unsigned long long)row.calls, calls);
    CHECK("profiled.jobs_counted", got == 0 && row.calls == calls);
#else
    (void)calls;
#endif
}

#ifdef PK_SG_TEST_DECREMENTER
static std::string difference(std::vector<uint32_t> reads, std::vector<std::pair<uint32_t, uint32_t>> writes,
                              int* status = nullptr)
{
    pkdev::MemIo m;
    m.set_decrementer(std::move(reads), std::move(writes));
    pk_sg_result r{};
    const int st = run(m, &r);
    if (status) *status = st;
    return m.decrementer_difference();
}
static std::vector<uint8_t> le(const std::vector<uint32_t>& v)
{
    std::vector<uint8_t> b;
    for (uint32_t x : v)
        for (int i = 0; i < 4; i++) b.push_back((uint8_t)(x >> (8 * i)));
    return b;
}
static pkdev::Record record(uint32_t mode, const std::vector<uint32_t>* reads, bool with_writes)
{
    pkdev::Record r;
    r.unit = "job:" + std::to_string(KEY);
    uint8_t p[4];
    pk_put_be32(p, mode);
    r.add("in.params", p, 4);
    if (reads) r.add("in.dec", le(*reads).data(), reads->size() * 4);
    if (with_writes) {
        const std::vector<uint8_t> w = le({3, RELOAD});
        r.add("meta.dec_writes", w.data(), w.size());
    }
    uint8_t out[20];
    for (int i = 0; i < 5; i++) pk_put_be32(out + 4 * i, mode == 1 ? 0xC0DEu : k_reads[i]);
    r.add("out.mem", out, 20, OUT);
    uint8_t st[4] = {0, 0, 0, 0};
    r.add("out.status", st, 4);
    r.add("out.events", nullptr, 0);
    return r;
}
static int gate(const pkdev::Record& rec, const std::string& dir, const char* name)
{
    const std::string path = dir + "/" + name + ".pkjr";
    std::string err;
    if (!pkdev::write_record(path, rec, &err)) {
        std::printf("cannot write %s: %s\n", path.c_str(), err.c_str());
        return 2;
    }
    std::string unit = "job:" + std::to_string(KEY);
    const char* argv[] = {"devjobs", "gate", unit.c_str(), path.c_str()};
    std::fflush(stdout);
    const int rc = pkdev::gate_main(4, (char**)argv);
    std::fflush(stdout);
    unlink(path.c_str());
    return rc;
}

static void test_build()
{
    {
        pkdev::MemIo m;
        m.set_decrementer(k_reads, k_writes);
        pk_sg_result r{};
        CHECK("dec.served", run(m, &r) == PK_JOB_OK && written(m) == k_reads && m.decrementer_difference().empty());
    }
    int st = 0;
    const std::string past = difference({k_reads.begin(), k_reads.begin() + 4}, k_writes, &st);
    CHECK("dec.read_past_named", st != PK_JOB_OK && has(past, "SPU_RdDec read 5 is past the 4 captured"));
    CHECK("dec.write_value_named", has(difference(k_reads, {{3, 0x2000}}), "SPU_WrDec 0x1000 after read 3: the capture wrote 0x2000 after read 3"));
    CHECK("dec.write_position_named", has(difference(k_reads, {{2, RELOAD}}), "SPU_WrDec 0x1000 after read 3: the capture wrote 0x1000 after read 2"));
    CHECK("dec.write_extra_named", has(difference(k_reads, {}), "SPU_WrDec 0x1000 after read 3: the capture has no write there"));
    std::vector<uint32_t> six = k_reads;
    six.push_back(0x10);
    CHECK("dec.unused_reads_named", has(difference(six, k_writes), "SPU_RdDec: 5 of the 6 captured reads made"));
    CHECK("dec.missing_write_named", has(difference(k_reads, {{3, RELOAD}, {5, 0x10}}), "SPU_WrDec: 1 of the 2 captured writes made"));
    {
        pkdev::MemIo m;
        pk_sg_result r{};
        const int s = run(m, &r);
        const std::vector<uint32_t> v = written(m);
        CHECK("dec.host_clock_without_source", s == PK_JOB_OK && v.size() == 5 && v[0] >= v[1] && v[1] >= v[2] &&
                                                   v[0] > 0xF0000000u && m.decrementer_difference().empty());
    }
    /* the gate end to end */
    char tmpl[512];
    const char* tmp = std::getenv("TMPDIR");
    std::snprintf(tmpl, sizeof tmpl, "%s/pk-dec-XXXXXX", tmp && *tmp ? tmp : "/tmp");
    if (!mkdtemp(tmpl)) {
        CHECK("gate.tempdir", false);
        return;
    }
    const std::string dir = tmpl;
    register_job();
    CHECK("gate.served_record_passes", gate(record(0, &k_reads, true), dir, "served") == 0);
    const std::vector<uint32_t> four(k_reads.begin(), k_reads.begin() + 4);
    CHECK("gate.short_record_fails", gate(record(0, &four, true), dir, "short") == 1);
    CHECK("gate.record_without_dec_runs", gate(record(1, nullptr, false), dir, "old") == 0);
    {
        pkdev::MemIo m;
        m.set_decrementer(k_reads, k_writes);
        pk_job_args a{};
        a.key = KEY;
        pkdev::Record cap;
        const int s = pkdev::capture_job_record(KEY, &a, m.io(), cap);
        const pkdev::Blob* d = cap.find("in.dec");
        const pkdev::Blob* w = cap.find("meta.dec_writes");
        CHECK("capture.records_dec", s == PK_JOB_OK && d && d->data == le(k_reads) && w && w->data == le({3, RELOAD}));
        CHECK("capture.record_gates", gate(cap, dir, "captured") == 0);
    }
    check_profiled(5); /* three gates, the capture, the captured record's gate */
    rmdir(dir.c_str());
}
#else
static void player_build()
{
    pkdev::MemIo m;
    m.set_decrementer(k_reads, k_writes);
    pk_sg_result r{};
    const int s = run(m, &r);
    CHECK("player.source_refused_named", s == PK_JOB_EUNSUPPORTED && has(r.report, "a test decrementer source is set on the io, but this build is not a test build (PK_SG_TEST_DECREMENTER)"));
    pkdev::MemIo plain;
    pk_sg_result r2{};
    CHECK("player.host_clock_runs", run(plain, &r2) == PK_JOB_OK && written(plain).size() == 5);
    /* the same refusal when the job is dispatched by the registry (through the counting io when profiled) */
    register_job();
    pkdev::MemIo via;
    via.set_decrementer(k_reads, k_writes);
    pk_job_args a{};
    a.key = KEY;
    const int sv = pk_jobs_run(KEY, &a, via.io());
    bool named = false;
    for (const std::string& line : via.log()) named = named || has(line, "this build is not a test build");
    CHECK("player.registry_source_refused_named", sv == PK_JOB_EUNSUPPORTED && named && written(via).empty());
    check_profiled(1);
}
#endif

int main()
{
#ifdef PK_SG_TEST_DECREMENTER
    test_build();
    const char* kind = "test build";
#else
    player_build();
    const char* kind = "player build";
#endif
#ifdef PK_STOPGAP_PLANT
    CHECK("planted", false);
#endif
    if (g_ok == g_n) {
        std::printf("STOPGAP DEC PASS %d/%d (%s)\n", g_ok, g_n, kind);
        return 0;
    }
    std::printf("STOPGAP DEC FAIL %d/%d (%s)\n", g_n - g_ok, g_n, kind);
    return 1;
}
