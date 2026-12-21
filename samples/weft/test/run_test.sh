#!/usr/bin/env bash
# End-to-end test of Weft, Loom's sample title: the whole player path from a synthetic disc to a running Godot scene,
# and the refusals a player can meet on the way. Synthetic data only.
# Run inside the Loom shell: nix develop ./nix -c samples/weft/test/run_test.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
weft=$(dirname "$here")
loom=$(cd "$weft/../.." && pwd)
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
export XDG_DATA_HOME=$out/data XDG_CONFIG_HOME=$out/config XDG_CACHE_HOME=$out/cache
fail() { echo "weft test: FAIL: $*" >&2; exit 1; }
jobs=${PORT_GDEXT_JOBS:-4}

echo "== unit tests"
python3 -W error -m unittest discover -s "$here" >"$out/unit.log" 2>&1 || { cat "$out/unit.log"; fail "unit tests"; }

echo "== the player path: inputs, derive, clang build, guard, probe run"
python3 -I "$weft/make_disc.py" "$out/disc" >/dev/null
python3 "$weft/build.py" "$out/disc" --work "$out/work" --probe "$out/probe.txt" --jobs "$jobs" >"$out/build.log" 2>&1 \
  || { cat "$out/build.log"; fail "build.py"; }
grep -q "Result: PASS (3 of 3 files match)" "$out/build.log" || fail "the input check did not pass"
grep -q "derive guard: PASS" "$out/build.log" || fail "the guard did not run"
python3 -I "$here/check_probe.py" "$out/probe.txt" || fail "the lifted functions disagree with the reference model"
grep -q "clang" "$out/work/build/CMakeCache.txt" || fail "not built with clang"
nm -D --defined-only "$out/work/project/bin/libweft.so" | grep -q "func_00010000" && fail "lifted symbols exported"

echo "== a second run skips the derive steps"
python3 "$weft/build.py" "$out/disc" --work "$out/work" --probe "$out/probe2.txt" --jobs "$jobs" >"$out/build2.log" 2>&1 \
  || { cat "$out/build2.log"; fail "second build.py"; }
[[ $(grep -cE "^ok +(lift|level) +up to date" "$out/build2.log") == 2 ]] || { cat "$out/build2.log"; fail "derive reran"; }
cmp -s "$out/probe.txt" "$out/probe2.txt" || fail "the second run's probe differs"

echo "== refusals"
cp -r "$out/disc" "$out/changed"
python3 - "$out/changed/PS3_GAME/USRDIR/EBOOT.ELF" <<'PY'
import sys
with open(sys.argv[1], "r+b") as f:
    f.seek(0x1000)
    b = f.read(1)
    f.seek(0x1000)
    f.write(bytes([b[0] ^ 1]))
PY
if python3 "$weft/build.py" "$out/changed" --work "$out/work-changed" --probe "$out/x.txt" >"$out/changed.log" 2>&1; then
  fail "a changed executable was accepted"
fi
grep -q "did not pass the input check; nothing was built" "$out/changed.log" || { cat "$out/changed.log"; fail "changed: wrong report"; }
[[ ! -e $out/work-changed ]] || fail "a refused folder still made a work folder"
cp -r "$out/disc" "$out/version"
python3 -I - "$loom/pack/inputs" "$out/version/PS3_GAME/PARAM.SFO" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import sfo
with open(sys.argv[2], "wb") as f:
    f.write(sfo.build({"CATEGORY": "DG", "TITLE": "Weft (Loom sample)", "TITLE_ID": "LOOM00001", "APP_VER": "01.29"}))
PY
if python3 "$weft/build.py" "$out/version" --work "$out/work-version" >"$out/version.log" 2>&1; then
  fail "the wrong version was accepted"
fi
grep -q "APP_VER 01.29, expected 01.00" "$out/version.log" || { cat "$out/version.log"; fail "version: wrong report"; }
mkdir -p "$out/leak"
cp -r "$weft/." "$out/leak/weft"
cp "$out/work/derived/lift/ppu_recomp_000.cpp" "$out/leak/weft/extension/src/"
if python3 -I "$loom/localbuild/derive/derive.py" guard --work "$out/work/derived" "$out/leak/weft" >"$out/leak.log" 2>&1; then
  fail "the guard missed lifted code inside the repository"
fi
grep -q "ppu_recomp_000.cpp: identical to a derived output" "$out/leak.log" || { cat "$out/leak.log"; fail "guard: wrong report"; }
cp -r "$weft/project" "$out/bare"
if godot --headless --path "$out/bare" -- --data "$out/work/derived/level" >"$out/bare.log" 2>&1; then
  fail "the project ran without its extension"
fi
grep -q "the WeftLift extension is not loaded" "$out/bare.log" || { cat "$out/bare.log"; fail "no-extension: wrong report"; }
godot --headless --path "$out/work/project" -- --data "$out/nowhere" >"$out/nodata.log" 2>&1 && fail "ran without a level"
grep -q "no derived level at" "$out/nodata.log" || { cat "$out/nodata.log"; fail "no-level: wrong report"; }
echo "ok: changed executable, wrong version, leaked lift, missing extension and missing level are refused"

echo "== Forward+ frames on Mesa lavapipe"
capture=$loom/capture
WEFT_DATA=$out/work/derived/level "$capture/run.sh" --vulkan --size 1400x800 --timeout 180 -- godot --path "$out/work/project" \
  --display-driver x11 --audio-driver Dummy --windowed --resolution 1280x720 --fixed-fps 60 --rendering-driver vulkan \
  --rendering-method forward_plus --script "$capture/frames.gd" -- --scene res://main.tscn --out "$out/frames" \
  --frames 30,150 >"$out/frames.log" 2>&1 || { cat "$out/frames.log"; fail "frame capture"; }
for f in frame_00030 frame_00150; do
  python3 "$capture/checks.py" "$out/frames/$f.png" --min-colors 50 >>"$out/checks.log" 2>&1 \
    || { cat "$out/checks.log"; fail "frame $f is blank"; }
done
cmp -s "$out/frames/frame_00030.png" "$out/frames/frame_00150.png" && fail "the scene does not move"
grep -q '"renderer": "forward_plus"' "$out/frames/frames.json" || fail "not Forward+"
if [[ -n ${WEFT_KEEP_FRAMES:-} ]]; then cp "$out/frames/frame_00150.png" "$WEFT_KEEP_FRAMES"; fi
echo "ok: Weft built from the synthetic disc, its lifted code matched the model, and it drew on Forward+"
