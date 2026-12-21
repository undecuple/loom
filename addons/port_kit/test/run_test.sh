#!/usr/bin/env bash
# addons/port_kit test: the viewer's checks headless, then the demo yard and a refused argument on a hidden display
# with Forward+ on lavapipe. Run inside the nix shell (nix develop ./nix -c addons/port_kit/test/run_test.sh).
# A temporary Godot project receives addons/port_kit through localbuild/use/install_addon.py, the way a port
# installs it. Synthetic data only.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
kit=$(cd "$here/.." && pwd)
repo=$(cd "$kit/../.." && pwd)
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
export XDG_DATA_HOME=$out/data XDG_CONFIG_HOME=$out/config XDG_CACHE_HOME=$out/cache
fail() { echo "port_kit test: FAIL: $*" >&2; exit 1; }
project=$out/project
mkdir -p "$project"
cat > "$project/project.godot" <<'P'
; Temporary project for the port_kit test.
config_version=5

[application]

config/name="port-kit-test"
P
# Installed the way a port installs it (with its tests, which a port leaves out).
python3 "$repo/localbuild/use/install_addon.py" "$project" --with-tests >/dev/null || fail "install_addon"

echo "== import"
godot --headless --path "$project" --import >"$out/import.log" 2>&1 || { cat "$out/import.log"; fail "import"; }
[ -z "$(find "$kit" -name '*.uid')" ] || fail "the addon holds .uid files; ports generate their own"

# lift_coverage.py's reports for three audit logs, so check_status compares the dock with the tool's own verdicts.
python3 "$repo/lift/ppu/test_lift_coverage.py" --status-cases "$out/lift-cases" >/dev/null || fail "lift status cases"
export PORT_KIT_LIFT_CASES=$out/lift-cases

echo "== framing and viewer checks (headless)"
for check in check_framing check_viewer check_menu check_pad check_plugin check_status; do
  godot --headless --path "$project" --script "res://addons/port_kit/test/$check.gd" 2>&1 | tee "$out/$check.log" \
    | grep -E "failures|FAIL|ERROR" || true
  grep -q "failures = 0" "$out/$check.log" || fail "$check"
done
grep -q "lift cases: 3 agree" "$out/check_status.log" || fail "check_status did not compare the lift cases"

echo "== the status dock in the editor (headless)"
before=$(cat "$project/project.godot")
printf '\n[editor_plugins]\n\nenabled=PackedStringArray("res://addons/port_kit/plugin.cfg")\n' >> "$project/project.godot"
godot --headless --editor --path "$project" --quit-after 300 >"$out/editor.log" 2>&1 || { cat "$out/editor.log"; fail "editor"; }
! grep -E "SCRIPT ERROR|ERROR:" "$out/editor.log" || fail "the editor reported errors with the plugin enabled"
grep -q "port_kit_status" "$project/.godot/editor/editor_layout.cfg" || fail "the status dock was not added"
grep -q "port_kit/status" "$project/project.godot" && fail "the plugin wrote its default setting into project.godot"
printf '%s\n' "$before" > "$project/project.godot"

echo "== demo yard on Forward+ (lavapipe)"
"$repo/capture/run.sh" --vulkan --size 800x600 --timeout 120 -- godot --path "$project" --display-driver x11 \
  --audio-driver Dummy --windowed --resolution 640x360 --rendering-driver vulkan --rendering-method forward_plus \
  --fixed-fps 60 --script "$repo/capture/frames.gd" -- --scene res://addons/port_kit/test/yard_view.tscn \
  --out "$out/yard" --frames 10 >"$out/yard.log" 2>&1 || { cat "$out/yard.log"; fail "yard capture"; }
grep -q '"renderer": "forward_plus"' "$out/yard/frames.json" || fail "not Forward+"
grep -q '"adapter": "llvmpipe' "$out/yard/frames.json" || fail "not on Mesa software rendering"
python3 "$repo/capture/checks.py" "$out/yard/frame_00010.png" --grid 4x4 --min-busy 8 --min-colors 32 \
  || fail "the yard frame looks empty"
python3 "$repo/capture/checks.py" "$out/yard/frame_00010.png" --grid 4x4 --min-busy 17 >/dev/null \
  && fail "an impossible busy-cell count passed"

echo "== start menu on Forward+ (lavapipe)"
"$repo/capture/run.sh" --vulkan --size 800x600 --timeout 120 -- godot --path "$project" --display-driver x11 \
  --audio-driver Dummy --windowed --resolution 640x360 --rendering-driver vulkan --rendering-method forward_plus \
  --fixed-fps 60 --script "$repo/capture/frames.gd" -- --scene res://addons/port_kit/test/menu_view.tscn \
  --out "$out/menu" --frames 10 >"$out/menu.log" 2>&1 || { cat "$out/menu.log"; fail "menu capture"; }
# The selected row (accent #68e6cc), right of its label: row 0 is (60,302)-(450,360) at 1280x720, half here.
python3 "$repo/capture/checks.py" "$out/menu/frame_00010.png" --grid 4x4 --min-busy 8 \
  --expect selected:125,156,70,18=#68e6cc || fail "the menu frame"
cmp -s "$out/menu/frame_00010.png" "$out/yard/frame_00010.png" && fail "the menu frame equals the yard frame"

echo "== a refused argument"
set +e
"$repo/capture/run.sh" --vulkan --size 800x600 --timeout 60 -- godot --path "$project" --display-driver x11 \
  --audio-driver Dummy --windowed --resolution 640x360 --rendering-driver vulkan --rendering-method forward_plus \
  res://addons/port_kit/viewer/viewer.tscn -- "$out/missing.glb" >"$out/refuse.log" 2>&1
rc=$?
set -e
[ "$rc" = 2 ] || { cat "$out/refuse.log"; fail "a missing GLB exited $rc, expected 2"; }
grep -q "Expected a readable GLB" "$out/refuse.log" || fail "no refusal message"
echo "ok: a missing GLB is refused with exit 2"
echo "port_kit test: PASS"
