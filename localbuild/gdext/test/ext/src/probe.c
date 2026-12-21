/* Synthetic probe extension: proves the template's library loads in the pinned Godot and can reach its interface.
 * At the scene level it writes the Godot version and a value from a C++ source to the file named by
 * PORT_GDEXT_PROBE. */
#include <stdio.h>
#include <stdlib.h>

#include "gdextension_interface.h"

#define STR2(x) #x
#define STR(x) STR2(x)

int probe_answer(void);

static GDExtensionInterfaceGetProcAddress get_proc;

static void initialize(void *userdata, GDExtensionInitializationLevel level) {
  (void)userdata;
  if (level != GDEXTENSION_INITIALIZATION_SCENE) return;
  const char *out = getenv("PORT_GDEXT_PROBE");
  if (!out) return;
  GDExtensionGodotVersion2 version = {0};
  GDExtensionInterfaceGetGodotVersion2 get_version =
      (GDExtensionInterfaceGetGodotVersion2)get_proc("get_godot_version2");
  if (get_version) get_version(&version);
  FILE *f = fopen(out, "w");
  if (!f) return;
  fprintf(f, "entry=%s godot=%u.%u.%u answer=%d\n", STR(PORT_ENTRY), version.major, version.minor, version.patch,
          probe_answer());
  fclose(f);
}

static void deinitialize(void *userdata, GDExtensionInitializationLevel level) {
  (void)userdata;
  (void)level;
}

__attribute__((visibility("default"))) GDExtensionBool PORT_ENTRY(GDExtensionInterfaceGetProcAddress p_get_proc,
                                                                  GDExtensionClassLibraryPtr p_library,
                                                                  GDExtensionInitialization *r_init) {
  (void)p_library;
  get_proc = p_get_proc;
  r_init->minimum_initialization_level = GDEXTENSION_INITIALIZATION_SCENE;
  r_init->userdata = NULL;
  r_init->initialize = initialize;
  r_init->deinitialize = deinitialize;
  return 1;
}
