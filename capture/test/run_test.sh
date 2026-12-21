#!/usr/bin/env bash
# End-to-end test of capture/ on the synthetic fixture: hidden display, frame dumps, image checks, bench and
# report. Run inside the nix shell (nix develop ./nix -c capture/test/run_test.sh). Needs no game data and no GPU.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
kit=$(dirname "$here")
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
# Keep Godot's user data and caches out of the real home folder.
export XDG_DATA_HOME=$out/data XDG_CONFIG_HOME=$out/config XDG_CACHE_HOME=$out/cache
base=(--path "$here/project" --display-driver x11 --audio-driver Dummy --windowed --resolution 640x360)
fail() { echo "capture test: FAIL: $*" >&2; exit 1; }
expects=(--expect clear:10,10,40,20=#10171f --expect red:200,60,60,60=#d04040 --expect green:380,60,60,60=#40c060
         --expect blue:200,240,60,60=#4060d0 --expect yellow:380,240,60,60=#e0c040)

# Each renderer the ports use: Compatibility on GL (llvmpipe), Forward+ on Vulkan (lavapipe).
for renderer in gl_compatibility forward_plus; do
  case $renderer in
    gl_compatibility) mode=(); flags=(--rendering-method gl_compatibility) ;;
    forward_plus) mode=(--vulkan); flags=(--rendering-driver vulkan --rendering-method forward_plus) ;;
  esac
  dir=$out/$renderer
  echo "== $renderer: frames"
  "$kit/run.sh" "${mode[@]}" --size 800x600 --timeout 120 -- godot "${base[@]}" "${flags[@]}" --fixed-fps 60 \
    --script "$kit/frames.gd" -- --scene res://scene.tscn --out "$dir/frames" --frames 5,30
  python3 "$kit/checks.py" "$dir/frames/frame_00005.png" "$dir/frames/frame_00030.png" \
    --grid 4x4 --min-busy 6 "${expects[@]}" --json "$dir/checks.json"
  grep -q "\"renderer\": \"$renderer\"" "$dir/frames/frames.json" || fail "frames.json lacks the renderer $renderer"
  grep -q '"adapter": "llvmpipe' "$dir/frames/frames.json" || fail "$renderer did not run on Mesa software rendering"

  echo "== $renderer: negative controls"
  cmp -s "$dir/frames/frame_00005.png" "$dir/frames/frame_00030.png" && fail "frames 5 and 30 are identical"
  python3 "$kit/checks.py" "$dir/frames/frame_00005.png" --expect red:200,60,60,60=#00ff00 >/dev/null \
    && fail "a wrong expected colour passed"
  python3 "$kit/checks.py" "$dir/frames/frame_00005.png" --grid 4x4 --min-busy 17 >/dev/null \
    && fail "an impossible busy-cell count passed"
  echo "ok: all three controls failed as they should"

  echo "== $renderer: bench"
  "$kit/run.sh" "${mode[@]}" --size 800x600 --timeout 180 -- godot "${base[@]}" "${flags[@]}" \
    --script "$kit/bench.gd" -- --scene res://scene.tscn --out "$dir/bench.json" --warmup 20 --samples 60
  python3 "$kit/bench_report.py" "$dir/bench.json" --target-ms 0 --expect-renderer "$renderer" --expect-size 640x360
  python3 "$kit/bench_report.py" "$dir/bench.json" --target-ms 0 --expect-renderer mobile >/dev/null 2>&1 \
    && fail "a wrong expected renderer passed"
  python3 "$kit/checks.py" "$dir/bench.view0.png" "$dir/bench.view1.png" --grid 4x4 --min-busy 4 >/dev/null \
    || fail "a bench view image is blank or empty"
done

echo "== render spine: a RenderingDevice texture through Texture2DRD (Forward+ on lavapipe)"
rd=$out/rd
quads=(--min-colors 4 --expect tl:60,40,200,100=#d04040 --expect tr:380,40,200,100=#40c060 --expect bl:60,220,200,100=#4060d0
       --expect br:380,220,200,100=#e0c040)
"$kit/run.sh" --vulkan --size 800x600 --timeout 120 -- godot "${base[@]}" --rendering-driver vulkan \
  --rendering-method forward_plus --fixed-fps 60 --script "$kit/frames.gd" -- --scene res://rd.tscn \
  --out "$rd/frames" --frames 5,10 >"$rd.log" 2>&1 || { cat "$rd.log"; fail "render-spine frames"; }
grep -q "rd.gd: Texture2DRD shown" "$rd.log" || { cat "$rd.log"; fail "the RD texture was not shown"; }
python3 "$kit/checks.py" "$rd/frames/frame_00005.png" "$rd/frames/frame_00010.png" "${quads[@]}" --json "$rd/checks.json" \
  || fail "the RD texture's colours did not reach the screen"
grep -q '"renderer": "forward_plus"' "$rd/frames/frames.json" && grep -q '"adapter": "llvmpipe' "$rd/frames/frames.json" \
  || fail "render spine: not Forward+ on Mesa software rendering"
"$kit/run.sh" --size 800x600 --timeout 120 -- godot "${base[@]}" --rendering-method gl_compatibility --fixed-fps 60 \
  --script "$kit/frames.gd" -- --scene res://rd.tscn --out "$rd/compat" --frames 5 >"$rd-compat.log" 2>&1 \
  || { cat "$rd-compat.log"; fail "render-spine Compatibility run"; }
grep -q "rd.gd: no RenderingDevice" "$rd-compat.log" || fail "Compatibility should have no RenderingDevice"
python3 "$kit/checks.py" "$rd/compat/frame_00005.png" "${quads[@]}" >/dev/null \
  && fail "the quadrant colours passed without a RenderingDevice"
echo "ok: compute-written RD texture captured through Texture2DRD; without RD the same checks fail"

echo "== option checks"
"$kit/run.sh" --vulkan --gpu -- true 2>/dev/null && fail "--vulkan with --gpu was accepted"
"$kit/run.sh" --vulkan --icd /nonexistent.json -- true 2>/dev/null && fail "a missing ICD was accepted"
echo "ok: bad options refused"
echo "capture test: PASS"
