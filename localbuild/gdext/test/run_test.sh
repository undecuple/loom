#!/usr/bin/env bash
# End-to-end test of localbuild/gdext: dump the interface from the pinned Godot, configure and build the synthetic
# probe extension (C interface) and a C++ class through the pinned godot-cpp, install each into a project and run
# it; plus negative controls for the allow-list and the godot-cpp pin.
# Run inside the nix shell: nix develop ./nix -c localbuild/gdext/test/run_test.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
kit=$(dirname "$here")
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
export XDG_DATA_HOME=$out/data XDG_CONFIG_HOME=$out/config XDG_CACHE_HOME=$out/cache
fail() { echo "gdext test: FAIL: $*" >&2; exit 1; }

echo "== interface"
mkdir -p "$out/iface"
(cd "$out/iface" && godot --headless --dump-gdextension-interface >/dev/null 2>&1)
[[ -s $out/iface/gdextension_interface.h ]] || fail "no interface header dumped"

cp -r "$here/ext" "$out/ext"
cp -r "$here/project" "$out/project"
configure() {  # configure BUILD_DIR [extra -D...]
  local build=$1; shift
  cmake -S "$kit" -B "$build" -DPORT_NAME=probe -DPORT_SOURCE_ROOT="$out/ext/src" -DPORT_SOURCES="$out/ext/sources.txt" \
    -DGODOT_INTERFACE_DIR="$out/iface" "$@" >"$build.log" 2>&1
}

echo "== build and install"
configure "$out/build" -DPORT_PROJECT_DIR="$out/project" || { cat "$out/build.log"; fail "configure"; }
cmake --build "$out/build" -j 4 >"$out/build/make.log" 2>&1 || { cat "$out/build/make.log"; fail "build"; }
grep -q "2 allow-listed sources" "$out/build.log" || fail "configure did not report the allow-list"
[[ -f $out/project/bin/libprobe.so && -f $out/project/probe.gdextension ]] || fail "not installed"
grep -qx "res://probe.gdextension" "$out/project/.godot/extension_list.cfg" || fail "extension list not written"
cmake --build "$out/build" >/dev/null 2>&1
[[ $(grep -c . "$out/project/.godot/extension_list.cfg") == 1 ]] || fail "a rebuild listed the extension twice"
nm -D --defined-only "$out/project/bin/libprobe.so" | grep -q " T probe_init$" || fail "entry symbol not exported"
nm -D --defined-only "$out/project/bin/libprobe.so" | grep -q "probe_answer" && fail "internal symbol exported"

echo "== load in Godot (no editor import)"
PORT_GDEXT_PROBE=$out/probe.txt godot --headless --path "$out/project" --script res://quit.gd >"$out/run.log" 2>&1 \
  || { cat "$out/run.log"; fail "godot run"; }
grep -q 'res://probe.gdextension' "$out/run.log" || { cat "$out/run.log"; fail "extension not reported as loaded"; }
want="entry=probe_init godot=${PORT_GODOT_VERSION:-4.7.2} answer=42"
[[ $(<"$out/probe.txt") == "$want" ]] || fail "probe wrote '$(<"$out/probe.txt")', expected '$want'"
echo "ok: $want"

echo "== negative controls"
expect_refused() {  # name, then a setup command that breaks the copy; configure must fail with the message
  local name=$1 message=$2; shift 2
  rm -rf "$out/ext"; cp -r "$here/ext" "$out/ext"
  "$@"
  configure "$out/bad-$name" && fail "$name was accepted"
  # CMake wraps long messages; fold the log onto one line before matching.
  tr -s '\n ' '  ' <"$out/bad-$name.log" | grep -qF -- "$message" || { cat "$out/bad-$name.log"; fail "$name: wrong message"; }
}
expect_refused unlisted "not in the allow-list: extra/sneak.c" \
  bash -c "mkdir -p '$out/ext/src/extra' && echo 'int sneak;' > '$out/ext/src/extra/sneak.c'"
expect_refused missing "no such file" bash -c "echo gone.c >> '$out/ext/sources.txt'"
expect_refused parent "no \".\", \"..\"" bash -c "echo ../probe.c >> '$out/ext/sources.txt'"
expect_refused absolute "paths are relative" bash -c "echo /etc/hosts.c >> '$out/ext/sources.txt'"
expect_refused wildcard "no wildcards" bash -c "echo '*.c' >> '$out/ext/sources.txt'"
expect_refused twice "listed twice" bash -c "echo probe.c >> '$out/ext/sources.txt'"
expect_refused header "only C and C++ sources" bash -c "touch '$out/ext/src/x.h' && echo x.h >> '$out/ext/sources.txt'"
rm -rf "$out/ext"; cp -r "$here/ext" "$out/ext"
configure "$out/bad-name" -DPORT_NAME="bad name" && fail "a bad PORT_NAME was accepted"
tr -s '\n ' '  ' <"$out/bad-name.log" | grep -qF "PORT_NAME must be" || fail "bad name: wrong message"
mkdir -p "$out/ext/src/extra" && echo 'int sneak;' > "$out/ext/src/extra/sneak.c"
configure "$out/loose" -DPORT_STRICT_SOURCES=OFF || fail "PORT_STRICT_SOURCES=OFF still refused an unlisted file"
echo "ok: the allow-list refused every bad case"

echo "== compiler: clang required"
grep -q "gdext: compilers Clang" "$out/build.log" || fail "the default build did not use clang"
command -v gcc >/dev/null && {
  cmake -S "$kit" -B "$out/gcc" -DCMAKE_C_COMPILER=gcc -DCMAKE_CXX_COMPILER=g++ -DPORT_NAME=probe \
    -DPORT_SOURCE_ROOT="$here/ext/src" -DPORT_SOURCES="$here/ext/sources.txt" -DGODOT_INTERFACE_DIR="$out/iface" \
    >"$out/gcc.log" 2>&1 && fail "a gcc build was accepted with PORT_REQUIRE_CLANG on"
  tr -s '\n ' '  ' <"$out/gcc.log" | grep -qF "the ports build with clang" || { cat "$out/gcc.log"; fail "gcc: wrong message"; }
  cmake -S "$kit" -B "$out/gcc-ok" -DCMAKE_C_COMPILER=gcc -DCMAKE_CXX_COMPILER=g++ -DPORT_REQUIRE_CLANG=OFF \
    -DPORT_NAME=probe -DPORT_SOURCE_ROOT="$here/ext/src" -DPORT_SOURCES="$here/ext/sources.txt" \
    -DGODOT_INTERFACE_DIR="$out/iface" >"$out/gcc-ok.log" 2>&1 || fail "PORT_REQUIRE_CLANG=OFF still refused gcc"
  cmake -S "$kit" -B "$out/clang-pin" -DPORT_CLANG_MAJOR=7 -DPORT_NAME=probe -DPORT_SOURCE_ROOT="$here/ext/src" \
    -DPORT_SOURCES="$here/ext/sources.txt" -DGODOT_INTERFACE_DIR="$out/iface" >"$out/clang-pin.log" 2>&1 \
    && fail "a clang off the pinned major was accepted"
  echo "ok: clang by default; gcc refused unless PORT_REQUIRE_CLANG=OFF; the major is pinned"
}

echo "== godot-cpp (pinned, API 4.7)"
[[ -d ${PORT_GODOT_CPP:-} ]] || fail "PORT_GODOT_CPP is not set; run inside the nix shell"
rm -rf "$out/project"; cp -r "$here/project" "$out/project"
cmake -S "$kit" -B "$out/cpp" -DPORT_NAME=probecpp -DPORT_SOURCE_ROOT="$here/cppext/src" \
  -DPORT_SOURCES="$here/cppext/sources.txt" -DGODOT_CPP_DIR="$PORT_GODOT_CPP" \
  -DGODOT_CPP_PROFILE="$here/cppext/profile.json" -DPORT_PROJECT_DIR="$out/project" >"$out/cpp.log" 2>&1 \
  || { cat "$out/cpp.log"; fail "godot-cpp configure"; }
cmake --build "$out/cpp" -j "${PORT_GDEXT_JOBS:-4}" >"$out/cpp/make.log" 2>&1 || { tail -30 "$out/cpp/make.log"; fail "godot-cpp build"; }
godot --headless --path "$out/project" --script res://cpp.gd >"$out/cpp-run.log" 2>&1 || { cat "$out/cpp-run.log"; fail "godot-cpp run"; }
grep -q "gdext cpp probe: answer=42" "$out/cpp-run.log" || { cat "$out/cpp-run.log"; fail "the C++ class did not answer"; }
echo "ok: PortProbeCpp.answer() = 42 through godot-cpp"

echo "== native render target on the main RenderingDevice, through Texture2DRD (Forward+ on lavapipe)"
capture=$(cd "$kit/../../capture" && pwd)
view=(--path "$out/project" --display-driver x11 --audio-driver Dummy --windowed --resolution 640x360 --fixed-fps 60)
"$capture/run.sh" --vulkan --size 800x600 --timeout 120 -- godot "${view[@]}" --rendering-driver vulkan \
  --rendering-method forward_plus --script "$capture/frames.gd" -- --scene res://rdcpp.tscn --out "$out/rd" \
  --frames 5,30 >"$out/rd.log" 2>&1 || { cat "$out/rd.log"; fail "native render target run"; }
flat=(--min-colors 1 --min-stddev 0)
python3 "$capture/checks.py" "$out/rd/frame_00005.png" "${flat[@]}" --expect all:0,0,640,360=#d04040 >"$out/rd-check.log" \
  && python3 "$capture/checks.py" "$out/rd/frame_00030.png" "${flat[@]}" --expect all:0,0,640,360=#4060d0 >>"$out/rd-check.log" \
  || { cat "$out/rd-check.log"; fail "the native target's clear colours did not reach the screen"; }
grep -q '"renderer": "forward_plus"' "$out/rd/frames.json" && grep -q '"adapter": "llvmpipe' "$out/rd/frames.json" \
  || fail "native render target: not Forward+ on Mesa software rendering"
grep -qE "rdcpp: frame 30 presented=30 rejected=0" "$out/rd.log" || { cat "$out/rd.log"; fail "frames presented or rejected"; }
"$capture/run.sh" --size 800x600 --timeout 120 -- godot "${view[@]}" --rendering-method gl_compatibility \
  --script "$capture/frames.gd" -- --scene res://rdcpp.tscn --out "$out/rd-compat" --frames 12 >"$out/rd-compat.log" 2>&1 \
  || { cat "$out/rd-compat.log"; fail "native render target, Compatibility run"; }
grep -qE "rdcpp: frame 10 presented=0 rejected=10" "$out/rd-compat.log" || { cat "$out/rd-compat.log"; fail "Compatibility should reject every frame"; }
echo "ok: PortRdTarget presented 30 of 30 frames (clear colour switch captured); Compatibility rejected all"

echo "== godot-cpp pin check"
git init -q "$out/othercpp" && touch "$out/othercpp/CMakeLists.txt"
git -C "$out/othercpp" -c user.name=t -c user.email=t@t commit -q --allow-empty -m other
cmake -S "$kit" -B "$out/badcpp" -DPORT_NAME=probecpp -DPORT_SOURCE_ROOT="$here/cppext/src" \
  -DPORT_SOURCES="$here/cppext/sources.txt" -DGODOT_CPP_DIR="$out/othercpp" >"$out/badcpp.log" 2>&1 \
  && fail "a godot-cpp checkout off the pin was accepted"
tr -s '\n ' '  ' <"$out/badcpp.log" | grep -qF "not the pin" || { cat "$out/badcpp.log"; fail "pin check: wrong message"; }
cmake -S "$kit" -B "$out/nogodot" -DPORT_NAME=x -DPORT_SOURCE_ROOT="$here/ext/src" \
  -DPORT_SOURCES="$here/ext/sources.txt" >"$out/nogodot.log" 2>&1 && fail "configured with neither godot-cpp nor the interface"
echo "ok: off-pin checkout and missing Godot refused"

echo "== lifted code (synthetic lift: OBJECT library, loaded in Godot)"
python3 "$here/synth_lift.py" "$out/lift" --functions 3000 --chunks 6 >"$out/synth.log"
expect=$(sed -n 's/.*expect gpr\[3\] = \([0-9]*\).*/\1/p' "$out/synth.log")
rm -rf "$out/project"; cp -r "$here/project" "$out/project"
lift_args=(-DPORT_NAME=liftprobe -DPORT_SOURCE_ROOT="$here/liftext/src" -DPORT_SOURCES="$here/liftext/sources.txt"
           -DGODOT_INTERFACE_DIR="$out/iface" -DPORT_LIFT_DIR="$out/lift")
python3 "$kit/measure.py" "$out/lift-obj" --json "$out/lift-obj.json" -- "${lift_args[@]}" \
  -DPORT_PROJECT_DIR="$out/project" >"$out/measure.log" 2>&1 || { cat "$out/measure.log"; fail "lifted OBJECT build"; }
grep -q "7 chunk files as a OBJECT library" "$out/lift-obj/measure-configure.log" || fail "the lift was not picked up"
python3 - "$out/lift-obj.json" <<'PYCHECK' || fail "measure.py report"
import json, sys
r = json.load(open(sys.argv[1]))
assert [p["phase"] for p in r["phases"]] == ["configure", "compile lift", "compile rest and link"], r
assert all(p["status"] == 0 and p["seconds"] >= 0 for p in r["phases"]), r
assert r["phases"][1]["peak_total_mb"] > 0 and r["library_mb"] > 0, r
PYCHECK
PORT_GDEXT_PROBE=$out/lift.txt godot --headless --path "$out/project" --script res://quit.gd >"$out/lift-run.log" 2>&1 \
  || { cat "$out/lift-run.log"; fail "godot run with the lift"; }
[[ $(<"$out/lift.txt") == "functions=3000 gpr3=$expect expect=$expect" ]] \
  || fail "lifted code gave '$(<"$out/lift.txt")', expected gpr3=$expect"
echo "ok: 3000 lifted functions linked and run in Godot (gpr3=$expect)"

echo "== lifted code: STATIC with unity batches"
cmake -G Ninja -S "$kit" -B "$out/lift-static" "${lift_args[@]}" -DPORT_LIFT_KIND=STATIC -DPORT_LIFT_UNITY=3 \
  -DPORT_LIFT_JOBS=2 >"$out/lift-static.log" 2>&1 || { cat "$out/lift-static.log"; fail "STATIC configure"; }
grep -q "STATIC library, unity batches of 3, 2 jobs" "$out/lift-static.log" || fail "STATIC settings not applied"
cmake --build "$out/lift-static" >"$out/lift-static/make.log" 2>&1 || { tail -20 "$out/lift-static/make.log"; fail "STATIC build"; }
nm -D --defined-only "$out/lift-static/libliftprobe.so" | grep -q " T liftprobe_init$" || fail "STATIC: entry missing"
nm -D --defined-only "$out/lift-static/libliftprobe.so" | grep -q "func_" && fail "lifted functions exported"
echo "ok: STATIC with unity batches links; lifted symbols stay hidden"

echo "== lifted code: line tables and crash mapping"
python3 "$here/synth_lift.py" "$out/lift-small" --functions 200 --chunks 2 >/dev/null
lines_args=("${lift_args[@]/$out\/lift/$out/lift-small}")
cmake -S "$kit" -B "$out/lift-lines" "${lines_args[@]}" -DPORT_LINE_TABLES=ON >"$out/lift-lines.log" 2>&1 \
  || { cat "$out/lift-lines.log"; fail "line tables configure"; }
grep -q "line tables on" "$out/lift-lines.log" || fail "PORT_LINE_TABLES not applied"
cmake --build "$out/lift-lines" -j 4 >"$out/lift-lines/make.log" 2>&1 || { tail -20 "$out/lift-lines/make.log"; fail "line tables build"; }
lines_lib="$out/lift-lines/libliftprobe.so"
llvm-objdump -h "$lines_lib" | grep -q " .debug_line " || fail "no .debug_line section"
llvm-objdump -h "$out/lift-static/libliftprobe.so" | grep -q " .debug_line " && fail "line tables without PORT_LINE_TABLES"
grep -qaF "$out" "$lines_lib" && fail "a build path is in the library with line tables"
off=$(llvm-nm --defined-only --demangle "$lines_lib" | awk '$3 ~ /^func_00010040(\(|$)/ { print $1 }')
[[ -n $off ]] || fail "func_00010040 not in the symbol table"
python3 "$kit/../../lift/ppu/crash_map.py" --lib "$lines_lib" --lift "$out/lift-small" \
  "libliftprobe.so+0x$(printf %x $(( 0x$off + 8 )))" >"$out/crash-map.txt" || { cat "$out/crash-map.txt"; fail "crash_map"; }
grep -q -- "-> guest function 0x00010040, block 0x00010040 (+" "$out/crash-map.txt" \
  || { cat "$out/crash-map.txt"; fail "crash_map did not reach the guest block"; }
echo "ok: line tables recorded with relative names; a lifted frame maps to guest function 0x00010040 and its block"

echo "== lifted code: the lifter's runtime headers, and every link error"
python3 "$here/synth_lift.py" "$out/lift-rt" --functions 40 --chunks 1 >/dev/null
python3 - "$out/lift-rt" <<'PYRT'
import pathlib, sys
for c in pathlib.Path(sys.argv[1]).glob("ppu_recomp_0*.cpp"):    # as the lifter writes them: both runtime headers
    c.write_text('#include "ppu_vmx.h"\n#include "ppu_setjmp.h"\n' + c.read_text())
PYRT
rt_args=("${lift_args[@]/$out\/lift/$out/lift-rt}")
cmake -S "$kit" -B "$out/lift-rt-build" "${rt_args[@]}" -DPORT_LINE_TABLES=ON >"$out/lift-rt.log" 2>&1 \
  || { cat "$out/lift-rt.log"; fail "runtime headers configure"; }
cmake --build "$out/lift-rt-build" -j 4 >"$out/lift-rt-build/make.log" 2>&1 \
  || { grep -m5 error "$out/lift-rt-build/make.log"; fail "chunks including ppu_vmx.h and ppu_setjmp.h did not build"; }
runtime_dir=$(cd "$kit/../../lift/ppu/ps3recomp/runtime/ppu" && pwd)
grep -qaF "$runtime_dir" "$out/lift-rt-build/libliftprobe.so" && fail "the runtime headers' path is in the library"
mkdir -p "$out/no-runtime"
cmake -S "$kit" -B "$out/bad-runtime" "${rt_args[@]}" -DPORT_LIFT_RUNTIME_DIR="$out/no-runtime" >"$out/bad-runtime.log" 2>&1 \
  && fail "a runtime folder without the headers was accepted"
tr -s '\n ' '  ' <"$out/bad-runtime.log" | grep -qF "has no ppu_vmx.h" || fail "missing runtime headers: wrong message"
python3 - "$out/lift-rt/ppu_recomp_099.cpp" <<'PYUNDEF'
import sys                                       # 30 calls to functions nothing defines: the placeholder pass's case
calls = [f"port_missing_{i:02d}" for i in range(30)]
open(sys.argv[1], "w").write('#include "ppu_recomp.h"\n' + "".join(f'extern "C" void {c}();\n' for c in calls)
                             + "void port_calls_missing() {\n" + "".join(f"    {c}();\n" for c in calls) + "}\n")
PYUNDEF
undefined_named() { # build dir, extra cmake args...: configure, build (which must fail), count the names reported
  local dir="$1"; shift
  cmake -S "$kit" -B "$dir" "${rt_args[@]}" "$@" >"$dir.cfg" 2>&1 || { cat "$dir.cfg"; fail "configure $dir"; }
  cmake --build "$dir" -j 4 >"$dir.log" 2>&1 && fail "a library with undefined symbols linked"
  grep -o "port_missing_[0-9][0-9]" "$dir.log" | sort -u | wc -l
}
lld=(-DCMAKE_SHARED_LINKER_FLAGS=-fuse-ld=lld -DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=lld)
[[ $(undefined_named "$out/undef-lld" "${lld[@]}") -lt 30 ]] || fail "lld listed all 30 without PORT_LINK_ALL_ERRORS (control)"
[[ $(undefined_named "$out/undef-lld-all" "${lld[@]}" -DPORT_LINK_ALL_ERRORS=ON) -eq 30 ]] \
  || fail "PORT_LINK_ALL_ERRORS: lld did not list all 30 undefined symbols"
grep -q "every link error reported" "$out/undef-lld-all.cfg" || fail "PORT_LINK_ALL_ERRORS not applied"
[[ $(undefined_named "$out/undef-default") -eq 30 ]] || fail "the default linker did not list all 30 undefined symbols"
echo "ok: chunks build against the pinned runtime headers (path mapped; a folder without them refused);"
echo "    lld lists all 30 undefined symbols only with PORT_LINK_ALL_ERRORS, the default linker always"

echo "== lifted code: refusals"
mkdir -p "$out/emptylift"
cmake -S "$kit" -B "$out/bad-lift1" "${lift_args[@]/$out\/lift/$out/emptylift}" >"$out/bad-lift1.log" 2>&1 \
  && fail "an empty lift folder was accepted"
tr -s '\n ' '  ' <"$out/bad-lift1.log" | grep -qF "no ppu_recomp_*.cpp" || fail "empty lift: wrong message"
cmake -S "$kit" -B "$out/bad-lift2" "${lift_args[@]}" -DPORT_LIFT_KIND=SHARED >"$out/bad-lift2.log" 2>&1 \
  && fail "PORT_LIFT_KIND=SHARED was accepted"
cmake -S "$kit" -B "$out/bad-lift3" "${lift_args[@]}" -DPORT_LIFT_JOBS=many >"$out/bad-lift3.log" 2>&1 \
  && fail "a non-numeric PORT_LIFT_JOBS was accepted"
echo "ok: empty lift folder, bad kind and bad job count refused"
echo "gdext test: PASS"
