#!/usr/bin/env bash
# NULL_ZERO placeholder bodies (spurs/pk_null_zero.*) on synthetic guest memory: the units, the same units built with a
# planted wrong expectation and with a range list cut to its first 32 (both must FAIL), and the same units under AddressSanitizer and UBSan.
# Prints "NULLZERO PASS checks=N" or "NULLZERO FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/nullzero/run_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/nullzero-build.XXXXXX")"
trap 'rm -rf "$BUILD"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -I "$NATIVE/spurs")
SRC=("$NATIVE"/spurs/pk_job_registry.cpp "$NATIVE"/spurs/pk_null_zero.cpp "$HERE/test_null_zero.cpp")
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name extra-flags...
    local name="$1"; shift
    "$CXX" "${FLAGS[@]}" "$@" "${SRC[@]}" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "NULLZERO FAIL build $name"; exit 1; }
}
build units
build plant -DPK_NZ_PLANT
build cut -DPK_SG_PLANT_RANGES_CUT
build sanitized -g -fsanitize=address,undefined -fno-sanitize-recover=all
if "$BUILD/units" > "$BUILD/units.log"; then pass "units: $(tail -1 "$BUILD/units.log")"; else grep FAIL "$BUILD/units.log"; fail "units"; fi
if "$BUILD/plant" > "$BUILD/plant.log"; then fail "planted check not detected"; else pass "planted check detected: $(grep '^FAIL' "$BUILD/plant.log" | head -1)"; fi
"$BUILD/cut" > "$BUILD/cut.log"
if grep -qF "FAIL 201 outputs zeroed" "$BUILD/cut.log"; then pass "planted cut list detected"; else tail -3 "$BUILD/cut.log"; fail "planted cut list not detected"; fi
if "$BUILD/sanitized" > "$BUILD/san.log" 2>&1; then pass "ASan+UBSan: $(tail -1 "$BUILD/san.log")"; else tail -20 "$BUILD/san.log"; fail "ASan+UBSan"; fi
if [ $fails -eq 0 ]; then echo "NULLZERO PASS checks=$checks"; exit 0; fi
echo "NULLZERO FAIL $fails/$checks"; exit 1
