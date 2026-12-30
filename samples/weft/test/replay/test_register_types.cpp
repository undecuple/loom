// The replay variant's entry: its one initializer registers the production classes through weft_register_classes(),
// then WeftReplayProbe. The player's register_types.cpp is not in this binary. Test only.
#include <gdextension_interface.h>

#include <godot_cpp/core/class_db.hpp>
#include <godot_cpp/core/defs.hpp>
#include <godot_cpp/godot.hpp>

#include "weft_classes.h"
#include "weft_replay_probe.h"

using namespace godot;

static void weft_replay_initialize(ModuleInitializationLevel level) {
  if (level != MODULE_INITIALIZATION_LEVEL_SCENE) return;
  weft_register_classes();
  GDREGISTER_CLASS(WeftReplayProbe);
}

static void weft_replay_terminate(ModuleInitializationLevel) {}

extern "C" {
GDExtensionBool GDE_EXPORT PORT_ENTRY(GDExtensionInterfaceGetProcAddress get_proc_address,
                                      GDExtensionClassLibraryPtr library, GDExtensionInitialization *initialization) {
  GDExtensionBinding::InitObject init(get_proc_address, library, initialization);
  init.register_initializer(weft_replay_initialize);
  init.register_terminator(weft_replay_terminate);
  init.set_minimum_library_initialization_level(MODULE_INITIALIZATION_LEVEL_SCENE);
  return init.init();
}
}
