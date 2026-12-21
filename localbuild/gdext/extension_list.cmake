# Add ENTRY to the extension list at LIST once (cmake -DLIST=... -DENTRY=... -P extension_list.cmake).
# Godot loads the extensions named there at startup. The editor writes the file during an import; writing it here
# lets a build run the project (--script, exports, tests) without that import step.
set(lines "")
if(EXISTS "${LIST}")
  file(STRINGS "${LIST}" lines)
endif()
if(NOT ENTRY IN_LIST lines)
  file(APPEND "${LIST}" "${ENTRY}\n")
endif()
