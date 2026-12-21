/* addons/port_kit/native/lzma/pk_lzma.h: a native LZMA decoder for .lzma "alone" streams and raw LZMA data.
 *
 * A port's archive reads run through it instead of the game's SPU decompression task. It is streaming: feed any
 * amount of input and output space per call, and it reports how much of each it used. It fails closed: a stream
 * that is malformed, truncated, longer or shorter than its declared size, or reaches outside its declared dictionary
 * is an error with a message, never silent output.
 *
 * Alone stream: 1 properties byte (lc, lp, pb), u32 LE dictionary size, u64 LE uncompressed size (all ones means
 * unknown, and then the end marker is required), then the range-coded data. */
#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct pk_lzma pk_lzma;

enum {
    PK_LZMA_MORE = 0,          /* used all the input or filled all the output; call again */
    PK_LZMA_DONE = 1,          /* the stream ended cleanly; *in_len says where it ended in this call's input */
    PK_LZMA_ERR_PROPS = -1,    /* properties byte above 224 */
    PK_LZMA_ERR_LIMIT = -2,    /* declared dictionary above the decoder's limit, or out of memory */
    PK_LZMA_ERR_DATA = -3,     /* corrupt range-coded data */
    PK_LZMA_ERR_DIST = -4,     /* a match reaches past the declared dictionary or the start of the output */
    PK_LZMA_ERR_SIZE = -5,     /* the data ends before, or continues past, the declared size */
    PK_LZMA_ERR_TRUNCATED = -6 /* the input ended (finish set) before the stream did */
};

#define PK_LZMA_SIZE_UNKNOWN UINT64_MAX

/* A decoder for an alone stream (the 13-byte header comes first in the input). max_dict caps the dictionary a
 * stream may declare (it is allocated); 0 means 64 MiB. Returns NULL when out of memory. */
pk_lzma* pk_lzma_new(uint32_t max_dict);
/* A decoder for raw LZMA data whose properties come from elsewhere (a container's header). */
pk_lzma* pk_lzma_new_raw(uint8_t props, uint32_t dict, uint64_t size, uint32_t max_dict);
void pk_lzma_free(pk_lzma* d);

/* Decode. On entry *in_len and *out_len are the bytes available; on return, the bytes read and written. finish says
 * this call's input is the last: then a stream that hasn't ended is PK_LZMA_ERR_TRUNCATED. Once DONE or an error
 * is returned, every later call returns the same and uses nothing. After DONE, pk_lzma_total_in is the stream's
 * exact length (input after the end is handed back, not counted). */
int pk_lzma_decode(pk_lzma* d, const uint8_t* in, size_t* in_len, uint8_t* out, size_t* out_len, int finish);

/* The last error, naming what was wrong and the output offset; "" when there is none. */
const char* pk_lzma_message(const pk_lzma* d);
uint64_t pk_lzma_total_in(const pk_lzma* d);
uint64_t pk_lzma_total_out(const pk_lzma* d);
/* The stream's properties, once its header has been read (alone) or from the start (raw). */
int pk_lzma_props(const pk_lzma* d, unsigned* lc, unsigned* lp, unsigned* pb, uint32_t* dict, uint64_t* size);

/* One call for a whole alone stream in memory. Returns DONE or an error; *out_len is what was written. A stream
 * that would write more than out_cap is PK_LZMA_ERR_SIZE. */
int pk_lzma_decode_all(const uint8_t* in, size_t in_len, uint8_t* out, size_t out_cap, size_t* out_len,
                       uint32_t max_dict);

#ifdef __cplusplus
}
#endif
