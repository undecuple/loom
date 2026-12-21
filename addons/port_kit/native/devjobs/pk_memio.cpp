/* addons/port_kit/native/devjobs/pk_memio.cpp  (developer-only)
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT. */
#include "pk_memio.h"

#include <cstdio>

namespace pkdev {

MemIo::MemIo()
{
    io_.user = this;
    io_.get = s_get;
    io_.put = s_put;
    io_.atomic_cas_be32 = s_cas;
    io_.event_flag_set = s_event;
    io_.submit = nullptr;
    io_.log = s_log;
    io_.atomic_cas_be64 = s_cas64;
    io_.dec_read = nullptr;
    io_.dec_write = nullptr;
}

void MemIo::set_decrementer(std::vector<uint32_t> reads, std::vector<std::pair<uint32_t, uint32_t>> writes)
{
    dec_set_ = true;
    dec_reads_ = std::move(reads);
    dec_writes_ = std::move(writes);
    io_.dec_read = s_dec_read;
    io_.dec_write = s_dec_write;
}

int MemIo::s_dec_read(void* u, uint32_t* v)
{
    MemIo* m = (MemIo*)u;
    if (m->dec_read_n_ >= m->dec_reads_.size()) {
        if (m->dec_error_.empty())
            m->dec_error_ = "SPU_RdDec read " + std::to_string(m->dec_read_n_ + 1) + " is past the " +
                            std::to_string(m->dec_reads_.size()) + " captured";
        return 1;
    }
    *v = m->dec_reads_[m->dec_read_n_++];
    return 0;
}

int MemIo::s_dec_write(void* u, uint32_t v)
{
    MemIo* m = (MemIo*)u;
    char msg[160];
    const uint32_t at = (uint32_t)m->dec_read_n_;
    if (m->dec_write_n_ >= m->dec_writes_.size()) {
        std::snprintf(msg, sizeof msg, "SPU_WrDec 0x%x after read %u: the capture has no write there", v, at);
    } else if (m->dec_writes_[m->dec_write_n_] != std::make_pair(at, v)) {
        std::snprintf(msg, sizeof msg, "SPU_WrDec 0x%x after read %u: the capture wrote 0x%x after read %u", v, at,
                      m->dec_writes_[m->dec_write_n_].second, m->dec_writes_[m->dec_write_n_].first);
    } else {
        m->dec_write_n_++;
        return 0;
    }
    if (m->dec_error_.empty()) m->dec_error_ = msg;
    return 1;
}

std::string MemIo::decrementer_difference() const
{
    if (!dec_error_.empty() || !dec_set_) return dec_error_;
    if (dec_read_n_ < dec_reads_.size())
        return "SPU_RdDec: " + std::to_string(dec_read_n_) + " of the " + std::to_string(dec_reads_.size()) +
               " captured reads made";
    if (dec_write_n_ < dec_writes_.size())
        return "SPU_WrDec: " + std::to_string(dec_write_n_) + " of the " + std::to_string(dec_writes_.size()) +
               " captured writes made";
    return "";
}

void MemIo::add_readable(uint64_t ea, const uint8_t* p, size_t n) { readable_.emplace_back(ea, std::vector<uint8_t>(p, p + n)); }

bool MemIo::read_byte(uint64_t ea, uint8_t* v) const
{
    auto w = writes_.find(ea);
    if (w != writes_.end()) {
        *v = w->second;
        return true;
    }
    for (const auto& s : readable_)
        if (ea >= s.first && ea - s.first < s.second.size()) {
            *v = s.second[(size_t)(ea - s.first)];
            return true;
        }
    return false;
}

std::vector<std::pair<uint64_t, std::vector<uint8_t>>> MemIo::write_segments() const
{
    std::vector<std::pair<uint64_t, std::vector<uint8_t>>> out;
    for (const auto& kv : writes_) {
        if (!out.empty() && out.back().first + out.back().second.size() == kv.first)
            out.back().second.push_back(kv.second);
        else
            out.emplace_back(kv.first, std::vector<uint8_t>{kv.second});
    }
    return out;
}

int MemIo::s_get(void* u, void* dst, uint64_t ea, uint32_t size)
{
    MemIo* m = (MemIo*)u;
    uint8_t* d = (uint8_t*)dst;
    for (uint32_t i = 0; i < size; i++)
        if (!m->read_byte(ea + i, d + i)) {
            if (!m->misses_++) m->first_miss_ = ea + i;
            return 1;
        }
    return 0;
}

int MemIo::s_put(void* u, uint64_t ea, const void* src, uint32_t size)
{
    MemIo* m = (MemIo*)u;
    const uint8_t* s = (const uint8_t*)src;
    for (uint32_t i = 0; i < size; i++) m->writes_[ea + i] = s[i];
    return 0;
}

int MemIo::s_cas(void* u, uint64_t ea, uint32_t expect, uint32_t desired, uint32_t* old)
{
    uint8_t b[4];
    if (s_get(u, b, ea, 4)) return 1;
    const uint32_t cur = (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
    *old = cur;
    if (cur == expect) {
        const uint8_t n[4] = {(uint8_t)(desired >> 24), (uint8_t)(desired >> 16), (uint8_t)(desired >> 8), (uint8_t)desired};
        s_put(u, ea, n, 4);
    }
    return 0;
}

int MemIo::s_cas64(void* u, uint64_t ea, uint64_t expect, uint64_t desired, uint64_t* old)
{
    uint8_t b[8];
    if (s_get(u, b, ea, 8)) return 1;
    uint64_t cur = 0;
    for (int i = 0; i < 8; i++) cur = cur << 8 | b[i];
    *old = cur;
    if (cur == expect) {
        uint8_t n[8];
        for (int i = 0; i < 8; i++) n[i] = (uint8_t)(desired >> (56 - 8 * i));
        s_put(u, ea, n, 8);
    }
    return 0;
}

int MemIo::s_event(void* u, uint64_t ea, uint16_t bits)
{
    ((MemIo*)u)->events_.emplace_back(ea, bits);
    return 0;
}

void MemIo::s_log(void* u, const char* msg) { ((MemIo*)u)->log_.emplace_back(msg); }

} // namespace pkdev
