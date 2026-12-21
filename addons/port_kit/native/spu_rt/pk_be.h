/* addons/port_kit/native/spu_rt/pk_be.h
 * Moved from kz3-godot port_kit/native (1d0f082) under MIT.
 *
 * Big-endian loads and stores for native job bodies: guest data (parameter blocks, buffers copied from guest memory)
 * is big-endian; bodies convert at the edge and compute in host order. Byte-wise, so any alignment works. */
#ifndef PK_BE_H
#define PK_BE_H

#include <stdint.h>
#include <string.h>

static inline uint16_t pk_be16(const void* p)
{
    const uint8_t* b = (const uint8_t*)p;
    return (uint16_t)((uint16_t)b[0] << 8 | b[1]);
}
static inline uint32_t pk_be32(const void* p)
{
    const uint8_t* b = (const uint8_t*)p;
    return (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
}
static inline uint64_t pk_be64(const void* p)
{
    const uint8_t* b = (const uint8_t*)p;
    return (uint64_t)pk_be32(b) << 32 | pk_be32(b + 4);
}
static inline void pk_put_be16(void* p, uint16_t v)
{
    uint8_t* b = (uint8_t*)p;
    b[0] = (uint8_t)(v >> 8);
    b[1] = (uint8_t)v;
}
static inline void pk_put_be32(void* p, uint32_t v)
{
    uint8_t* b = (uint8_t*)p;
    b[0] = (uint8_t)(v >> 24);
    b[1] = (uint8_t)(v >> 16);
    b[2] = (uint8_t)(v >> 8);
    b[3] = (uint8_t)v;
}
static inline void pk_put_be64(void* p, uint64_t v)
{
    pk_put_be32(p, (uint32_t)(v >> 32));
    pk_put_be32((uint8_t*)p + 4, (uint32_t)v);
}
/* n big-endian u32 words <-> host-order words (in place allowed). */
static inline void pk_be32_to_host(uint32_t* dst, const void* src, size_t n)
{
    const uint8_t* s = (const uint8_t*)src;
    for (size_t i = 0; i < n; i++) dst[i] = pk_be32(s + 4 * i);
}
static inline void pk_host_to_be32(void* dst, const uint32_t* src, size_t n)
{
    uint8_t* d = (uint8_t*)dst;
    for (size_t i = 0; i < n; i++) {
        const uint32_t v = src[i];
        pk_put_be32(d + 4 * i, v);
    }
}

#endif
