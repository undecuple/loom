// Weft replay's transition: one tick of the fixed 120-tick fixture, free of Godot types. The lifted function is
// injected (`call`), so the transition holds no lifted code and no copy of what the functions compute. Test only:
// this folder is never part of a player build.
//
// Per tick t with the 9-byte packet b0..b8 (arithmetic modulo 2^64):
//   x = state + t;  x = 257 * x + b  for each byte b
//   y = r3 after function t % 8 runs on a zeroed context with r3 = x
//   state = 33 * state + y + t;  signal = y & 0xFFFF
// A call out of order, a packet of another size or a lift with another function count is refused with a status,
// and the state stays as it was. The status is kept apart from the result, because a zero result is valid.
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstdio>

namespace weft_replay {

constexpr int64_t kTicks = 120;
constexpr int64_t kFunctions = 8;
constexpr size_t kPacket = 9;

enum class Status { ok, sequence, packet, functions, call };

struct State {
  uint64_t state = 0;
  int64_t next = 0;
};

struct Record {
  int64_t tick = 0, function = 0;
  uint64_t x = 0, y = 0, state = 0;
  uint32_t signal = 0;
};

// call(function, x, y) runs lifted function `function` with r3 = x and sets y to r3 on return; false on failure.
template <class Call>
Status step(State &s, int64_t tick, const uint8_t *packet, size_t size, int64_t functions, Call &&call, Record &out) {
  if (tick != s.next || tick >= kTicks) return Status::sequence;
  if (size != kPacket) return Status::packet;
  if (functions != kFunctions) return Status::functions;
  uint64_t x = s.state + (uint64_t)tick;
  for (size_t i = 0; i < size; ++i) x = UINT64_C(257) * x + packet[i];
  const int64_t function = tick % kFunctions;
  uint64_t y = 0;
  if (!call(function, x, y)) return Status::call;
  s.state = UINT64_C(33) * s.state + y + (uint64_t)tick;
  s.next = tick + 1;
  out.tick = tick;
  out.function = function;
  out.x = x;
  out.y = y;
  out.state = s.state;
  out.signal = (uint32_t)(y & 0xFFFF);
  return Status::ok;
}

// "tick function x y state signal": decimal, decimal, then lowercase hex of widths 16, 16, 16 and 4.
inline int format(const Record &r, char *buf, size_t size) {
  return std::snprintf(buf, size, "%lld %lld %016llx %016llx %016llx %04x", (long long)r.tick, (long long)r.function,
                       (unsigned long long)r.x, (unsigned long long)r.y, (unsigned long long)r.state,
                       (unsigned)r.signal);
}

inline const char *describe(Status status) {
  switch (status) {
    case Status::ok: return "ok";
    case Status::sequence: return "sequence error: not the next tick";
    case Status::packet: return "packet error: a packet is 9 bytes";
    case Status::functions: return "fixture error: the lift does not have 8 functions";
    case Status::call: return "call error: the lifted function failed";
  }
  return "unknown status";
}

}  // namespace weft_replay
