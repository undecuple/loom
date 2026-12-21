# GDExtension build template for the route B ports: one shared library from an allow-listed set of sources.
#
# A port's local build configures this with its own names and lists; nothing here knows any title.
#
#   cmake -S localbuild/gdext -B BUILD -DPORT_NAME=myport -DPORT_SOURCE_ROOT=/abs/src \
#         -DPORT_SOURCES=/abs/sources.txt -DGODOT_INTERFACE_DIR=/abs/iface [-DPORT_PROJECT_DIR=/abs/godot-project]
#   cmake --build BUILD -j N
#
# PORT_SOURCES is the allow-list: one path per line, relative to PORT_SOURCE_ROOT; blank lines and "#" comments are
# ignored. Only listed files are compiled. Configuration fails when a listed file is missing, a path is absolute,
# has a ".." part, a backslash or a wildcard, is listed twice or is not a C or C++ source, and (PORT_STRICT_SOURCES,
# on by default) when the root holds a C or C++ source the list lacks, so nothing is compiled or left out unseen.
# Together with ci/guards/scrub.py --extra this keeps excluded code (interpreters, key handling) out of the build.
#
# Two ways to reach Godot:
# - C++ classes: GODOT_CPP_DIR, a godot-cpp checkout at the shared pin (the nix shell's $PORT_GODOT_CPP). The library
#   links godot::cpp, built for GODOT_API_VERSION (default 4.7) and, optionally, a build profile listing the classes
#   used. A git checkout at another commit than GODOT_CPP_COMMIT is refused.
# - The C interface only: GODOT_INTERFACE_DIR, holding gdextension_interface.h dumped from the pinned Godot:
#   (cd DIR && godot --headless --dump-gdextension-interface)
# With PORT_LIFT_DIR, generated lifted chunks (ppu_recomp_*.cpp) are built as their own library and linked in; see
# lifted.cmake for unity batches and memory-sized compile jobs, and measure.py for timing a build by phase.
# With PORT_PROJECT_DIR the build copies the library to PROJECT/bin, writes PROJECT/<name>.gdextension and lists it
# in PROJECT/.godot/extension_list.cfg, so an exported or --script run loads it without an editor import.
cmake_minimum_required(VERSION 3.20)
# clang is the ports' compiler. Without CC/CXX or -DCMAKE_*_COMPILER, use clang if found.
# On Windows that is clang-cl (the MSVC-compatible driver), for both languages.
if(CMAKE_HOST_WIN32)
  set(port_cc_name clang-cl)
  set(port_cxx_name clang-cl)
else()
  set(port_cc_name clang)
  set(port_cxx_name clang++)
endif()
if(NOT DEFINED CMAKE_C_COMPILER AND NOT DEFINED ENV{CC})
  find_program(PORT_FOUND_CLANG ${port_cc_name})
  if(PORT_FOUND_CLANG)
    set(CMAKE_C_COMPILER "${PORT_FOUND_CLANG}")
  endif()
endif()
if(NOT DEFINED CMAKE_CXX_COMPILER AND NOT DEFINED ENV{CXX})
  find_program(PORT_FOUND_CLANGXX ${port_cxx_name})
  if(PORT_FOUND_CLANGXX)
    set(CMAKE_CXX_COMPILER "${PORT_FOUND_CLANGXX}")
  endif()
endif()
project(port_gdext LANGUAGES C CXX)
option(PORT_REQUIRE_CLANG "fail unless the C and C++ compilers are clang" ON)
set(PORT_CLANG_MAJOR "$ENV{PORT_CLANG_MAJOR}" CACHE STRING "required clang major version (empty: any)")
if(PORT_REQUIRE_CLANG)
  foreach(lang C CXX)
    if(NOT CMAKE_${lang}_COMPILER_ID MATCHES "Clang")
      message(FATAL_ERROR "gdext: the ${lang} compiler is ${CMAKE_${lang}_COMPILER_ID}; the ports build with clang "
                          "(set PORT_REQUIRE_CLANG=OFF only where something needs another compiler)")
    endif()
    if(NOT PORT_CLANG_MAJOR STREQUAL "" AND NOT CMAKE_${lang}_COMPILER_VERSION MATCHES "^${PORT_CLANG_MAJOR}\\.")
      message(FATAL_ERROR "gdext: clang ${CMAKE_${lang}_COMPILER_VERSION}, but the pin is clang ${PORT_CLANG_MAJOR}")
    endif()
  endforeach()
endif()
message(STATUS "gdext: compilers ${CMAKE_C_COMPILER_ID} ${CMAKE_C_COMPILER_VERSION} / ${CMAKE_CXX_COMPILER_ID} ${CMAKE_CXX_COMPILER_VERSION}")

set(PORT_NAME "" CACHE STRING "library and extension name: letters, digits and underscores")
set(PORT_SOURCE_ROOT "" CACHE PATH "folder the allow-list's paths are relative to")
set(PORT_SOURCES "" CACHE FILEPATH "allow-list of sources, one relative path per line")
set(PORT_INCLUDE_DIRS "" CACHE STRING "extra include folders (a CMake list)")
set(PORT_DEFINES "" CACHE STRING "extra compile definitions (a CMake list)")
set(PORT_ENTRY "" CACHE STRING "entry symbol (default: <PORT_NAME>_init)")
set(PORT_PROJECT_DIR "" CACHE PATH "Godot project to install the extension into (optional)")
set(PORT_LIFT_DIR "" CACHE PATH "folder of lifted chunk files to build into the extension (optional, see lifted.cmake)")
set(GODOT_INTERFACE_DIR "" CACHE PATH "folder holding gdextension_interface.h from the pinned Godot (C interface only)")
set(GODOT_CPP_DIR "" CACHE PATH "godot-cpp checkout at the shared pin, for C++ classes")
set(GODOT_CPP_COMMIT "7d69bf214ce5f4bd2a75ce9047f606bdd536e679" CACHE STRING
    "the commit a git checkout in GODOT_CPP_DIR must be at; empty to skip the check")
set(GODOT_API_VERSION "4.7" CACHE STRING "the Godot API godot-cpp builds for")
set(GODOT_CPP_TARGET "template_release" CACHE STRING "godot-cpp target: template_release, template_debug or editor")
set(GODOT_CPP_PROFILE "" CACHE FILEPATH "optional godot-cpp build profile (JSON listing the classes used)")
set(GODOT_COMPATIBILITY_MINIMUM "4.7" CACHE STRING "compatibility_minimum written to the .gdextension file")
option(PORT_STRICT_SOURCES "fail when the source root holds C or C++ sources the allow-list lacks" ON)

foreach(required PORT_NAME PORT_SOURCE_ROOT PORT_SOURCES)
  if("${${required}}" STREQUAL "")
    message(FATAL_ERROR "gdext: ${required} is required")
  endif()
endforeach()
if(NOT PORT_NAME MATCHES "^[A-Za-z_][A-Za-z0-9_]*$")
  message(FATAL_ERROR "gdext: PORT_NAME must be letters, digits and underscores")
endif()
if(GODOT_CPP_DIR STREQUAL "" AND GODOT_INTERFACE_DIR STREQUAL "")
  message(FATAL_ERROR "gdext: set GODOT_CPP_DIR (C++ classes) or GODOT_INTERFACE_DIR (the C interface)")
endif()
if(NOT GODOT_INTERFACE_DIR STREQUAL "" AND NOT EXISTS "${GODOT_INTERFACE_DIR}/gdextension_interface.h")
  message(FATAL_ERROR "gdext: ${GODOT_INTERFACE_DIR}/gdextension_interface.h not found; dump it from the pinned Godot")
endif()
if(NOT GODOT_CPP_DIR STREQUAL "")
  if(NOT EXISTS "${GODOT_CPP_DIR}/CMakeLists.txt")
    message(FATAL_ERROR "gdext: ${GODOT_CPP_DIR} is not a godot-cpp checkout")
  endif()
  # A git checkout must be at the pin. A fetched source tree (the nix store, an offline bundle) has no .git; its
  # fetcher checks it by hash instead.
  if(EXISTS "${GODOT_CPP_DIR}/.git" AND NOT GODOT_CPP_COMMIT STREQUAL "")
    find_package(Git REQUIRED)
    execute_process(COMMAND "${GIT_EXECUTABLE}" -C "${GODOT_CPP_DIR}" rev-parse HEAD
                    OUTPUT_VARIABLE cpp_head OUTPUT_STRIP_TRAILING_WHITESPACE RESULT_VARIABLE git_status)
    if(NOT git_status EQUAL 0 OR NOT cpp_head STREQUAL GODOT_CPP_COMMIT)
      message(FATAL_ERROR "gdext: the godot-cpp checkout is at '${cpp_head}', not the pin ${GODOT_CPP_COMMIT}")
    endif()
  elseif(EXISTS "${GODOT_CPP_DIR}/.port-kit-stamp.json" AND NOT GODOT_CPP_COMMIT STREQUAL "")
    # A source archive installed by localbuild/toolchain: its stamp records the commit it was pinned at.
    file(READ "${GODOT_CPP_DIR}/.port-kit-stamp.json" cpp_stamp)
    string(JSON cpp_version ERROR_VARIABLE stamp_error GET "${cpp_stamp}" version)
    if(NOT cpp_version STREQUAL GODOT_CPP_COMMIT)
      message(FATAL_ERROR "gdext: the fetched godot-cpp is '${cpp_version}', not the pin ${GODOT_CPP_COMMIT}")
    endif()
  endif()
endif()
if(PORT_ENTRY STREQUAL "")
  set(PORT_ENTRY "${PORT_NAME}_init")
endif()
get_filename_component(source_root "${PORT_SOURCE_ROOT}" ABSOLUTE)

# Reproducible and private: the player's folders never reach the library. __FILE__ strings and debug paths under the
# build folder, the port's source, the lift and godot-cpp are rewritten to fixed names, so two builds from the same
# dump in different folders give the same bytes (localbuild/repro checks this).
set(path_maps "${CMAKE_BINARY_DIR}=build" "${source_root}=src")
if(NOT PORT_LIFT_DIR STREQUAL "")
  get_filename_component(lift_root "${PORT_LIFT_DIR}" ABSOLUTE)
  list(APPEND path_maps "${lift_root}=lift")
endif()
if(NOT GODOT_CPP_DIR STREQUAL "")
  get_filename_component(godot_cpp_root "${GODOT_CPP_DIR}" ABSOLUTE)
  list(APPEND path_maps "${godot_cpp_root}=godot-cpp")
endif()
foreach(map IN LISTS path_maps)
  if(CMAKE_CXX_COMPILER_FRONTEND_VARIANT STREQUAL "MSVC")
    add_compile_options("/clang:-ffile-prefix-map=${map}")
  else()
    add_compile_options("-ffile-prefix-map=${map}")
  endif()
endforeach()

# Optional line tables (-gline-tables-only), off by default: a crash then maps to the lifted line and the guest block
# (lift/ppu/crash_map.py). The path maps above keep the recorded file names relative (build/, src/, lift/).
set(PORT_LINE_TABLES "$ENV{PORT_LINE_TABLES}" CACHE BOOL "record line tables for crash mapping (lift/ppu/crash_map.py)")
if(PORT_LINE_TABLES)
  if(CMAKE_CXX_COMPILER_FRONTEND_VARIANT STREQUAL "MSVC")
    message(WARNING "gdext: PORT_LINE_TABLES is not supported with clang-cl yet; building without line tables")
  else()
    add_compile_options("-gline-tables-only")
    message(STATUS "gdext: line tables on (crash mapping)")
  endif()
endif()

# Optional compiler cache (ccache), off by default: PORT_COMPILER_CACHE=auto uses ccache from PATH, or give its path.
# ccache rewrites absolute paths under PORT_CCACHE_BASEDIR to relative ones and leaves the working folder out of the
# hash, so a clean rebuild, or a build in another work folder at the same depth, finds earlier objects.
set(PORT_COMPILER_CACHE "$ENV{PORT_COMPILER_CACHE}" CACHE STRING "compiler cache: empty or OFF, auto, or a ccache path")
set(PORT_CCACHE_BASEDIR "$ENV{PORT_CCACHE_BASEDIR}" CACHE PATH "ccache base_dir (default: the build folder's parent's parent)")
if(PORT_COMPILER_CACHE AND NOT PORT_COMPILER_CACHE STREQUAL "OFF")
  if(PORT_COMPILER_CACHE STREQUAL "auto")
    find_program(port_ccache ccache)
  elseif(EXISTS "${PORT_COMPILER_CACHE}")
    set(port_ccache "${PORT_COMPILER_CACHE}")
  else()
    message(FATAL_ERROR "gdext: PORT_COMPILER_CACHE ${PORT_COMPILER_CACHE} is not auto, OFF or an existing ccache")
  endif()
  if(port_ccache)
    set(cache_base "${PORT_CCACHE_BASEDIR}")
    if(cache_base STREQUAL "")
      get_filename_component(cache_base "${CMAKE_BINARY_DIR}/../.." ABSOLUTE)
    endif()
    set(launcher "${CMAKE_COMMAND}" -E env "CCACHE_BASEDIR=${cache_base}" CCACHE_NOHASHDIR=1 "${port_ccache}")
    set(CMAKE_C_COMPILER_LAUNCHER ${launcher})
    set(CMAKE_CXX_COMPILER_LAUNCHER ${launcher})
    message(STATUS "gdext: compiler cache on")
  else()
    message(STATUS "gdext: PORT_COMPILER_CACHE=auto, but no ccache on PATH; building without a cache")
  endif()
endif()

# The allow-list.
set(source_exts "c;cc;cpp;cxx")
file(STRINGS "${PORT_SOURCES}" lines)
set(sources "")
set(listed "")
set(line_no 0)
foreach(line IN LISTS lines)
  math(EXPR line_no "${line_no} + 1")
  string(REGEX REPLACE "#.*$" "" line "${line}")
  string(STRIP "${line}" path)
  if(path STREQUAL "")
    continue()
  endif()
  set(where "${PORT_SOURCES}:${line_no}: ${path}")
  if(IS_ABSOLUTE "${path}" OR path MATCHES "\\\\" OR path MATCHES "[*?[]")
    message(FATAL_ERROR "gdext: ${where}: paths are relative, with forward slashes and no wildcards")
  endif()
  if(path MATCHES "(^|/)\\.\\.?(/|$)" OR path MATCHES "//")
    message(FATAL_ERROR "gdext: ${where}: no \".\", \"..\" or empty parts")
  endif()
  string(REGEX MATCH "[^.]+$" ext "${path}")
  string(TOLOWER "${ext}" ext)
  if(NOT ext IN_LIST source_exts)
    message(FATAL_ERROR "gdext: ${where}: only C and C++ sources (.c .cc .cpp .cxx) are listed")
  endif()
  if(path IN_LIST listed)
    message(FATAL_ERROR "gdext: ${where}: listed twice")
  endif()
  if(NOT EXISTS "${source_root}/${path}" OR IS_DIRECTORY "${source_root}/${path}")
    message(FATAL_ERROR "gdext: ${where}: no such file under ${source_root}")
  endif()
  list(APPEND listed "${path}")
  list(APPEND sources "${source_root}/${path}")
endforeach()
if(NOT listed)
  message(FATAL_ERROR "gdext: ${PORT_SOURCES} lists no sources")
endif()
if(PORT_STRICT_SOURCES)
  file(GLOB_RECURSE present RELATIVE "${source_root}" LIST_DIRECTORIES false
       "${source_root}/*.c" "${source_root}/*.cc" "${source_root}/*.cpp" "${source_root}/*.cxx")
  set(unlisted "")
  foreach(path IN LISTS present)
    if(NOT path IN_LIST listed)
      list(APPEND unlisted "${path}")
    endif()
  endforeach()
  if(unlisted)
    list(SORT unlisted)
    string(REPLACE ";" ", " unlisted_text "${unlisted}")
    message(FATAL_ERROR "gdext: sources under ${source_root} not in the allow-list: ${unlisted_text}")
  endif()
endif()
list(LENGTH listed count)
message(STATUS "gdext: ${PORT_NAME}: ${count} allow-listed sources")

if(NOT GODOT_CPP_DIR STREQUAL "")
  set(GODOTCPP_API_VERSION "${GODOT_API_VERSION}" CACHE STRING "" FORCE)
  set(GODOTCPP_TARGET "${GODOT_CPP_TARGET}" CACHE STRING "" FORCE)
  if(NOT GODOT_CPP_PROFILE STREQUAL "")
    set(GODOTCPP_BUILD_PROFILE "${GODOT_CPP_PROFILE}" CACHE FILEPATH "" FORCE)
  endif()
  # Bindings are generated into the build folder, so a read-only checkout (the nix store) works.
  add_subdirectory("${GODOT_CPP_DIR}" godot-cpp EXCLUDE_FROM_ALL)
endif()

add_library(${PORT_NAME} SHARED ${sources})
if(NOT GODOT_CPP_DIR STREQUAL "")
  target_link_libraries(${PORT_NAME} PRIVATE godot::cpp)
endif()
if(NOT GODOT_INTERFACE_DIR STREQUAL "")
  target_include_directories(${PORT_NAME} PRIVATE "${GODOT_INTERFACE_DIR}")
endif()
if(NOT PORT_LIFT_DIR STREQUAL "")
  include("${CMAKE_CURRENT_SOURCE_DIR}/lifted.cmake")
  port_add_lift(${PORT_NAME})
endif()
target_include_directories(${PORT_NAME} PRIVATE ${PORT_INCLUDE_DIRS})
target_compile_definitions(${PORT_NAME} PRIVATE PORT_ENTRY=${PORT_ENTRY} ${PORT_DEFINES})
set_target_properties(${PORT_NAME} PROPERTIES
  C_STANDARD 11 CXX_STANDARD 17 C_VISIBILITY_PRESET hidden CXX_VISIBILITY_PRESET hidden
  VISIBILITY_INLINES_HIDDEN ON POSITION_INDEPENDENT_CODE ON)
# Every symbol must resolve at link time, on each platform's linker (link.exe and lld-link already insist).
if(APPLE)
  target_link_options(${PORT_NAME} PRIVATE -Wl,-undefined,error)
elseif(NOT CMAKE_C_SIMULATE_ID STREQUAL "MSVC" AND CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
  target_link_options(${PORT_NAME} PRIVATE -Wl,--no-undefined)
endif()
# Optional, off by default: list every link error, not lld's first 20. For a pass that collects the undefined
# symbols (placeholders for what isn't native yet), so one link shows them all.
set(PORT_LINK_ALL_ERRORS "$ENV{PORT_LINK_ALL_ERRORS}" CACHE BOOL "report every link error (lld --error-limit=0)")
if(PORT_LINK_ALL_ERRORS)
  include(CheckLinkerFlag)
  check_linker_flag(CXX "-Wl,--error-limit=0" port_link_error_limit)
  if(port_link_error_limit)
    target_link_options(${PORT_NAME} PRIVATE -Wl,--error-limit=0)
    message(STATUS "gdext: every link error reported")
  else()
    message(WARNING "gdext: PORT_LINK_ALL_ERRORS: this linker has no --error-limit (GNU ld lists every undefined symbol anyway)")
  endif()
endif()

# The extension file, and installation into a Godot project. The library is named as the platform names shared
# libraries (libX.so, libX.dylib, X.dll); the .gdextension file lists it under the platform's feature tags.
set(PORT_LIB_FILE "${CMAKE_SHARED_LIBRARY_PREFIX}${PORT_NAME}${CMAKE_SHARED_LIBRARY_SUFFIX}")
string(TOLOWER "${CMAKE_SYSTEM_PROCESSOR}" port_cpu)
if(port_cpu MATCHES "^(x86_64|amd64|x64)$")
  set(port_arch x86_64)
elseif(port_cpu MATCHES "^(aarch64|arm64)$")
  set(port_arch arm64)
else()
  message(FATAL_ERROR "gdext: unsupported processor '${CMAKE_SYSTEM_PROCESSOR}'")
endif()
if(APPLE)
  set(PORT_GDEXT_KEY "macos")
elseif(WIN32)
  set(PORT_GDEXT_KEY "windows.${port_arch}")
else()
  set(PORT_GDEXT_KEY "linux.${port_arch}")
endif()
configure_file("${CMAKE_CURRENT_SOURCE_DIR}/port.gdextension.in" "${CMAKE_CURRENT_BINARY_DIR}/${PORT_NAME}.gdextension" @ONLY)
if(NOT PORT_PROJECT_DIR STREQUAL "")
  if(NOT EXISTS "${PORT_PROJECT_DIR}/project.godot")
    message(FATAL_ERROR "gdext: ${PORT_PROJECT_DIR} has no project.godot")
  endif()
  add_custom_command(TARGET ${PORT_NAME} POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E make_directory "${PORT_PROJECT_DIR}/bin" "${PORT_PROJECT_DIR}/.godot"
    COMMAND ${CMAKE_COMMAND} -E copy "$<TARGET_FILE:${PORT_NAME}>" "${PORT_PROJECT_DIR}/bin/${PORT_LIB_FILE}"
    COMMAND ${CMAKE_COMMAND} -E copy "${CMAKE_CURRENT_BINARY_DIR}/${PORT_NAME}.gdextension" "${PORT_PROJECT_DIR}/"
    COMMAND ${CMAKE_COMMAND} -DLIST=${PORT_PROJECT_DIR}/.godot/extension_list.cfg
            -DENTRY=res://${PORT_NAME}.gdextension -P "${CMAKE_CURRENT_SOURCE_DIR}/extension_list.cmake"
    COMMENT "gdext: installing ${PORT_NAME} into ${PORT_PROJECT_DIR}"
    VERBATIM)
endif()
