#!/usr/bin/env bash
# The native job framework and the bit-exact gate harness on synthetic jobs (no game code or data):
#   - test_units (registry, completion helpers, big-endian and SPU float helpers, MemIo, record files, comparator),
#     and the same binary with a planted failing check, which must FAIL;
#   - for each demo body (job:1 Demo.Sum, job:2 Demo.Scale), on records written by make_demo_records.py with
#     independently computed expectations: the gate must PASS, the flip and noop controls must PASS, and the
#     planted-fault build (-DPK_JOB_NEGCTL) must FAIL the gate;
#   - an empty record set must FAIL (nothing proven is not a pass);
#   - the job status table (lift/spu/job_status.py) over the gates' result files and `devjobs manifest`: PASS with
#     every result, FAIL once a control's result is missing or a stopgap appears without an allow entry.
# Prints one line per step and "DEVJOBS PASS checks=N" or "DEVJOBS FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/devjobs/run_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
REPO="$(cd "$NATIVE/../../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/devjobs-build.XXXXXX")"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/devjobs-work.XXXXXX")"
trap 'rm -rf "$BUILD" "$WORK"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math)
SRC=("$NATIVE"/spurs/pk_job_registry.cpp "$NATIVE"/devjobs/pk_jrec.cpp "$NATIVE"/devjobs/pk_memio.cpp
     "$NATIVE"/devjobs/pk_gate.cpp)
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name extra-flags-and-sources...
    local name="$1"; shift
    "$CXX" "${FLAGS[@]}" "$@" "${SRC[@]}" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "DEVJOBS FAIL build $name"; exit 1; }
}
build devjobs "$HERE/devjobs_demo.cpp" "$HERE/demo_jobs.cpp"
build devjobs_negctl -DPK_JOB_NEGCTL "$HERE/devjobs_demo.cpp" "$HERE/demo_jobs.cpp"
build test_units "$HERE/test_units.cpp"
build test_units_plant -DPK_UNITS_PLANT "$HERE/test_units.cpp"

if "$BUILD/test_units" > "$WORK/units.log"; then pass "units: $(tail -1 "$WORK/units.log")"; else grep FAIL "$WORK/units.log"; fail "units"; fi
if "$BUILD/test_units_plant" > "$WORK/plant.log"; then fail "units: planted check not detected"; else pass "units: planted check detected: $(tail -1 "$WORK/plant.log")"; fi

python3 -B "$HERE/make_demo_records.py" "$WORK/rec" --seed 1 > "$WORK/make.log" && echo "     $(cat "$WORK/make.log")" || { cat "$WORK/make.log"; fail "records"; }
gate() { # unit dir label
    local unit="$1" dir="$2" label="$3" out rc
    out="$("$BUILD/devjobs" gate "$unit" "$dir" --quiet --result-dir "$WORK/results")"; rc=$?
    if [ $rc -eq 0 ]; then pass "$label: $(tail -1 <<< "$out")"; else echo "$out" | head -10; fail "$label: $(tail -1 <<< "$out")"; fi
    for c in flip noop; do
        out="$("$BUILD/devjobs" gate "$unit" "$dir" --quiet --control $c --result-dir "$WORK/results")"; rc=$?
        if [ $rc -eq 0 ]; then pass "$label: $(tail -1 <<< "$out")"; else echo "$out" | grep -v EXACT | head -10; fail "$label: $(tail -1 <<< "$out")"; fi
    done
    out="$("$BUILD/devjobs_negctl" gate "$unit" "$dir" --quiet)"; rc=$?
    if [ $rc -ne 0 ]; then pass "$label: planted fault fails the gate: $(tail -1 <<< "$out")"; else fail "$label: planted fault NOT detected"; fi
}
mkdir -p "$WORK/results"
gate job:1 "$WORK/rec/sum" "Demo.Sum"
gate job:2 "$WORK/rec/scale" "Demo.Scale"
mkdir -p "$WORK/empty"
if "$BUILD/devjobs" gate job:1 "$WORK/empty" --quiet > "$WORK/empty.log"; then fail "an empty record set passed"; else pass "empty record set fails: $(tail -1 "$WORK/empty.log")"; fi
if "$BUILD/devjobs" gate job:2 "$WORK/rec/sum" --quiet > "$WORK/wrong.log"; then fail "records of another unit passed"; else pass "records of another unit fail: $(tail -1 "$WORK/wrong.log")"; fi


# The job status table, end to end: a synthetic layout (title tag 0, the demo keys 1 and 2), the demo registry's
# manifest and the result files the gates above wrote.
if "$BUILD/devjobs" manifest "$WORK/manifest.json" > "$WORK/manifest.log"; then pass "manifest: $(cat "$WORK/manifest.log" | cut -d' ' -f1-2)"; else fail "manifest"; fi
printf '%s\n' '{"schema": "loom.titles/1", "titles": {"demo": 0}}' > "$WORK/titles.json"
printf '%s\n' '{"schema": "loom.spu-carve/1", "title": "demo", "images": [{"key": 1, "name": "Demo.Sum"}, {"key": 2, "name": "Demo.Scale"}]}' > "$WORK/layout.json"
status() { python3 -B "$REPO/lift/spu/job_status.py" --layout "$WORK/layout.json" --titles "$WORK/titles.json" --quiet "$@"; }
if out="$(status --manifest "$WORK/manifest.json" --results "$WORK/results" --require-all)"; then pass "job status: $(grep '^JOBS demo' <<< "$out")"; else echo "$out"; fail "job status"; fi
mv "$WORK/results/job_2.flip.json" "$WORK/flip2.json"
if out="$(status --manifest "$WORK/manifest.json" --results "$WORK/results")"; then fail "job status passed without job 2's flip control"; else pass "job status fails without a control's result: $(grep -c '^PROBLEM' <<< "$out") problem"; fi
mv "$WORK/flip2.json" "$WORK/results/job_2.flip.json"
sed 's/"native"\]/"stopgap"]/' "$WORK/manifest.json" > "$WORK/stopgap.json"
if out="$(status --manifest "$WORK/stopgap.json")"; then fail "job status passed with unallowed stopgaps"; else pass "job status fails on an unexpected stopgap: $(grep -c 'unexpected stopgap' <<< "$out") found"; fi

if [ $fails -eq 0 ]; then echo "DEVJOBS PASS checks=$checks"; exit 0; fi
echo "DEVJOBS FAIL $fails/$checks"; exit 1
