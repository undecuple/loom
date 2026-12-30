#!/usr/bin/env bash
# The native job framework and the bit-exact gate harness on synthetic jobs (no game code or data):
#   - test_units (registry, completion helpers, big-endian and SPU float helpers, MemIo, record files, comparator),
#     and the same binary with a planted failing check, which must FAIL;
#   - test_spu_exact (the public hardware-exact SPU float functions against the internal exact lanes and ISA-rule
#     values), plain and under ASan and UBSan, and built against two planted faults in a copy of pk_spu_float.h
#     (the public csflt calling the default; fcgt not reading denormals as zero), each of which must FAIL named tests;
#   - for each demo body (job:1 Demo.Sum, job:2 Demo.Scale), on records written by make_demo_records.py with
#     independently computed expectations: the gate must PASS, the flip and noop controls must PASS, and the
#     planted-fault build (-DPK_JOB_NEGCTL) must FAIL the gate;
#   - an empty record set must FAIL (nothing proven is not a pass);
#   - the job status table (lift/spu/job_status.py) over the gates' result files and `devjobs manifest`: PASS with
#     every result, FAIL once a control's result is missing or a stopgap appears without an allow entry;
#   - the identities each result carries, checked independently with Python's hashlib: `build` is the SHA-256 of the
#     devjobs executable, `records_digest` that of the record files' sorted SHA-256 lines, the same for a gate and its
#     controls. Then reruns into a copy of the results folder: a plain run on another record set, and one from a
#     rebuilt executable (a byte appended), must each FAIL the job status with the stale controls named; running
#     both controls on the new record set makes that job pass again.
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
     "$NATIVE"/devjobs/pk_gate.cpp "$NATIVE"/devjobs/pk_bench.cpp)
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

# The public hardware-exact SPU float functions. Plants are sed edits of one line each in a copy of pk_spu_float.h,
# found first on the include path.
build_exact() { # name include-dir extra-flags...
    local name="$1" inc="$2"; shift 2
    "$CXX" "${FLAGS[@]}" "$@" -I "$inc" "$HERE/test_spu_exact.cpp" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "DEVJOBS FAIL build $name"; exit 1; }
}
build_exact spu_exact "$NATIVE/spu_rt"
build_exact spu_exact_san "$NATIVE/spu_rt" -g -fsanitize=address,undefined -fno-sanitize-recover=all
if "$BUILD/spu_exact" > "$WORK/exact.log"; then pass "spu exact: $(tail -1 "$WORK/exact.log")"; grep '^ *defaults differ' "$WORK/exact.log"; else grep '^FAIL' "$WORK/exact.log"; fail "spu exact"; fi
if "$BUILD/spu_exact_san" > "$WORK/exact_san.log" 2>&1; then pass "spu exact, ASan+UBSan: $(tail -1 "$WORK/exact_san.log")"; else tail -20 "$WORK/exact_san.log"; fail "spu exact, ASan+UBSan"; fi
exact_plant() { # name sed-expression test...
    local name="$1" expr="$2" t missed=""; shift 2
    mkdir -p "$BUILD/$name.inc"
    sed -e "$expr" "$NATIVE/spu_rt/pk_spu_float.h" > "$BUILD/$name.inc/pk_spu_float.h"
    if [ "$(diff "$NATIVE/spu_rt/pk_spu_float.h" "$BUILD/$name.inc/pk_spu_float.h" | grep -c '^>')" -ne 1 ]; then fail "plant $name: the expression must change exactly one line"; return; fi
    build_exact "$name" "$BUILD/$name.inc"
    if "$BUILD/$name" > "$WORK/$name.log"; then fail "plant $name not detected"; return; fi
    for t in "$@"; do grep -qx "FAIL $t" "$WORK/$name.log" || missed+=" $t"; done
    if [ -z "$missed" ]; then pass "plant $name detected by $*"; else fail "plant $name: no failure in$missed"; fi
}
exact_plant csflt_calls_default \
    's/^    return s ? pk_spu__sf_pack(s < 0 ? 0x80000000u : 0, s < 0 ? 0u - a : a, (i8 & 0xFF) - 155) : 0;$/    (void)s; return pk_spu_csflt(a, i8);/' \
    exact.csflt_edges exact.conversions_equal_lanes_every_scale exact.conversions_match_isa_model_every_scale exact.csflt_default_differs_half
exact_plant fcgt_keeps_denormals \
    's/^    return pk_spu__sf_key(a) > pk_spu__sf_key(b) ? 0xFFFFFFFFu : 0u;$/    return pk_spu_fcgt(a, b);/' \
    exact.fcgt_denormal exact.compares_equal_lanes exact.compares_match_isa_model exact.compare_default_differs_on_denormal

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

# The identities, against an independent digest.
if python3 - "$WORK/results" "$BUILD/devjobs" "$WORK/rec/sum" <<'PY2'
import glob, hashlib, json, os, sys
res, exe, recs = sys.argv[1:]
def sha(path):
    with open(path, "rb") as f:
        return "sha256:" + hashlib.sha256(f.read()).hexdigest()
lines = sorted(sha(p) for p in glob.glob(os.path.join(recs, "*.pkjr")))
want = (sha(exe), "sha256:" + hashlib.sha256("".join(l + "\n" for l in lines).encode()).hexdigest())
for name in ("job_1.json", "job_1.flip.json", "job_1.noop.json"):
    with open(os.path.join(res, name)) as f:
        r = json.load(f)
    got = (r.get("build"), r.get("records_digest"))
    if got != want:
        sys.exit(f"{name}: {got} != {want}")
print(f"{len(lines)} records")
PY2
then pass "result identities match an independent SHA-256 (devjobs executable, record set)"; else fail "result identities"; fi
# Reruns into a copy of the results folder (the same file names, overwritten): one second later, so the reruns are
# the newest results.
cp -r "$WORK/results" "$WORK/rerun"
mkdir -p "$WORK/rec/sum1"
cp "$(ls "$WORK/rec/sum"/*.pkjr | head -1)" "$WORK/rec/sum1/"
cp "$BUILD/devjobs" "$BUILD/devjobs_rebuilt"
printf '\0' >> "$BUILD/devjobs_rebuilt"
sleep 1
"$BUILD/devjobs" gate job:1 "$WORK/rec/sum1" --quiet --result-dir "$WORK/rerun" > /dev/null
"$BUILD/devjobs_rebuilt" gate job:2 "$WORK/rec/scale" --quiet --result-dir "$WORK/rerun" > /dev/null
out="$(status --manifest "$WORK/manifest.json" --results "$WORK/rerun" --require-all)"
if grep -q 'Demo.Sum: native body without a passing gate (gate stale: flip, noop from another record set)' <<< "$out" &&
   grep -q 'Demo.Scale: native body without a passing gate (gate stale: flip, noop from another build of the body)' <<< "$out" &&
   grep -q 'native_gated=0' <<< "$out" && tail -1 <<< "$out" | grep -q 'JOBS FAIL'; then
    pass "job status refuses old controls for a new record set and for a rebuilt body"
else echo "$out"; fail "job status took old controls for a rerun"; fi
for c in flip noop; do "$BUILD/devjobs" gate job:1 "$WORK/rec/sum1" --quiet --control $c --result-dir "$WORK/rerun" > /dev/null; done
out="$(python3 -B "$REPO/lift/spu/job_status.py" --layout "$WORK/layout.json" --titles "$WORK/titles.json" --manifest "$WORK/manifest.json" --results "$WORK/rerun")"
if grep -q '^00:000001  native      gate pass' <<< "$out" && grep -q 'native_gated=1' <<< "$out"; then
    pass "a complete set on the new record set passes again: $(grep '^00:000001' <<< "$out" | tr -s ' ')"
else echo "$out"; fail "a complete rerun did not pass"; fi
sed 's/"abi": [0-9]*/"abi": 99/' "$WORK/manifest.json" > "$WORK/abi99.json"
if out="$(status --manifest "$WORK/abi99.json" --results "$WORK/results")"; then fail "job status passed a manifest of another ABI"; else pass "job status refuses another ABI: $(grep -c 'job ABI 99' <<< "$out") problem"; fi

if [ $fails -eq 0 ]; then echo "DEVJOBS PASS checks=$checks"; exit 0; fi
echo "DEVJOBS FAIL $fails/$checks"; exit 1
