// WeftLift: the lifted code as a Godot class. Each call runs one lifted function on a fresh context with r3 = x and
// returns r3, the way a port's runtime calls into its lifted executable.
#pragma once

#include <godot_cpp/classes/ref_counted.hpp>

class WeftLift : public godot::RefCounted {
  GDCLASS(WeftLift, godot::RefCounted)

protected:
  static void _bind_methods();

public:
  int64_t function_count() const;
  int64_t function_address(int64_t index) const;
  int64_t call_function(int64_t index, int64_t x) const;
};
