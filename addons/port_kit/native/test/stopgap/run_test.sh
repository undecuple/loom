#!/usr/bin/env bash
# The SPU stopgap adapter (spurs/pk_stopgap.*) on synthetic bodies and synthetic guest memory (no game code or data):
#   - test_stopgap: a hand-wrapped LS body, a lifted-style body on a fake lifter context that reaches the outside only
#     through spu_rdch / spu_wrch / spu_rchcnt, the allow-list (static, callback, both), and every fatal report;
#   - test_stopgap_atomics: what interface decision 18 adds (decrementer, lock-line atomics, the print port, ignored
#     channels) and their refusals, plus a 4-thread fetch-and-decrement against a CAS-incrementing thread;
#   - test_stopgap_lockline: the lock-line follow-up (stores under the line stripes, spurs/pk_lockline.*): each PUTLLC
#     class, stores racing the compare-and-swap, the stripe, and contention on a job array line and on the halves of a
#     doubleword;
#   - test_stopgap_ranges: allow-lists of any length (201 instances, one missing range, overlapping and touching ranges,
#     none, the limit, callbacks written for 32); built with each planted fault, which must FAIL in the checks named
#     here, and under ASan and UBSan, where a leaked list must FAIL too;
#   - test_stopgap_dec: the test decrementer source (io->dec_read / dec_write), built with -DPK_SG_TEST_DECREMENTER
#     (served reads, named differences, the gate's "in.dec" end to end, the capture wrapper) and without it (a player
#     build: a source on the io is a named fatal), plus a planted build and the test build under ASan and UBSan;
#     both builds again with -DPK_SG_TEST_PROFILED (registry frozen, job profiler on): profiling must not change a
#     replay (every captured read served) nor let a source into a player build;
#   - the first two built with -DPK_STOPGAP_PLANT (a wrong expectation), which must FAIL; the lock-line test built
#     with each planted adapter fault, which must FAIL: stores without the stripe (PK_STOPGAP_PLANT_UNLOCKED), a
#     doubleword as two word CASes (PK_STOPGAP_PLANT_PER_WORD), no line compare (PK_STOPGAP_PLANT_NO_COMPARE);
#   - all three under ASan and UBSan, and the atomics and lock-line tests under TSan;
#   - a link check: the adapter's object defines no SPU interpreter, MFC queue or SPURS kernel symbols;
#   - an exit check: no shipped native object (every .c/.cpp under native/ outside test/) references abort, exit,
#     _exit, _Exit or quick_exit, since fatal paths print a named message and trap; a planted object calling
#     std::abort must be caught.
# Prints one line per step and "STOPGAP PASS checks=N" or "STOPGAP FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/stopgap/run_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/stopgap-build.XXXXXX")"
trap 'rm -rf "$BUILD"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math)
SRC=("$NATIVE"/spurs/pk_job_registry.cpp "$NATIVE"/spurs/pk_stopgap.cpp "$NATIVE"/spurs/pk_lockline.cpp
     "$NATIVE"/devjobs/pk_memio.cpp)
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name extra-flags-and-sources...
    local name="$1"; shift
    "$CXX" "${FLAGS[@]}" "$@" "${SRC[@]}" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "STOPGAP FAIL build $name"; exit 1; }
}
build test_stopgap "$HERE/test_stopgap.cpp"
build test_stopgap_plant -DPK_STOPGAP_PLANT "$HERE/test_stopgap.cpp"
build test_atomics "$HERE/test_stopgap_atomics.cpp" -pthread
build test_atomics_plant -DPK_STOPGAP_PLANT "$HERE/test_stopgap_atomics.cpp" -pthread
build test_stopgap_asan -g -fsanitize=address,undefined -fno-sanitize-recover=all "$HERE/test_stopgap.cpp"
build test_atomics_asan -g -fsanitize=address,undefined -fno-sanitize-recover=all "$HERE/test_stopgap_atomics.cpp" -pthread
build test_atomics_tsan -g -O1 -fsanitize=thread "$HERE/test_stopgap_atomics.cpp" -pthread
build test_lockline "$HERE/test_stopgap_lockline.cpp" -pthread
build test_lockline_asan -g -fsanitize=address,undefined -fno-sanitize-recover=all "$HERE/test_stopgap_lockline.cpp" -pthread
build test_lockline_tsan -g -O1 -fsanitize=thread "$HERE/test_stopgap_lockline.cpp" -pthread
build test_ranges "$HERE/test_stopgap_ranges.cpp"
SAN=(-g -fsanitize=address,undefined -fno-sanitize-recover=all)
build test_ranges_asan "${SAN[@]}" "$HERE/test_stopgap_ranges.cpp"
build test_ranges_leak "${SAN[@]}" -DPK_STOPGAP_PLANT_RANGES_LEAK "$HERE/test_stopgap_ranges.cpp"
RANGE_PLANTS=(PK_SG_PLANT_RANGES_CUT=hand.201_instances PK_SG_PLANT_RANGES_NO_LIMIT=limit.over_it
              PK_STOPGAP_PLANT_RANGES_UNCHECKED=lifted.missing_read_refused
              PK_STOPGAP_PLANT_RANGES_UNJOINED=overlap.past_a_nested_range
              PK_STOPGAP_PLANT_RANGES_COPY_WRAPS=wrap.copy_refused)
for plant in "${RANGE_PLANTS[@]}"; do build "ranges_${plant%%=*}" "-D${plant%%=*}" "$HERE/test_stopgap_ranges.cpp"; done
DEV=("$NATIVE"/devjobs/pk_jrec.cpp "$NATIVE"/devjobs/pk_gate.cpp "$NATIVE"/devjobs/pk_capture.cpp)
build test_dec -DPK_SG_TEST_DECREMENTER "$HERE/test_stopgap_dec.cpp" "${DEV[@]}"
build test_dec_player "$HERE/test_stopgap_dec.cpp" "${DEV[@]}"
build test_dec_prof -DPK_SG_TEST_DECREMENTER -DPK_SG_TEST_PROFILED "$HERE/test_stopgap_dec.cpp" "${DEV[@]}"
build test_dec_player_prof -DPK_SG_TEST_PROFILED "$HERE/test_stopgap_dec.cpp" "${DEV[@]}"
build test_dec_plant -DPK_SG_TEST_DECREMENTER -DPK_STOPGAP_PLANT "$HERE/test_stopgap_dec.cpp" "${DEV[@]}"
build test_dec_asan -DPK_SG_TEST_DECREMENTER -g -fsanitize=address,undefined -fno-sanitize-recover=all "$HERE/test_stopgap_dec.cpp" "${DEV[@]}"
for plant in UNLOCKED PER_WORD NO_COMPARE; do
    build "test_lockline_plant_$plant" "-DPK_STOPGAP_PLANT_$plant" "$HERE/test_stopgap_lockline.cpp" -pthread
done

if "$BUILD/test_stopgap" > "$BUILD/units.log"; then pass "units: $(tail -1 "$BUILD/units.log")"; else grep FAIL "$BUILD/units.log"; fail "units"; fi
if "$BUILD/test_stopgap_plant" > "$BUILD/plant.log"; then fail "units: planted check not detected"; else pass "units: planted check detected: $(tail -1 "$BUILD/plant.log")"; fi
if "$BUILD/test_atomics" > "$BUILD/atomics.log"; then pass "atomics: $(grep '^contention:' "$BUILD/atomics.log"); $(tail -1 "$BUILD/atomics.log")"; else grep FAIL "$BUILD/atomics.log"; fail "atomics"; fi
if "$BUILD/test_atomics_plant" > "$BUILD/atomics-plant.log"; then fail "atomics: planted check not detected"; else pass "atomics: planted check detected: $(tail -1 "$BUILD/atomics-plant.log")"; fi
if "$BUILD/test_lockline" > "$BUILD/lockline.log"; then pass "lockline: $(grep '^contention:' "$BUILD/lockline.log" | tr '\n' ' ')$(tail -1 "$BUILD/lockline.log")"; else grep FAIL "$BUILD/lockline.log"; fail "lockline"; fi
for plant in UNLOCKED PER_WORD NO_COMPARE; do
    if "$BUILD/test_lockline_plant_$plant" > "$BUILD/lockline-$plant.log" 2>&1; then fail "lockline: planted $plant not detected"
    else pass "lockline: planted $plant detected: $(grep -m3 '^FAIL' "$BUILD/lockline-$plant.log" | cut -d' ' -f2 | tr '\n' ' ')"; fi
done
if "$BUILD/test_ranges" > "$BUILD/ranges.log"; then pass "ranges: $(tail -1 "$BUILD/ranges.log")"; else grep FAIL "$BUILD/ranges.log"; fail "ranges"; fi
for plant in "${RANGE_PLANTS[@]}"; do
    name="${plant%%=*}" want="${plant#*=}"
    "$BUILD/ranges_$name" > "$BUILD/ranges-$name.log" 2>&1
    if grep -qF "FAIL $want " "$BUILD/ranges-$name.log"; then pass "ranges: planted $name detected: $(grep '^FAIL' "$BUILD/ranges-$name.log" | cut -d' ' -f2 | tr '\n' ' ')"
    else tail -3 "$BUILD/ranges-$name.log"; fail "ranges: planted $name not detected by $want"; fi
done
"$BUILD/test_ranges_leak" > "$BUILD/ranges-leak.log" 2>&1
if grep -q 'detected memory leaks' "$BUILD/ranges-leak.log"; then pass "ranges: planted leak detected"; else tail -3 "$BUILD/ranges-leak.log"; fail "ranges: planted leak not detected"; fi
if "$BUILD/test_dec" > "$BUILD/dec.log"; then pass "decrementer: $(tail -1 "$BUILD/dec.log")"; else grep FAIL "$BUILD/dec.log"; fail "decrementer"; fi
if "$BUILD/test_dec_player" > "$BUILD/dec-player.log"; then pass "decrementer: $(tail -1 "$BUILD/dec-player.log")"; else grep FAIL "$BUILD/dec-player.log"; fail "decrementer player build"; fi
if "$BUILD/test_dec_prof" > "$BUILD/dec-prof.log"; then pass "decrementer, profiling on: $(tail -1 "$BUILD/dec-prof.log")"; else grep -E 'FAIL|profiler:' "$BUILD/dec-prof.log"; fail "decrementer, profiling on"; fi
if "$BUILD/test_dec_player_prof" > "$BUILD/dec-player-prof.log"; then pass "decrementer, profiling on: $(tail -1 "$BUILD/dec-player-prof.log")"; else grep -E 'FAIL|profiler:' "$BUILD/dec-player-prof.log"; fail "decrementer player build, profiling on"; fi
if "$BUILD/test_dec_plant" > "$BUILD/dec-plant.log"; then fail "decrementer: planted check not detected"; else pass "decrementer: planted check detected: $(tail -1 "$BUILD/dec-plant.log")"; fi
for san in test_dec_asan test_stopgap_asan test_ranges_asan test_atomics_asan test_atomics_tsan test_lockline_asan test_lockline_tsan; do
    if "$BUILD/$san" > "$BUILD/$san.log" 2>&1; then pass "$san: $(tail -1 "$BUILD/$san.log")"; else tail -30 "$BUILD/$san.log"; fail "$san"; fi
done

"$CXX" "${FLAGS[@]}" -c "$NATIVE/spurs/pk_stopgap.cpp" -o "$BUILD/pk_stopgap.o" || { echo "STOPGAP FAIL compile"; exit 1; }
defined="$(nm -C --defined-only "$BUILD/pk_stopgap.o" | awk '{ $1 = ""; $2 = ""; print }')"
if grep -E -i "interp|mfc_queue|tag_group|spurs_kernel|spu_thread|policy" <<< "$defined"; then
    fail "link check: the adapter defines an emulation-shaped symbol (above)"
else
    pass "link check: $(wc -l <<< "$defined") defined symbols, none emulation-shaped"
fi

exit_refs() { # object: the forbidden undefined symbols it references
    nm -u "$1" | awk '{ print $NF }' | grep -E '^(abort|exit|_exit|_Exit|quick_exit)$'
}
scanned=0; bad=""
while IFS= read -r src; do
    obj="$BUILD/shipped-$(basename "$src").o"
    "$CXX" "${FLAGS[@]}" -x c++ -c "$src" -o "$obj" 2> "$obj.log" || { cat "$obj.log"; fail "exit check: compile ${src#"$NATIVE"/}"; continue; }
    scanned=$((scanned + 1))
    refs="$(exit_refs "$obj" | tr '\n' ' ')"
    [ -n "$refs" ] && bad="$bad ${src#"$NATIVE"/}: $refs"
done < <(find "$NATIVE" -path "$NATIVE/test" -prune -o -type f \( -name '*.cpp' -o -name '*.c' \) -print | sort)
if [ -n "$bad" ]; then fail "exit check: forbidden references:$bad"; else pass "exit check: $scanned shipped objects, no abort or exit references"; fi
printf '#include <cstdlib>\nvoid planted_fatal() { std::abort(); }\n' > "$BUILD/plant_abort.cpp"
"$CXX" "${FLAGS[@]}" -c "$BUILD/plant_abort.cpp" -o "$BUILD/plant_abort.o"
if [ -n "$(exit_refs "$BUILD/plant_abort.o")" ]; then pass "exit check: planted std::abort detected"; else fail "exit check: planted std::abort not detected"; fi

if [ $fails -eq 0 ]; then echo "STOPGAP PASS checks=$checks"; exit 0; fi
echo "STOPGAP FAIL $fails/$checks"; exit 1
