/* addons/port_kit/native/spurs/pk_stopgap.cpp: the SPU stopgap adapter (see pk_stopgap.h). Written for
 * Loom; nothing here is taken from an SPU runtime. The functions a lifted body can reach keep only
 * trivially destructible locals, because a fatal report may leave them with longjmp. */
#include "pk_stopgap.h"

#include "pk_lockline.h"
#include "pk_sg_ranges.hpp"

#include <algorithm>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <chrono>
#include <cstring>
#include <mutex>
#include <set>

namespace {

thread_local pk_stopgap* t_current = nullptr;

uint32_t be32(const uint8_t* p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
[[maybe_unused]] uint64_t be64(const uint8_t* p) { return (uint64_t)be32(p) << 32 | be32(p + 4); }

bool trace_on()
{
    const char* v = std::getenv("PK_STOPGAP_TRACE");
    return v && *v && std::strcmp(v, "0") != 0;
}

void trace_once(const pk_stopgap* sg, const pk_sg_range* ranges, size_t nranges)
{
    static std::mutex mu;
    static std::set<uint32_t> seen;
    if (!trace_on() || !sg->io->log) return;
    {
        std::lock_guard<std::mutex> lk(mu);
        if (!seen.insert(sg->args->key).second) return;
    }
    char line[160];
    std::snprintf(line, sizeof line, "stopgap %s (key %02x:%06x): %zu allowed ranges", sg->desc->name,
                  sg->args->key >> 24, sg->args->key & 0xFFFFFFu, nranges);
    sg->io->log(sg->io->user, line);
    for (size_t i = 0; i < nranges; i++) {
        std::snprintf(line, sizeof line, "stopgap %s:   0x%llx..0x%llx %s%s", sg->desc->name,
                      (unsigned long long)ranges[i].ea, (unsigned long long)(ranges[i].ea + ranges[i].size),
                      ranges[i].rights & PK_SG_READ ? "r" : "-", ranges[i].rights & PK_SG_WRITE ? "w" : "-");
        sg->io->log(sg->io->user, line);
    }
}

const char* channel_name(uint32_t ch)
{
    switch (ch) {
    case PK_SPU_RdEventStat: return "SPU_RdEventStat";
    case PK_SPU_WrEventMask: return "SPU_WrEventMask";
    case PK_SPU_WrEventAck: return "SPU_WrEventAck";
    case PK_SPU_RdSigNotify1: return "SPU_RdSigNotify1";
    case PK_SPU_RdSigNotify2: return "SPU_RdSigNotify2";
    case PK_SPU_WrDec: return "SPU_WrDec";
    case PK_SPU_RdDec: return "SPU_RdDec";
    case PK_MFC_WrMSSyncReq: return "MFC_WrMSSyncReq";
    case PK_SPU_RdEventMask: return "SPU_RdEventMask";
    case PK_MFC_RdTagMask: return "MFC_RdTagMask";
    case PK_SPU_RdMachStat: return "SPU_RdMachStat";
    case PK_SPU_WrSRR0: return "SPU_WrSRR0";
    case PK_SPU_RdSRR0: return "SPU_RdSRR0";
    case PK_MFC_LSA: return "MFC_LSA";
    case PK_MFC_EAH: return "MFC_EAH";
    case PK_MFC_EAL: return "MFC_EAL";
    case PK_MFC_Size: return "MFC_Size";
    case PK_MFC_TagID: return "MFC_TagID";
    case PK_MFC_Cmd: return "MFC_Cmd";
    case PK_MFC_WrTagMask: return "MFC_WrTagMask";
    case PK_MFC_WrTagUpdate: return "MFC_WrTagUpdate";
    case PK_MFC_RdTagStat: return "MFC_RdTagStat";
    case PK_MFC_RdListStallStat: return "MFC_RdListStallStat";
    case PK_MFC_WrListStallAck: return "MFC_WrListStallAck";
    case PK_MFC_RdAtomicStat: return "MFC_RdAtomicStat";
    case PK_SPU_WrOutMbox: return "SPU_WrOutMbox";
    case PK_SPU_RdInMbox: return "SPU_RdInMbox";
    case PK_SPU_WrOutIntrMbox: return "SPU_WrOutIntrMbox";
    case PK_SPU_WrBookmark: return "SPU_WrBookmark";
    default: return "unknown channel";
    }
}

/* Every pairwise overlap of two lists, rights ANDed: writes the first `max`, returns how many there are (the count
 * stops just over PK_SG_RANGES_LIMIT, which is refused). */
size_t overlaps(const pk_sg_range* a, size_t na, const pk_sg_range* b, size_t nb, pk_sg_range* out, size_t max)
{
    size_t n = 0;
    for (size_t i = 0; i < na; i++)
        for (size_t j = 0; j < nb; j++) {
            const uint64_t lo = std::max(a[i].ea, b[j].ea);
            const uint64_t hi = std::min(a[i].ea + a[i].size, b[j].ea + b[j].size);
            const uint32_t rights = a[i].rights & b[j].rights;
            if (hi <= lo || !rights) continue;
            if (n < max) out[n] = pk_sg_range{lo, hi - lo, rights};
            if (++n > PK_SG_RANGES_LIMIT) return n;
        }
    return n;
}

/* The spans of `ranges` that carry `right`, sorted, with overlapping and touching ones joined; returns how many. A
 * range that wraps around allows nothing. */
size_t spans_with(const pk_sg_range* ranges, size_t n, uint32_t right, pk_sg_span* out)
{
    size_t m = 0, k = 0;
    for (size_t i = 0; i < n; i++)
        if ((ranges[i].rights & right) && ranges[i].ea + ranges[i].size >= ranges[i].ea)
            out[m++] = pk_sg_span{ranges[i].ea, ranges[i].ea + ranges[i].size};
    std::sort(out, out + m, [](const pk_sg_span& a, const pk_sg_span& b) { return a.ea < b.ea; });
#ifdef PK_STOPGAP_PLANT_RANGES_UNJOINED /* planted fault: sorted, but overlapping and touching spans stay apart */
    return m;
#endif
    for (size_t i = 0; i < m; i++)
        if (k && out[i].ea <= out[k - 1].end) out[k - 1].end = std::max(out[k - 1].end, out[i].end);
        else out[k++] = out[i];
    return k;
}

bool make_spans(pk_stopgap* sg, const pk_sg_range* ranges, size_t n)
{
    if (!n) return true;
    sg->spans = (pk_sg_span*)std::malloc(2 * n * sizeof(pk_sg_span));
    if (!sg->spans) return false;
    sg->nread = spans_with(ranges, n, PK_SG_READ, sg->spans);
    sg->nwrite = spans_with(ranges, n, PK_SG_WRITE, sg->spans + sg->nread);
    return true;
}

/* [ea, end) wholly inside one of `n` sorted, disjoint spans. */
bool inside(const pk_sg_span* spans, size_t n, uint64_t ea, uint64_t end)
{
    const pk_sg_span* after =
        std::upper_bound(spans, spans + n, ea, [](uint64_t a, const pk_sg_span& s) { return a < s.ea; });
    return after != spans && end <= after[-1].end;
}

/* The allow-list check: every byte of [ea, ea + size) allowed with each right in `need`. */
bool allowed(const pk_stopgap* sg, uint64_t ea, uint64_t size, uint32_t need)
{
#ifdef PK_STOPGAP_PLANT_RANGES_UNCHECKED /* planted fault: the list is made and never asked */
    return true;
#endif
#ifndef PK_STOPGAP_PLANT_RANGES_COPY_WRAPS /* planted fault: a copy past the last address is looked up by its wrapped end */
    if (ea + size < ea) return false;
#endif
    if ((need & PK_SG_READ) && !inside(sg->spans, sg->nread, ea, ea + size)) return false;
    if ((need & PK_SG_WRITE) && !inside(sg->spans + sg->nread, sg->nwrite, ea, ea + size)) return false;
    return true;
}

int copy(pk_stopgap* sg, bool get, uint32_t lsa, uint64_t ea, uint32_t size, const char* what)
{
    if (sg->status != PK_JOB_OK) return 1;
    if (size > PK_SG_MAX_DMA)
        return pk_sg_fatal(sg, PK_JOB_EINVAL, "%s 0x%llx size %u over the 16 KiB DMA limit", what,
                           (unsigned long long)ea, size);
    if ((uint64_t)lsa + size > sg->ls_size)
        return pk_sg_fatal(sg, PK_JOB_EINVAL, "%s LS 0x%x size %u outside the %u-byte local store", what, lsa, size,
                           sg->ls_size);
    if (!allowed(sg, ea, size, get ? PK_SG_READ : PK_SG_WRITE))
        return pk_sg_fatal(sg, PK_JOB_EIO, "%s 0x%llx size %u outside allow-list (%s)", what, (unsigned long long)ea,
                           size, get ? "read" : "write");
    if (!size) return 0;
    const int rc = get ? sg->io->get(sg->io->user, sg->ls + lsa, ea, size)
                       : sg->io->put(sg->io->user, ea, sg->ls + lsa, size);
    if (rc) return pk_sg_fatal(sg, PK_JOB_EIO, "%s 0x%llx size %u failed in guest memory", what, (unsigned long long)ea, size);
    return 0;
}

int list(pk_stopgap* sg, bool get, uint32_t lsa, uint32_t eah, uint32_t list_lsa, uint32_t list_size)
{
    const char* what = get ? "getl" : "putl";
    if (sg->status != PK_JOB_OK) return 1;
    if (list_size % 8 || list_size > PK_SG_MAX_DMA || (uint64_t)list_lsa + list_size > sg->ls_size)
        return pk_sg_fatal(sg, PK_JOB_EINVAL, "%s list at LS 0x%x size %u is not a whole list inside the local store",
                           what, list_lsa, list_size);
    uint32_t dest = lsa;
    for (uint32_t off = 0; off < list_size; off += 8) {
        const uint32_t word0 = be32(sg->ls + list_lsa + off), eal = be32(sg->ls + list_lsa + off + 4);
        if (word0 & 0x80000000u)
            return pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "%s element %u sets stall-and-notify (no stall model)", what,
                               off / 8);
        const uint32_t n = word0 & 0x7FFFu;
        const uint32_t at = (dest & ~15u) | (eal & 15u);
        if (n && copy(sg, get, at, (uint64_t)eah << 32 | eal, n, what)) return 1;
        dest = (dest & ~15u) + ((n + 15u) & ~15u);
    }
    return 0;
}

const char* command_name(uint32_t cmd)
{
    switch (cmd) {
    case PK_MFC_SNDSIG: return "SNDSIG";
    case PK_MFC_PUTLLUC: return "PUTLLUC";
    case PK_MFC_PUTLLC: return "PUTLLC";
    case PK_MFC_PUTQLLUC: return "PUTQLLUC";
    case PK_MFC_GETLLAR: return "GETLLAR";
    default: return "unknown command";
    }
}

uint64_t now_ns()
{
    return (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch()).count();
}

void atomic_status(pk_stopgap* sg, uint32_t bits)
{
    sg->atomic_stat |= bits;
    sg->atomic_pending = 1;
}

/* GETLLAR: the line into LS and the snapshot; the reservation is held. */
void getllar(pk_stopgap* sg, uint64_t ea)
{
    if (ea % PK_SG_LINE || sg->lsa % PK_SG_LINE || (uint64_t)sg->lsa + PK_SG_LINE > sg->ls_size) {
        pk_sg_fatal(sg, PK_JOB_EINVAL, "GETLLAR 0x%llx to LS 0x%x is not a whole aligned 128-byte line",
                    (unsigned long long)ea, sg->lsa);
        return;
    }
    if (!allowed(sg, ea, PK_SG_LINE, PK_SG_READ)) {
        pk_sg_fatal(sg, PK_JOB_EIO, "GETLLAR 0x%llx outside allow-list (read)", (unsigned long long)ea);
        return;
    }
    if (sg->io->get(sg->io->user, sg->line, ea, PK_SG_LINE)) {
        pk_sg_fatal(sg, PK_JOB_EIO, "GETLLAR 0x%llx failed in guest memory", (unsigned long long)ea);
        return;
    }
    std::memcpy(sg->ls + sg->lsa, sg->line, PK_SG_LINE);
    sg->line_ea = ea;
    sg->line_valid = 1;
    atomic_status(sg, PK_SG_ATOMIC_GETLLAR);
}

/* PUTLLC: all or nothing against the snapshot, under the line's stripe (pk_lockline.h). The stripe is released before
 * any report, because a fatal report from a lifted body leaves by longjmp. */
enum Outcome { STORED, LOST, GET_FAILED, CAS_FAILED, NO_CAS64, TORN };

void putllc(pk_stopgap* sg, uint64_t ea)
{
    if (ea % PK_SG_LINE || sg->lsa % PK_SG_LINE || (uint64_t)sg->lsa + PK_SG_LINE > sg->ls_size) {
        pk_sg_fatal(sg, PK_JOB_EINVAL, "PUTLLC 0x%llx from LS 0x%x is not a whole aligned 128-byte line",
                    (unsigned long long)ea, sg->lsa);
        return;
    }
    if (!allowed(sg, ea, PK_SG_LINE, PK_SG_READ | PK_SG_WRITE)) {
        pk_sg_fatal(sg, PK_JOB_EIO, "PUTLLC 0x%llx outside allow-list (read and write)", (unsigned long long)ea);
        return;
    }
    const bool held = sg->line_valid && sg->line_ea == ea;
    sg->line_valid = 0; /* the reservation ends either way */
    if (!held) {
        sg->putllc_count[PK_SG_PUTLLC_FAILED]++;
        atomic_status(sg, PK_SG_ATOMIC_PUTLLC_FAILED);
        return;
    }
    const uint8_t* want = sg->ls + sg->lsa;
    unsigned words = 0, word_at = 0, dwords = 0;
    for (unsigned w = 0; w < PK_SG_LINE / 4; w++)
        if (std::memcmp(want + 4 * w, sg->line + 4 * w, 4) != 0) {
            words++;
            word_at = w;
        }
    for (unsigned d = 0; d < PK_SG_LINE / 8; d++) dwords += std::memcmp(want + 8 * d, sg->line + 8 * d, 8) != 0;
    const int cls = words == 0 ? PK_SG_PUTLLC_NONE : words == 1 ? PK_SG_PUTLLC_WORD
                    : dwords == 1 ? PK_SG_PUTLLC_DOUBLEWORD : PK_SG_PUTLLC_LINE;
    Outcome out = STORED;
    uint64_t at = ea;
    if (cls >= PK_SG_PUTLLC_DOUBLEWORD && !sg->io->atomic_cas_be64) out = NO_CAS64;
#ifndef PK_STOPGAP_PLANT_UNLOCKED
    pk_lockline_acquire(ea);
#endif
    uint8_t now[PK_SG_LINE];
    if (out != STORED) {
    } else if (sg->io->get(sg->io->user, now, ea, PK_SG_LINE)) {
        out = GET_FAILED;
#ifndef PK_STOPGAP_PLANT_NO_COMPARE
    } else if (std::memcmp(now, sg->line, PK_SG_LINE) != 0) { /* the line moved since GETLLAR: the reservation is lost */
        out = LOST;
#endif
    } else if (cls == PK_SG_PUTLLC_WORD) {
        uint32_t seen = 0;
        const uint32_t expect = be32(sg->line + 4 * word_at);
        at = ea + 4 * word_at;
        if (sg->io->atomic_cas_be32(sg->io->user, at, expect, be32(want + 4 * word_at), &seen)) out = CAS_FAILED;
        else if (seen != expect) out = LOST;
    } else if (cls != PK_SG_PUTLLC_NONE) {
        unsigned stored = 0;
        for (unsigned d = 0; d < PK_SG_LINE / 8 && out == STORED; d++) {
            if (std::memcmp(want + 8 * d, sg->line + 8 * d, 8) == 0) continue;
            at = ea + 8 * d;
#ifdef PK_STOPGAP_PLANT_PER_WORD
            /* planted: each word of the doubleword by its own CAS (a half may be stored when the other is lost) */
            (void)stored;
            for (unsigned h = 0; h < 2 && out == STORED; h++) {
                uint32_t seen = 0;
                const uint32_t expect = be32(sg->line + 8 * d + 4 * h);
                if (sg->io->atomic_cas_be32(sg->io->user, at + 4 * h, expect, be32(want + 8 * d + 4 * h), &seen))
                    out = CAS_FAILED;
                else if (seen != expect)
                    out = LOST;
            }
#else
            uint64_t seen = 0;
            const uint64_t expect = be64(sg->line + 8 * d);
            if (sg->io->atomic_cas_be64(sg->io->user, at, expect, be64(want + 8 * d), &seen)) out = CAS_FAILED;
            else if (seen != expect) out = stored ? TORN : LOST;
#endif
            stored++;
        }
    }
#ifndef PK_STOPGAP_PLANT_UNLOCKED
    pk_lockline_release(ea);
#endif
    const unsigned key_tag = sg->args->key >> 24, key_id = sg->args->key & 0xFFFFFFu;
    switch (out) {
    case STORED:
        sg->putllc_count[cls]++;
        atomic_status(sg, 0);
        return;
    case LOST:
        sg->putllc_count[PK_SG_PUTLLC_FAILED]++;
        atomic_status(sg, PK_SG_ATOMIC_PUTLLC_FAILED);
        return;
    case GET_FAILED:
        pk_sg_fatal(sg, PK_JOB_EIO, "PUTLLC 0x%llx failed in guest memory", (unsigned long long)ea);
        return;
    case CAS_FAILED:
        pk_sg_fatal(sg, PK_JOB_EIO, "PUTLLC 0x%llx: the compare-and-swap failed in guest memory",
                    (unsigned long long)at);
        return;
    case NO_CAS64:
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED,
                    "PUTLLC 0x%llx (key %02x:%06x) changes %u words in %u doublewords, and the io has no atomic_cas_be64",
                    (unsigned long long)ea, key_tag, key_id, words, dwords);
        return;
    case TORN:
        pk_sg_fatal(sg, PK_JOB_EPROTO,
                    "PUTLLC 0x%llx (key %02x:%06x): the doubleword at 0x%llx changed under the line lock after part of "
                    "the update was stored; a writer skipped the line's stripe (pk_lockline.h)",
                    (unsigned long long)ea, key_tag, key_id, (unsigned long long)at);
        return;
    }
}

void print_fatal(pk_stopgap* sg, const char* what, uint32_t ch, uint32_t v)
{
    pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "%s %u (%s) value 0x%x outside a print exchange", what, ch, channel_name(ch), v);
}

void command(pk_stopgap* sg, uint32_t cmd)
{
    const uint64_t ea = (uint64_t)sg->eah << 32 | sg->eal;
    switch (cmd & 0xFFu) {
    case PK_MFC_GET: case PK_MFC_GETB: case PK_MFC_GETF:
        copy(sg, true, sg->lsa, ea, sg->size, "get");
        return;
    case PK_MFC_PUT: case PK_MFC_PUTB: case PK_MFC_PUTF:
        copy(sg, false, sg->lsa, ea, sg->size, "put");
        return;
    case PK_MFC_GETL: case PK_MFC_GETLB: case PK_MFC_GETLF:
        list(sg, true, sg->lsa, sg->eah, sg->eal, sg->size);
        return;
    case PK_MFC_PUTL: case PK_MFC_PUTLB: case PK_MFC_PUTLF:
        list(sg, false, sg->lsa, sg->eah, sg->eal, sg->size);
        return;
    case PK_MFC_BARRIER: case PK_MFC_EIEIO: case PK_MFC_SYNC:
        return;
    case PK_MFC_GETLLAR:
        getllar(sg, ea);
        return;
    case PK_MFC_PUTLLC:
        putllc(sg, ea);
        return;
    default:
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "MFC command 0x%02x (%s) is not translated", cmd & 0xFFu, command_name(cmd & 0xFFu));
    }
}

} // namespace

extern "C" {

int pk_sg_fatal(pk_stopgap* sg, int status, const char* fmt, ...)
{
    if (sg->status == PK_JOB_OK) {
        char msg[192];
        va_list ap;
        va_start(ap, fmt);
        std::vsnprintf(msg, sizeof msg, fmt, ap);
        va_end(ap);
        std::snprintf(sg->report, sizeof sg->report, "stopgap %s: %s", sg->desc ? sg->desc->name : "?", msg);
        sg->status = status ? status : PK_JOB_EUNSUPPORTED;
        if (sg->io && sg->io->log) sg->io->log(sg->io->user, sg->report);
    }
    if (sg->escape) longjmp(*sg->escape, 1);
    return sg->status;
}

int pk_sg_begin(pk_stopgap* sg, const pk_sg_desc* desc, const pk_job_args* args, const pk_job_io* io, uint8_t* ls,
                uint32_t ls_size)
{
    std::memset(sg, 0, sizeof *sg);
    sg->desc = desc;
    sg->args = args;
    sg->io = io;
    sg->ls = ls;
    sg->ls_size = ls_size;
    sg->dec_start_ns = now_ns();
#ifndef PK_SG_TEST_DECREMENTER
    if (io->dec_read || io->dec_write)
        return pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED,
                           "a test decrementer source is set on the io, but this build is not a test build "
                           "(PK_SG_TEST_DECREMENTER)");
#endif
    if ((uint64_t)desc->params_lsa + args->params_size > ls_size)
        return pk_sg_fatal(sg, PK_JOB_EINVAL, "parameter block of %u bytes does not fit LS at 0x%x", args->params_size,
                           desc->params_lsa);
    if (args->params_size) std::memcpy(ls + desc->params_lsa, args->params, args->params_size);
    char why[160];
    pk_sg_range_list dyn, both;
    const pk_sg_range* ranges = desc->ranges; /* the effective list: static, dynamic, or every pairwise overlap */
    size_t nranges = desc->ranges ? desc->nranges : 0;
    if (desc->ranges_fn) {
        if (!dyn.ask(desc->ranges_fn, args, PK_SG_MAX_RANGES, why, sizeof why))
            return pk_sg_fatal(sg, PK_JOB_EINVAL, "the allow-list callback %s", why);
        if (desc->ranges) {
            nranges = overlaps(desc->ranges, desc->nranges, dyn.data, dyn.n, nullptr, 0);
            if (!pk_sg_range_list::over_limit(nranges, why, sizeof why)) {
                if (!both.reserve(nranges)) return pk_sg_fatal(sg, PK_JOB_EIO, "no memory for %zu allowed ranges", nranges);
                overlaps(desc->ranges, desc->nranges, dyn.data, dyn.n, both.more.get(), nranges);
            }
            ranges = both.data;
        } else {
            ranges = dyn.data;
            nranges = dyn.n;
        }
    }
    if (pk_sg_range_list::over_limit(nranges, why, sizeof why))
        return pk_sg_fatal(sg, PK_JOB_EINVAL, "the allow-list %s", why);
    if (!make_spans(sg, ranges, nranges)) return pk_sg_fatal(sg, PK_JOB_EIO, "no memory for %zu allowed ranges", nranges);
    trace_once(sg, ranges, nranges);
    return PK_JOB_OK;
}

int pk_sg_end(pk_stopgap* sg)
{
    if (sg->status == PK_JOB_OK && sg->print_state != 0)
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "a print exchange was left unfinished (after %s)",
                    sg->print_state == 1 ? "SPU_WrOutMbox" : "SPU_WrOutIntrMbox");
    uint32_t any = 0;
    for (uint32_t n : sg->putllc_count) any |= n;
    if (trace_on() && sg->io && sg->io->log && any) {
        char line[200];
        std::snprintf(line, sizeof line,
                      "stopgap %s (key %02x:%06x): PUTLLC stored: none=%u word=%u doubleword=%u line=%u; failed=%u",
                      sg->desc->name, sg->args->key >> 24, sg->args->key & 0xFFFFFFu,
                      sg->putllc_count[PK_SG_PUTLLC_NONE], sg->putllc_count[PK_SG_PUTLLC_WORD],
                      sg->putllc_count[PK_SG_PUTLLC_DOUBLEWORD], sg->putllc_count[PK_SG_PUTLLC_LINE],
                      sg->putllc_count[PK_SG_PUTLLC_FAILED]);
        sg->io->log(sg->io->user, line);
    }
    return sg->status;
}

void pk_sg_release(pk_stopgap* sg)
{
#ifndef PK_STOPGAP_PLANT_RANGES_LEAK /* planted fault: each call's list is leaked */
    std::free(sg->spans);
#endif
    sg->spans = nullptr;
    sg->nread = sg->nwrite = 0;
}

int pk_sg_get(pk_stopgap* sg, uint32_t lsa, uint64_t ea, uint32_t size) { return copy(sg, true, lsa, ea, size, "get"); }
int pk_sg_put(pk_stopgap* sg, uint32_t lsa, uint64_t ea, uint32_t size) { return copy(sg, false, lsa, ea, size, "put"); }
int pk_sg_getl(pk_stopgap* sg, uint32_t lsa, uint32_t eah, uint32_t list_lsa, uint32_t list_size)
{
    return list(sg, true, lsa, eah, list_lsa, list_size);
}
int pk_sg_putl(pk_stopgap* sg, uint32_t lsa, uint32_t eah, uint32_t list_lsa, uint32_t list_size)
{
    return list(sg, false, lsa, eah, list_lsa, list_size);
}

uint32_t pk_sg_rdch(pk_stopgap* sg, uint32_t ch)
{
    if (sg->status != PK_JOB_OK) return 0;
    switch (ch) {
    case PK_MFC_RdTagStat: case PK_MFC_RdListStallStat: return PK_SG_TAGS_COMPLETE; /* a constant, not state */
    case PK_SPU_RdDec: {
        sg->dec_reads++;
#ifdef PK_SG_TEST_DECREMENTER
        if (sg->io->dec_read) {
            uint32_t v = 0;
            if (sg->io->dec_read(sg->io->user, &v)) {
                pk_sg_fatal(sg, PK_JOB_EIO, "rdch %u (SPU_RdDec) read %u: the test decrementer source refused it", ch,
                            sg->dec_reads);
                return 0;
            }
            return v;
        }
#endif
        const uint64_t ticks = (now_ns() - sg->dec_start_ns) * (PK_SG_DEC_HZ / 1000u) / 1000000u;
        return 0xFFFFFFFFu - (uint32_t)ticks;
    }
    case PK_SPU_RdMachStat: return 0;
    case PK_MFC_RdAtomicStat: {
        if (!sg->atomic_pending) {
            pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "rdch %u (%s) with no atomic command pending", ch, channel_name(ch));
            return 0;
        }
        const uint32_t v = sg->atomic_stat;
        sg->atomic_stat = 0;
        sg->atomic_pending = 0;
        return v;
    }
    case PK_SPU_RdInMbox:
        if (sg->print_state != 2) {
            pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "rdch %u (%s) outside a print exchange", ch, channel_name(ch));
            return 0;
        }
        sg->print_state = 0;
        return 0;
    default:
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "rdch %u (%s) is not translated", ch, channel_name(ch));
        return 0;
    }
}

void pk_sg_wrch(pk_stopgap* sg, uint32_t ch, uint32_t v)
{
    if (sg->status != PK_JOB_OK) return;
    switch (ch) {
    case PK_MFC_LSA: sg->lsa = v; return;
    case PK_MFC_EAH: sg->eah = v; return;
    case PK_MFC_EAL: sg->eal = v; return;
    case PK_MFC_Size: sg->size = v & 0xFFFFu; return;
    case PK_MFC_Cmd: command(sg, v); return;
    case PK_MFC_TagID: case PK_MFC_WrTagMask: case PK_MFC_WrTagUpdate: return;
    case PK_SPU_WrDec:
#ifdef PK_SG_TEST_DECREMENTER
        if (sg->io->dec_write && sg->io->dec_write(sg->io->user, v))
            pk_sg_fatal(sg, PK_JOB_EIO, "wrch %u (SPU_WrDec) value 0x%x after read %u: the test decrementer source refused it",
                        ch, v, sg->dec_reads);
#endif
        return;
    case PK_SPU_WrBookmark: return;
    case PK_SPU_WrOutMbox:
        if (sg->print_state != 0) return print_fatal(sg, "wrch", ch, v);
        sg->print_data1 = v;
        sg->print_state = 1;
        return;
    case PK_SPU_WrOutIntrMbox:
        if (sg->print_state != 1) return print_fatal(sg, "wrch", ch, v);
        sg->print_state = 2;
        if (sg->io->log) {
            char line[192];
            std::snprintf(line, sizeof line, "stopgap %s (key %02x:%06x): spu print: port %u data0 0x%06x data1 0x%08x",
                          sg->desc->name, sg->args->key >> 24, sg->args->key & 0xFFFFFFu, v >> 24, v & 0xFFFFFFu,
                          sg->print_data1);
            sg->io->log(sg->io->user, line);
        }
        return;
    default:
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "wrch %u (%s) value 0x%x is not translated", ch, channel_name(ch), v);
    }
}

uint32_t pk_sg_rchcnt(pk_stopgap* sg, uint32_t ch)
{
    if (sg->status != PK_JOB_OK) return 0;
    switch (ch) {
    case PK_MFC_Cmd: return 16;
    case PK_MFC_LSA: case PK_MFC_EAH: case PK_MFC_EAL: case PK_MFC_Size: case PK_MFC_TagID:
    case PK_MFC_WrTagMask: case PK_MFC_WrTagUpdate: case PK_MFC_RdTagStat: case PK_MFC_RdListStallStat:
    case PK_SPU_RdDec: case PK_SPU_WrDec: case PK_SPU_RdMachStat: case PK_SPU_WrBookmark:
    case PK_SPU_WrOutMbox: case PK_SPU_WrOutIntrMbox:
        return 1;
    case PK_MFC_RdAtomicStat: return sg->atomic_pending ? 1 : 0;
    case PK_SPU_RdInMbox:
        if (sg->print_state == 2) return 1;
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "rchcnt %u (%s) outside a print exchange", ch, channel_name(ch));
        return 0;
    default:
        pk_sg_fatal(sg, PK_JOB_EUNSUPPORTED, "rchcnt %u (%s) is not translated", ch, channel_name(ch));
        return 0;
    }
}

pk_stopgap* pk_sg_current(void) { return t_current; }
void pk_sg_set_current(pk_stopgap* sg) { t_current = sg; }

void pk_sg_take_result(const pk_stopgap* sg, pk_sg_result* r)
{
    r->status = sg->status;
    std::memcpy(r->report, sg->report, sizeof r->report);
}

int pk_sg_run(const pk_sg_desc* desc, const pk_job_args* args, const pk_job_io* io, pk_sg_body_fn body,
              pk_sg_result* result)
{
    const uint32_t size = desc->ls_size ? desc->ls_size : 256u * 1024u;
    uint8_t* ls = (uint8_t*)std::calloc(size, 1);
    pk_stopgap* sg = (pk_stopgap*)std::calloc(1, sizeof(pk_stopgap));
    int st = PK_JOB_EIO;
    if (ls && sg) {
        st = pk_sg_begin(sg, desc, args, io, ls, size);
        if (st == PK_JOB_OK) {
            const int rc = body(sg);
            st = pk_sg_end(sg);
            if (st == PK_JOB_OK && rc != PK_JOB_OK) st = rc;
        }
        if (result) pk_sg_take_result(sg, result);
        pk_sg_release(sg);
    }
    std::free(sg);
    std::free(ls);
    return st;
}

} // extern "C"
