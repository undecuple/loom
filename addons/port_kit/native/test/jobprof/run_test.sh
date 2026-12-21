#!/usr/bin/env bash
# The job profiler (pk_jobprof_* in spurs/pk_job_registry.*) on synthetic jobs: the units, the same units built with a
# planted wrong expectation (which must FAIL), the units under AddressSanitizer and UBSan and under ThreadSanitizer,
# then lift/spu/job_profile.py over the dump the units wrote, which must rank the jobs as the units ran them.
# Prints "JOBPROF PASS checks=N" or "JOBPROF FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/jobprof/run_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
REPO="$(cd "$NATIVE/../../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/jobprof-build.XXXXXX")"
trap 'rm -rf "$BUILD"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -pthread -I "$NATIVE/spurs")
SRC=("$NATIVE"/spurs/pk_job_registry.cpp "$HERE/test_job_profile.cpp")
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name extra-flags...
    local name="$1"; shift
    "$CXX" "${FLAGS[@]}" "$@" "${SRC[@]}" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "JOBPROF FAIL build $name"; exit 1; }
}
build units
build plant -DPK_PROF_PLANT
build asan -g -DPK_PROF_NO_TIMING -fsanitize=address,undefined -fno-sanitize-recover=all
build tsan -g -DPK_PROF_NO_TIMING -fsanitize=thread
if "$BUILD/units" "$BUILD/profile.json" > "$BUILD/units.log"; then pass "units: $(tail -1 "$BUILD/units.log")"; grep "^ *overhead:" "$BUILD/units.log"; else grep FAIL "$BUILD/units.log"; fail "units"; fi
if "$BUILD/plant" > "$BUILD/plant.log"; then fail "planted check not detected"; else pass "planted check detected: $(grep '^FAIL' "$BUILD/plant.log" | head -1)"; fi
if "$BUILD/asan" > "$BUILD/asan.log" 2>&1; then pass "ASan+UBSan: $(tail -1 "$BUILD/asan.log")"; else tail -20 "$BUILD/asan.log"; fail "ASan+UBSan"; fi
if TSAN_OPTIONS=halt_on_error=1 "$BUILD/tsan" > "$BUILD/tsan.log" 2>&1; then pass "TSan: $(tail -1 "$BUILD/tsan.log")"; else tail -20 "$BUILD/tsan.log"; fail "TSan"; fi

# The reader over the units' dump: the 2 ms job leads by time, the copy job by calls; totals match the units.
reader() { python3 -B "$REPO/lift/spu/job_profile.py" "$BUILD/profile.json" "$@"; }
if out="$(reader --top 3)" && head -3 <<< "$out" | grep -q '^PROFILE frames=3' && grep -q '^ *1 20:000002 Demo."Spin" *stopgap' <<< "$out"; then
    pass "reader: by time: $(grep -m1 '^ *1 ' <<< "$out" | tr -s ' ')"
else echo "$out"; fail "reader: by time"; fi
if out="$(reader --by calls --top 1)" && grep -q '^ *1 20:000001 Demo.Copy' <<< "$out"; then pass "reader: by calls: $(grep -m1 '^ *1 ' <<< "$out" | tr -s ' ')"; else echo "$out"; fail "reader: by calls"; fi
if reader --json "$BUILD/top.json" > /dev/null && python3 - "$BUILD/top.json" <<'PY'
import json, sys
top = {row["key"]: row for row in json.load(open(sys.argv[1]))["jobs"]}
copy = top["20:000001"]
assert (copy["calls"], copy["bytes_in"], copy["bytes_out"], copy["errors"], copy["frames"]) == (5, 64, 128, 1, 2), copy
assert top["20:000003"]["wait_ns"] >= 5_000_000 and top["20:000002"]["time_ns"] >= 2_000_000, top
PY
then pass "reader: totals over frames match the units"; else fail "reader: totals"; fi
echo '{"schema": "loom.job-profile/0"}' > "$BUILD/bad.json"
if python3 -B "$REPO/lift/spu/job_profile.py" "$BUILD/bad.json" > /dev/null 2>&1; then fail "reader accepted a bad file"; else rc=$?; [ $rc -eq 2 ] && pass "reader: a bad file exits 2" || fail "reader: a bad file exited $rc"; fi

if [ $fails -eq 0 ]; then echo "JOBPROF PASS checks=$checks"; exit 0; fi
echo "JOBPROF FAIL $fails/$checks"; exit 1
