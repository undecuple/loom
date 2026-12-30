// WeftReplayProbe: the test-only class of Weft's replay variant. replay_step runs one tick of the shared transition
// (weft_step.h) through the production WeftLift.call_function. It exists only in the test library that
// replay_variant.py builds from a separate source root; the player's extension never holds it.
#pragma once

#include <godot_cpp/classes/ref.hpp>
#include <godot_cpp/classes/ref_counted.hpp>
#include <godot_cpp/variant/packed_byte_array.hpp>
#include <godot_cpp/variant/string.hpp>

#include "weft_lift.h"
#include "weft_step.h"

class WeftReplayProbe : public godot::RefCounted {
  GDCLASS(WeftReplayProbe, godot::RefCounted)

  weft_replay::State state_;
  godot::Ref<WeftLift> lift_;
  godot::String error_;

protected:
  static void _bind_methods();

public:
  WeftReplayProbe();
  // One tick: returns its record ("tick function x y state signal"), or "" with replay_error() saying why.
  godot::String replay_step(int64_t tick, const godot::PackedByteArray &packet);
  void replay_reset();
  int64_t replay_next_tick() const;
  godot::String replay_error() const;
};
