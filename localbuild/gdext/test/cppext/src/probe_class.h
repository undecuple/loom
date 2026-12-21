// A C++ class registered through godot-cpp: proves the pinned bindings build and bind methods.
#pragma once

#include <godot_cpp/classes/ref_counted.hpp>

class PortProbeCpp : public godot::RefCounted {
  GDCLASS(PortProbeCpp, godot::RefCounted)

 protected:
  static void _bind_methods();

 public:
  int answer() const;
};
