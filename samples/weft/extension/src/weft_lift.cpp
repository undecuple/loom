#include "weft_lift.h"

#include <cstring>

#include <godot_cpp/core/class_db.hpp>
#include <godot_cpp/variant/utility_functions.hpp>

#include "ppu_recomp.h"

using namespace godot;

void WeftLift::_bind_methods() {
  ClassDB::bind_method(D_METHOD("function_count"), &WeftLift::function_count);
  ClassDB::bind_method(D_METHOD("function_address", "index"), &WeftLift::function_address);
  ClassDB::bind_method(D_METHOD("call_function", "index", "x"), &WeftLift::call_function);
}

int64_t WeftLift::function_count() const { return (int64_t)function_table_count; }

int64_t WeftLift::function_address(int64_t index) const {
  if (index < 0 || (uint64_t)index >= function_table_count) return -1;
  return (int64_t)function_table[index].addr;
}

int64_t WeftLift::call_function(int64_t index, int64_t x) const {
  if (index < 0 || (uint64_t)index >= function_table_count) {
    UtilityFunctions::push_error("WeftLift: no lifted function ", index);
    return 0;
  }
  ppu_context ctx;
  std::memset(&ctx, 0, sizeof ctx);
  ctx.gpr[3] = (uint64_t)x;
  function_table[index].fn(&ctx);
  return (int64_t)ctx.gpr[3];
}
