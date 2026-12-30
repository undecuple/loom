#include "weft_replay_probe.h"

#include <godot_cpp/core/class_db.hpp>

using namespace godot;

void WeftReplayProbe::_bind_methods() {
  ClassDB::bind_method(D_METHOD("replay_step", "tick", "packet"), &WeftReplayProbe::replay_step);
  ClassDB::bind_method(D_METHOD("replay_reset"), &WeftReplayProbe::replay_reset);
  ClassDB::bind_method(D_METHOD("replay_next_tick"), &WeftReplayProbe::replay_next_tick);
  ClassDB::bind_method(D_METHOD("replay_error"), &WeftReplayProbe::replay_error);
}

WeftReplayProbe::WeftReplayProbe() { lift_.instantiate(); }

String WeftReplayProbe::replay_step(int64_t tick, const PackedByteArray &packet) {
  const WeftLift *lift = lift_.ptr();
  auto call = [lift](int64_t function, uint64_t x, uint64_t &y) {
    y = (uint64_t)lift->call_function(function, (int64_t)x);
    return true;
  };
  weft_replay::Record record;
  const weft_replay::Status status = weft_replay::step(state_, tick, packet.ptr(), (size_t)packet.size(),
                                                       lift->function_count(), call, record);
  if (status != weft_replay::Status::ok) {
    error_ = String(weft_replay::describe(status)) + " (tick " + String::num_int64(tick) + ", expected " +
             String::num_int64(state_.next) + ")";
    return String();
  }
  char line[96];
  weft_replay::format(record, line, sizeof line);
  error_ = String();
  return String(line);
}

void WeftReplayProbe::replay_reset() {
  state_ = weft_replay::State();
  error_ = String();
}

int64_t WeftReplayProbe::replay_next_tick() const { return state_.next; }

String WeftReplayProbe::replay_error() const { return error_; }
