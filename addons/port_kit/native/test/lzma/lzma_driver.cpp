// Test driver for pk_lzma: decode FILE in chunks and write the output.
//   lzma_driver IN OUT IN_CHUNK OUT_CHUNK [--max-dict N] [--raw PROPS DICT SIZE] [--all]
// Prints "status=S in=N out=M" and the message on an error; exit 0 when the stream ended cleanly.
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "pk_lzma.h"

static std::vector<uint8_t> slurp(const char* path) {
    std::vector<uint8_t> v;
    FILE* f = std::fopen(path, "rb");
    if (!f) { std::perror(path); std::exit(2); }
    uint8_t b[65536];
    size_t n;
    while ((n = std::fread(b, 1, sizeof b, f)) > 0) v.insert(v.end(), b, b + n);
    std::fclose(f);
    return v;
}

int main(int argc, char** argv) {
    if (argc < 5) { std::fprintf(stderr, "usage: lzma_driver IN OUT IN_CHUNK OUT_CHUNK [...]\n"); return 2; }
    std::vector<uint8_t> in = slurp(argv[1]);
    size_t in_chunk = std::strtoull(argv[3], nullptr, 0), out_chunk = std::strtoull(argv[4], nullptr, 0);
    uint32_t max_dict = 0;
    bool raw = false, all = false;
    unsigned props = 0;
    uint32_t dict = 0;
    uint64_t size = PK_LZMA_SIZE_UNKNOWN;
    for (int i = 5; i < argc; i++) {
        if (!std::strcmp(argv[i], "--max-dict")) max_dict = (uint32_t)std::strtoul(argv[++i], nullptr, 0);
        else if (!std::strcmp(argv[i], "--all")) all = true;
        else if (!std::strcmp(argv[i], "--raw")) {
            raw = true;
            props = (unsigned)std::strtoul(argv[++i], nullptr, 0);
            dict = (uint32_t)std::strtoul(argv[++i], nullptr, 0);
            size = std::strtoull(argv[++i], nullptr, 0);
        }
    }
    std::vector<uint8_t> out;
    int r;
    uint64_t total_in = 0;
    std::string msg;
    if (all) {
        out.resize(std::strtoull(argv[4], nullptr, 0));
        size_t n = 0;
        r = pk_lzma_decode_all(in.data(), in.size(), out.data(), out.size(), &n, max_dict);
        out.resize(n);
    } else {
        pk_lzma* d = raw ? pk_lzma_new_raw((uint8_t)props, dict, size, max_dict) : pk_lzma_new(max_dict);
        size_t pos = 0;
        std::vector<uint8_t> buf(out_chunk);
        int stalls = 0;
        for (;;) {
            size_t il = in.size() - pos < in_chunk ? in.size() - pos : in_chunk;
            int finish = pos + il == in.size();
            size_t ol = out_chunk;
            r = pk_lzma_decode(d, in.data() + pos, &il, buf.data(), &ol, finish);
            pos += il;
            out.insert(out.end(), buf.data(), buf.data() + ol);
            if (r != PK_LZMA_MORE) break;
            stalls = (il == 0 && ol == 0) ? stalls + 1 : 0;
            if (stalls > 2) { std::printf("driver: no progress\n"); r = 99; break; }
        }
        total_in = pk_lzma_total_in(d);
        msg = pk_lzma_message(d);
        pk_lzma_free(d);
    }
    FILE* f = std::fopen(argv[2], "wb");
    if (!out.empty()) std::fwrite(out.data(), 1, out.size(), f);
    std::fclose(f);
    std::printf("status=%d in=%llu out=%zu\n", r, (unsigned long long)total_in, out.size());
    if (r != PK_LZMA_DONE && !msg.empty()) std::printf("%s\n", msg.c_str());
    return r == PK_LZMA_DONE ? 0 : 1;
}
