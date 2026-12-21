// Entry point of the godot-cpp probe; the symbol name comes from the template (PORT_ENTRY).
#include <gdextension_interface.h>

#include <godot_cpp/core/class_db.hpp>
#include <godot_cpp/core/defs.hpp>
#include <godot_cpp/godot.hpp>

#include "probe_class.h"
#include "rd_target.h"

using namespace godot;

static void probe_initialize(ModuleInitializationLevel level) {
  if (level != MODULE_INITIALIZATION_LEVEL_SCENE) return;
  GDREGISTER_CLASS(PortProbeCpp);
  GDREGISTER_CLASS(PortRdTarget);
}

static void probe_terminate(ModuleInitializationLevel level) { (void)level; }

extern "C" {
GDExtensionBool GDE_EXPORT PORT_ENTRY(GDExtensionInterfaceGetProcAddress get_proc_address,
                                      GDExtensionClassLibraryPtr library, GDExtensionInitialization *initialization) {
  GDExtensionBinding::InitObject init(get_proc_address, library, initialization);
  init.register_initializer(probe_initialize);
  init.register_terminator(probe_terminate);
  init.set_minimum_library_initialization_level(MODULE_INITIALIZATION_LEVEL_SCENE);
  return init.init();
}
}
