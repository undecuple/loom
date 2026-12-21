#!/usr/bin/env bash
# The flake's `relift` check: a rerun step whose outputs come out the same keeps their times, so the build recompiles
# nothing. Weft is built, its lift step is forced to rerun, and the rebuild must compile no lift chunk. Then one chunk
# is edited by hand: derive reruns the lift (an edited output), and exactly that chunk must recompile, since an edited
# file keeps nothing. Prints "RELIFT PASS ..." or "RELIFT FAIL ..."; exit 0 only on pass.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/weft-relift.XXXXXX")"
trap 'rm -rf "$T"' EXIT
python3 "$ROOT/samples/weft/make_disc.py" "$T/disc" > /dev/null
python3 "$ROOT/samples/weft/build.py" "$T/disc" --work "$T/w" --no-run > "$T/build.log" 2>&1 || { cat "$T/build.log"; exit 1; }
derive=(python3 -I "$ROOT/localbuild/derive/derive.py" run --steps "$ROOT/samples/weft/steps.json" --inputs "$T/disc"
        --work "$T/w/derived" --repo "$ROOT/samples/weft" --only lift)
compiled() { cmake --build "$T/w/build" 2>&1 | grep -cE 'Building CXX object.*ppu_recomp' || true; }
"${derive[@]}" --force | grep '^done'
same=$(compiled)
echo "// edited" >> "$T/w/derived/lift/ppu_recomp_000.cpp"
"${derive[@]}" | grep '^done'
edited=$(compiled)
if [ "$same" = 0 ] && [ "$edited" = 1 ]; then
  echo "RELIFT PASS (identical relift: 0 chunks recompiled; edited chunk: 1)"
else
  echo "RELIFT FAIL (identical relift: $same chunks recompiled, want 0; edited chunk: $edited, want 1)"
  exit 1
fi
