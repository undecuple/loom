// Weft's extension entry; the symbol name comes from the template (PORT_ENTRY).
#include <gdextension_interface.h>

#include <godot_cpp/core/class_db.hpp>
#include <godot_cpp/core/defs.hpp>
#include <godot_cpp/godot.hpp>

#include "weft_lift.h"

using namespace godot;

static void weft_initialize(ModuleInitializationLevel level) {
  if (level != MODULE_INITIALIZATION_LEVEL_SCENE) return;
  GDREGISTER_CLASS(WeftLift);
}

static void weft_terminate(ModuleInitializationLevel) {}

extern "C" {
GDExtensionBool GDE_EXPORT PORT_ENTRY(GDExtensionInterfaceGetProcAddress get_proc_address,
                                      GDExtensionClassLibraryPtr library, GDExtensionInitialization *initialization) {
  GDExtensionBinding::InitObject init(get_proc_address, library, initialization);
  init.register_initializer(weft_initialize);
  init.register_terminator(weft_terminate);
  init.set_minimum_library_initialization_level(MODULE_INITIALIZATION_LEVEL_SCENE);
  return init.init();
}
}
