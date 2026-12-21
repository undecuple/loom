// Entry of the lifted probe: at the scene level it runs the synthetic lift's first function on a zeroed context and
// writes the function count, the result and the expected result to the file named by PORT_GDEXT_PROBE.
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "gdextension_interface.h"
#include "ppu_recomp.h"

static void initialize(void *, GDExtensionInitializationLevel level) {
  if (level != GDEXTENSION_INITIALIZATION_SCENE) return;
  const char *out = std::getenv("PORT_GDEXT_PROBE");
  if (!out) return;
  static ppu_context ctx;
  std::memset(&ctx, 0, sizeof ctx);
  function_table[0].fn(&ctx);
  if (FILE *f = std::fopen(out, "w")) {
    std::fprintf(f, "functions=%llu gpr3=%llu expect=%llu\n", (unsigned long long)function_table_count,
                 (unsigned long long)ctx.gpr[3], (unsigned long long)synth_lift_expect());
    std::fclose(f);
  }
}

static void deinitialize(void *, GDExtensionInitializationLevel) {}

extern "C" __attribute__((visibility("default"))) GDExtensionBool PORT_ENTRY(
    GDExtensionInterfaceGetProcAddress, GDExtensionClassLibraryPtr, GDExtensionInitialization *init) {
  init->minimum_initialization_level = GDEXTENSION_INITIALIZATION_SCENE;
  init->userdata = nullptr;
  init->initialize = initialize;
  init->deinitialize = deinitialize;
  return 1;
}
