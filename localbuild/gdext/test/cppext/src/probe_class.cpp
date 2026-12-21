#include "probe_class.h"

#include <godot_cpp/core/class_db.hpp>

void PortProbeCpp::_bind_methods() {
  godot::ClassDB::bind_method(godot::D_METHOD("answer"), &PortProbeCpp::answer);
}

int PortProbeCpp::answer() const { return 42; }
