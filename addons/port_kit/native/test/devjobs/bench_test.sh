#!/usr/bin/env bash
# The job bench (devjobs bench, pk_bench.h) on the two synthetic demo bodies (no game code or data). The verdicts are
# tested with a deterministic clock: under -DPK_DEMO_TICKS the demo bodies add a fixed cost per call to a tick counter
# (demo_jobs.h), and the bench reads it as its clock, so no check depends on the machine's load. The "slow" build
# charges three times the cost of the "fast" one. Checks, each by name:
#   bench.usage               bad arguments, a bar without a baseline, two kinds of bar: exit 2, nothing written
#   bench.stats.<job>         calls, min, median and p95 equal those computed independently from the records
#   bench.identity            build and records_digest against an independent SHA-256
#   bench.deterministic       two runs of the same build give the same result (but for utc)
#   bench.schema              the fields of "loom.job-bench/1", in order, with their types (a pass, a fail, an empty run)
#   bench.bar.pass            fast against a slow baseline under --max-ratio 0.65: PASS, ratio 1/3
#   bench.bar.flips_on_bar    the same runs under --max-ratio 0.2: FAIL
#   bench.bar.flips_on_speed  slow against a fast baseline under 0.65: FAIL, ratio 3
#   bench.bar.file            a port's bars file: a per-job bar fails one job only; a job with no entry has no bar
#   bench.no_bar              a baseline without a bar: ratios reported, PASS
#   bench.baseline.job_missing  a job with a bar and no baseline entry fails; without a bar it passes, ratio null
#   bench.baseline.refused    a missing baseline, a file of another schema, a baseline of another clock: exit 2
#   bench.empty_records       an empty record set: FAIL, nothing timed
#   bench.empty_selection     a selected key with no records, and records of other units only: FAIL
#   bench.selection           --job picks one job; the rest are counted as skipped
#   bench.unreadable          a file that isn't a record fails the run
#   bench.out.unwritable      a result that can't be written: exit 1, no BENCH PASS line, an older result kept; a copy of
#                             pk_bench.cpp that prints the verdict first (planted) must fail this
#   bench.not_exact           the planted-fault build (-DPK_JOB_NEGCTL): both jobs refused, not timed
#   bench.agree.<run>         for every run: the verdict line, the exit code and the JSON say the same
#   bench.smoke.steady_clock  the default build on the real clock: PASS, the clock named (a smoke check only; no
#                             timing is compared)
#   bench.harness             on the real clock, a body with 8x the compute (-DPK_DEMO_SPIN=8) fails --max-ratio 1.2
#                             against its 1x build, and the 1x build passes against the 8x one: the timed span holds
#                             the body, not the harness (a recorded memory with a lookup per byte hid an 8x body)
#   bench.baseline.other_records  a baseline timed on another record set for a job is refused (exit 2, job named)
#   bench.bar.no_records      a bars-file entry for a job with no records fails it, unless --job leaves it out
#   bench.portable            pk_bench.cpp includes standard headers only (includes checked, not built with clang-cl)
#   bench.utc                 the result's utc is now, in UTC (written without gmtime_r)
# Prints one line per check and "BENCH_TEST PASS checks=N" or "BENCH_TEST FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/devjobs/bench_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/devjobs-bench-build.XXXXXX")" || exit 1
WORK="$(mktemp -d "${TMPDIR:-/tmp}/devjobs-bench-work.XXXXXX")" || { rm -rf "$BUILD"; exit 1; }
trap 'rm -rf "$BUILD" "$WORK"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math)
SRC=("$NATIVE"/spurs/pk_job_registry.cpp "$NATIVE"/devjobs/pk_jrec.cpp "$NATIVE"/devjobs/pk_memio.cpp
     "$NATIVE"/devjobs/pk_gate.cpp "$NATIVE"/devjobs/pk_bench.cpp "$HERE/devjobs_demo.cpp" "$HERE/demo_jobs.cpp")
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name extra-flags...
    local name="$1"; shift
    "$CXX" "${FLAGS[@]}" "$@" "${SRC[@]}" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "BENCH_TEST FAIL build $name"; exit 1; }
}
# Every program run goes through `limited NAME CMD...`: a run over LIMIT seconds is stopped and named in a failure of
# its own at the end, so a hang can neither block the check nor pass for a planted fault that was detected.
LIMIT="${TEST_LIMIT:-300}"
limited() {
    local name="$1"; shift
    timeout -k 5 "$LIMIT" "$@"; local rc=$?
    case $rc in 124|137) echo "$name" >> "$BUILD/over_limit";; esac
    return $rc
}
no_hangs() { if [ -s "$BUILD/over_limit" ]; then fail "time limit: over $LIMIT s: $(tr '\n' ' ' < "$BUILD/over_limit")"; fi; }
build devjobs
build fast -DPK_DEMO_TICKS
build slow -DPK_DEMO_TICKS -DPK_DEMO_TICK_SCALE=3
build negctl -DPK_DEMO_TICKS -DPK_JOB_NEGCTL
build spin1 -DPK_DEMO_SPIN=1
build spin8 -DPK_DEMO_SPIN=8
expect() { python3 -B "$HERE/bench_expect.py" "$@"; }

python3 -B "$HERE/make_demo_records.py" "$WORK/rec" --seed 1 > "$WORK/make.log" || { cat "$WORK/make.log"; echo "BENCH_TEST FAIL records"; exit 1; }
echo "     $(cat "$WORK/make.log")"
REC=("$WORK/rec/sum" "$WORK/rec/scale")
FIX=(--warmup 2 --iterations 5)

# run LABEL EXE ARGS...: one bench run into $WORK/LABEL.json; sets RC and LAST, and checks bench.agree.LABEL.
run() {
    local label="$1" exe="$2"; shift 2
    limited "$label" "$BUILD/$exe" bench "$@" --quiet --out "$WORK/$label.json" > "$WORK/$label.log" 2>&1; RC=$?
    LAST="$(tail -1 "$WORK/$label.log")"
    if [ ! -f "$WORK/$label.json" ]; then fail "bench.agree.$label: no result written (exit $RC): $LAST"; return; fi
    if err="$(expect agree "$WORK/$label.json" "$RC" "$LAST" 2>&1)"; then pass "bench.agree.$label: exit $RC, $LAST"
    else fail "bench.agree.$label: $err"; fi
}

# bench.usage: exit 2 and no result written
usage_n=0
usage_case() { # what args...   (each case writes to its own path, which must stay absent)
    local what="$1"; shift
    usage_n=$((usage_n + 1))
    local out="$WORK/usage.$usage_n.json"
    limited "usage: $what" "$BUILD/fast" bench "$@" --out "$out" > "$WORK/usage.log" 2>&1; local rc=$?
    if [ $rc -eq 2 ] && [ ! -e "$out" ]; then pass "bench.usage: $what: exit 2"
    else fail "bench.usage: $what: exit $rc$([ -e "$out" ] && echo ', a result was written')"; head -3 "$WORK/usage.log"; fi
}
# usage_msg what needle args...: usage_case, and the message must name the reason
usage_msg() {
    local what="$1" needle="$2"; shift 2
    usage_case "$what" "$@"
    if grep -qF -- "$needle" "$WORK/usage.log"; then pass "bench.usage: $what: the reason is named ($needle)"
    else fail "bench.usage: $what: exit 2 for another reason: $(head -1 "$WORK/usage.log")"; fi
}
limited "usage: no records" "$BUILD/fast" bench > /dev/null 2>&1; rc=$?
if [ $rc -eq 2 ]; then pass "bench.usage: no records named: exit 2"; else fail "bench.usage: no records named: exit $rc"; fi
usage_case "--iterations 0" "${REC[@]}" --iterations 0
usage_case "--warmup x" "${REC[@]}" --warmup x
usage_case "--job zz" "${REC[@]}" --job zz
usage_case "unknown option" "${REC[@]}" --fast
usage_case "a bar without a baseline" "${REC[@]}" --max-ratio 0.65

# Baselines: the slow build, then the fast build twice (determinism).
run slow slow "${REC[@]}" "${FIX[@]}" --name slow
[ $RC -eq 0 ] || { cat "$WORK/slow.log"; fail "bench.baseline: the slow run did not pass"; }
run fast fast "${REC[@]}" "${FIX[@]}" --name fast
run fast2 fast "${REC[@]}" "${FIX[@]}" --name fast
usage_case "a bar of 0" "${REC[@]}" --baseline "$WORK/slow.json" --max-ratio 0
printf '%s\n' '{"schema": "loom.job-bench-bars/1", "default": 0.65, "jobs": {}}' > "$WORK/bars-valid.json"
usage_msg "a bar and a bars file" "not both" "${REC[@]}" --baseline "$WORK/slow.json" --max-ratio 0.65 --bars "$WORK/bars-valid.json"

for j in "00:000001 sum 1" "00:000002 scale 1"; do
    set -- $j
    if out="$(expect stats "$WORK/fast.json" "$1" "$WORK/rec/$2" 5 "$3" 2>&1)"; then pass "bench.stats.$2: $out"; else fail "bench.stats.$2: $out"; fi
    if out="$(expect stats "$WORK/slow.json" "$1" "$WORK/rec/$2" 5 3 2>&1)"; then pass "bench.stats.$2.slow: $out"; else fail "bench.stats.$2.slow: $out"; fi
done
if out="$(expect identity "$WORK/fast.json" "$BUILD/fast" "${REC[@]}" 2>&1)"; then pass "bench.identity: build and records_digest"; else fail "bench.identity: $out"; fi
if out="$(expect same "$WORK/fast.json" "$WORK/fast2.json" 2>&1)"; then pass "bench.deterministic: two runs equal but for utc"; else fail "bench.deterministic: $out"; fi

# The bar: one parameter flips the verdict, and so does the speed.
run bar_pass fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --max-ratio 0.65
if [ $RC -eq 0 ] && expect ratio "$WORK/bar_pass.json" 00:000001 0.3333333333333333 0.65 && expect ratio "$WORK/bar_pass.json" 00:000002 0.3333333333333333 0.65; then
    pass "bench.bar.pass: $LAST"; else cat "$WORK/bar_pass.log"; fail "bench.bar.pass: exit $RC"; fi
run bar_strict fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --max-ratio 0.2
if [ $RC -eq 1 ] && expect job "$WORK/bar_strict.json" 00:000001 pass false && expect job "$WORK/bar_strict.json" 00:000002 pass false &&
   grep -q '^B 00:000001 .* ratio=0.333 bar=0.200 FAIL' "$WORK/bar_strict.log"; then
    pass "bench.bar.flips_on_bar: $LAST"; else cat "$WORK/bar_strict.log"; fail "bench.bar.flips_on_bar: exit $RC"; fi
run bar_slow slow "${REC[@]}" "${FIX[@]}" --baseline "$WORK/fast.json" --max-ratio 0.65
if [ $RC -eq 1 ] && expect ratio "$WORK/bar_slow.json" 00:000001 3 0.65 && expect job "$WORK/bar_slow.json" 00:000002 pass false; then
    pass "bench.bar.flips_on_speed: $LAST"; else cat "$WORK/bar_slow.log"; fail "bench.bar.flips_on_speed: exit $RC"; fi

# A port's bars file.
printf '%s\n' '{"schema": "loom.job-bench-bars/1", "default": 0.65, "jobs": {"00:000002": 0.2}}' > "$WORK/bars.json"
run bars_file fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --bars "$WORK/bars.json"
if [ $RC -eq 1 ] && expect job "$WORK/bars_file.json" 00:000001 pass true && expect job "$WORK/bars_file.json" 00:000002 pass false &&
   expect ratio "$WORK/bars_file.json" 00:000002 0.3333333333333333 0.2; then
    pass "bench.bar.file: a per-job bar fails that job only: $LAST"; else cat "$WORK/bars_file.log"; fail "bench.bar.file: per-job bar"; fi
printf '%s\n' '{"schema": "loom.job-bench-bars/1", "default": null, "jobs": {"00:000001": 0.65}}' > "$WORK/bars1.json"
run bars_one fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --bars "$WORK/bars1.json"
if [ $RC -eq 0 ] && expect ratio "$WORK/bars_one.json" 00:000001 0.3333333333333333 0.65 && expect ratio "$WORK/bars_one.json" 00:000002 0.3333333333333333 none; then
    pass "bench.bar.file: a job with no entry and no default has no bar"; else cat "$WORK/bars_one.log"; fail "bench.bar.file: no entry"; fi
for bad in '{"schema": "loom.job-bench-bars/1", "default": -1, "jobs": {}}' '{"schema": "loom.job-bench-bars/1", "jobs": {"one": 0.5}}' \
           '{"schema": "loom.job-bench-bars/2", "default": 0.65, "jobs": {}}' '{"schema": "loom.job-bench-bars/1", "default": 0.65, "jobs": {}'; do
    printf '%s\n' "$bad" > "$WORK/badbars.json"
    usage_case "bars file $bad" "${REC[@]}" --baseline "$WORK/slow.json" --bars "$WORK/badbars.json"
done

run no_bar fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json"
if [ $RC -eq 0 ] && expect ratio "$WORK/no_bar.json" 00:000001 0.3333333333333333 none; then pass "bench.no_bar: ratios reported without a bar"; else cat "$WORK/no_bar.log"; fail "bench.no_bar"; fi

# A baseline that lacks a job.
run slow_sum slow "${REC[@]}" "${FIX[@]}" --job 1
run base_gap fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow_sum.json" --max-ratio 0.65
if [ $RC -eq 1 ] && expect job "$WORK/base_gap.json" 00:000001 pass true && expect job "$WORK/base_gap.json" 00:000002 pass false &&
   expect job "$WORK/base_gap.json" 00:000002 ratio null && grep -q 'no baseline' "$WORK/base_gap.log"; then
    pass "bench.baseline.job_missing: a job with a bar and no baseline fails"; else cat "$WORK/base_gap.log"; fail "bench.baseline.job_missing: with a bar"; fi
run base_gap_nobar fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow_sum.json"
if [ $RC -eq 0 ] && expect job "$WORK/base_gap_nobar.json" 00:000002 ratio null; then
    pass "bench.baseline.job_missing: without a bar it passes, ratio null"; else cat "$WORK/base_gap_nobar.log"; fail "bench.baseline.job_missing: without a bar"; fi

# A bars-file entry for a job with no records fails that job, unless --job leaves it out; unknown fields are refused.
printf '%s\n' '{"schema": "loom.job-bench-bars/1", "default": null, "jobs": {"00:000009": 0.65}}' > "$WORK/bars9.json"
run bars_none fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --bars "$WORK/bars9.json"
if [ $RC -eq 1 ] && expect keys "$WORK/bars_none.json" 00:000001 00:000002 00:000009 && expect job "$WORK/bars_none.json" 00:000009 pass false &&
   grep -q '(00:000009: no records)' <<< "$LAST"; then pass "bench.bar.no_records: a bar for a job without records fails it: $LAST"
else cat "$WORK/bars_none.log"; fail "bench.bar.no_records: exit $RC"; fi
run bars_none_sel fast "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --bars "$WORK/bars9.json" --job 1 --job 2
if [ $RC -eq 0 ] && expect keys "$WORK/bars_none_sel.json" 00:000001 00:000002; then pass "bench.bar.no_records: --job leaves it out"
else cat "$WORK/bars_none_sel.log"; fail "bench.bar.no_records: with --job"; fi
printf '%s\n' '{"schema": "loom.job-bench-bars/1", "default": 0.65, "jobs": {}, "max": 2}' > "$WORK/bars-extra.json"
usage_msg "an unknown field in the bars file" "unknown field max" "${REC[@]}" --baseline "$WORK/slow.json" --bars "$WORK/bars-extra.json"

# A baseline timed on another record set for a job (a subset of Demo.Sum's records) is refused, naming the job.
mkdir -p "$WORK/rec/sum_part"
part=("$WORK/rec/sum"/*.pkjr)
cp "${part[@]:0:5}" "$WORK/rec/sum_part/"
run slow_part slow "$WORK/rec/sum_part" "$WORK/rec/scale" "${FIX[@]}" --name slow-part
usage_msg "a baseline of another record set" "00:000001" "${REC[@]}" --baseline "$WORK/slow_part.json"
if grep -q 'another record set' "$WORK/usage.log"; then pass "bench.baseline.other_records: $(head -1 "$WORK/usage.log")"; else cat "$WORK/usage.log"; fail "bench.baseline.other_records: message"; fi

# Refused baselines.
usage_case "a missing baseline" "${REC[@]}" --baseline "$WORK/none.json"
# slow.json is a good baseline above; this copy differs from it in the schema's version alone.
sed 's|"schema": "loom.job-bench/1"|"schema": "loom.job-bench/2"|' "$WORK/slow.json" > "$WORK/schema2.json"
if cmp -s "$WORK/slow.json" "$WORK/schema2.json"; then fail "bench.baseline.refused: the schema was not changed"; fi
usage_msg "a baseline of another schema" "not a loom.job-bench/1 result" "${REC[@]}" --baseline "$WORK/schema2.json"
limited steady "$BUILD/devjobs" bench "${REC[@]}" "${FIX[@]}" --quiet --out "$WORK/steady.json" > "$WORK/steady.log" 2>&1; steady_rc=$?
usage_case "a baseline of another clock" "${REC[@]}" --baseline "$WORK/steady.json"
if [ -f "$WORK/steady.json" ] && grep -q 'another clock' "$WORK/usage.log"; then pass "bench.baseline.refused: the clocks are named"; else cat "$WORK/usage.log"; fail "bench.baseline.refused: clock message"; fi

# Records and selection.
mkdir -p "$WORK/empty"
run empty fast "$WORK/empty" "${FIX[@]}"
if [ $RC -eq 1 ] && grep -q 'no records' <<< "$LAST" && expect keys "$WORK/empty.json"; then pass "bench.empty_records: $LAST"; else cat "$WORK/empty.log"; fail "bench.empty_records: exit $RC"; fi
run sel_none fast "${REC[@]}" "${FIX[@]}" --job 9
if [ $RC -eq 1 ] && grep -q 'empty selection' <<< "$LAST"; then pass "bench.empty_selection: an unrecorded key: $LAST"; else cat "$WORK/sel_none.log"; fail "bench.empty_selection: unrecorded key"; fi
mkdir -p "$WORK/other"
python3 -B - "$WORK/other/k.pkjr" "$NATIVE/devjobs" <<'PY' || fail "bench.empty_selection: could not write the record"
import sys
sys.path.insert(0, sys.argv[2])
import pkjr
pkjr.Record("demo.kernel").add("in.params", b"\0" * 4).add("out.v", b"\1").write(sys.argv[1])
PY
run sel_other fast "$WORK/other" "${FIX[@]}"
if [ $RC -eq 1 ] && grep -q 'empty selection' <<< "$LAST" && grep -q '"skipped": 1' "$WORK/sel_other.json"; then
    pass "bench.empty_selection: records of other units only: $LAST"; else cat "$WORK/sel_other.log"; fail "bench.empty_selection: other units"; fi
run sel_partial fast "${REC[@]}" "${FIX[@]}" --job 00:000001 --job 9
if [ $RC -eq 1 ] && expect keys "$WORK/sel_partial.json" 00:000001 00:000009 && expect job "$WORK/sel_partial.json" 00:000009 records 0; then
    pass "bench.empty_selection: one selected key without records fails the run"; else cat "$WORK/sel_partial.log"; fail "bench.empty_selection: partial"; fi
run sel_two fast "${REC[@]}" "$WORK/other" "${FIX[@]}" --job 2
if [ $RC -eq 0 ] && expect keys "$WORK/sel_two.json" 00:000002 && grep -q '"skipped": 37' "$WORK/sel_two.json"; then
    pass "bench.selection: --job 2 benches one job, 37 records skipped"; else cat "$WORK/sel_two.log"; fail "bench.selection"; fi
printf 'not a record\n' > "$WORK/junk.pkjr"
run unreadable fast "$WORK/rec/sum" "$WORK/junk.pkjr" "${FIX[@]}"
if [ $RC -eq 1 ] && grep -q '"unreadable": 1' "$WORK/unreadable.json"; then pass "bench.unreadable: $LAST"; else cat "$WORK/unreadable.log"; fail "bench.unreadable"; fi

# A result that can't be written: /dev/full refuses the bytes when the file is closed, as a full disk does.
unwritable() { # exe: the run fails, prints no BENCH PASS line, names the file, keeps the older result, leaves no .tmp
    local out="$WORK/unwritable.$1.json" rc
    cp "$WORK/slow.json" "$out" && ln -s /dev/full "$out.tmp" || return 1
    limited "unwritable $1" "$BUILD/$1" bench "${REC[@]}" "${FIX[@]}" --quiet --out "$out" > "$WORK/unwritable.log" 2>&1; rc=$?
    [ $rc -eq 1 ] && ! grep -q '^BENCH PASS' "$WORK/unwritable.log" && [ ! -L "$out.tmp" ] && cmp -s "$WORK/slow.json" "$out" &&
        [ "$(tail -1 "$WORK/unwritable.log")" = "BENCH FAIL: cannot write the result to $out" ]
}
if unwritable fast; then pass "bench.out.unwritable: $(tail -1 "$WORK/unwritable.log")"; else cat "$WORK/unwritable.log"; fail "bench.out.unwritable"; fi
sed 's/if (!pass) std::printf("%s/std::printf("%s/' "$NATIVE/devjobs/pk_bench.cpp" > "$BUILD/pk_bench_plant.cpp"
if cmp -s "$NATIVE/devjobs/pk_bench.cpp" "$BUILD/pk_bench_plant.cpp"; then fail "bench.out.unwritable: the plant changed nothing"; fi
SRC=("${SRC[@]/#"$NATIVE/devjobs/pk_bench.cpp"/"$BUILD/pk_bench_plant.cpp"}")
build early_verdict -DPK_DEMO_TICKS -I "$NATIVE/devjobs"
if unwritable early_verdict; then fail "bench.out.unwritable: planted early verdict not detected"
elif grep -q '^BENCH PASS' "$WORK/unwritable.log"; then pass "bench.out.unwritable: planted early verdict detected"
else cat "$WORK/unwritable.log"; fail "bench.out.unwritable: the planted build failed for another reason"; fi

# A body that is not exact is refused, not timed.
run not_exact negctl "${REC[@]}" "${FIX[@]}" --baseline "$WORK/slow.json" --max-ratio 0.65
if [ $RC -eq 1 ] && expect job "$WORK/not_exact.json" 00:000001 calls 0 && expect job "$WORK/not_exact.json" 00:000001 median_ns null &&
   expect job "$WORK/not_exact.json" 00:000002 calls 0 && grep -q '^B 00:000001 .* FAIL not exact' "$WORK/not_exact.log"; then
    pass "bench.not_exact: the planted-fault build is refused: $LAST"; else cat "$WORK/not_exact.log"; fail "bench.not_exact: exit $RC"; fi

for r in fast bar_strict empty not_exact; do
    if out="$(expect schema "$WORK/$r.json" 2>&1)"; then pass "bench.schema.$r: $out"; else fail "bench.schema.$r: $out"; fi
done

# Smoke only: the default build on the real clock (no timing compared).
if [ $steady_rc -eq 0 ] && grep -q '"clock": "std::chrono::steady_clock"' "$WORK/steady.json" && grep -q '^BENCH PASS .* clock=std::chrono::steady_clock' "$WORK/steady.log"; then
    pass "bench.smoke.steady_clock: $(tail -1 "$WORK/steady.log")"; else cat "$WORK/steady.log"; fail "bench.smoke.steady_clock: exit $steady_rc"; fi
if out="$(python3 -B - "$WORK/steady.json" <<'PY' 2>&1
import datetime, json, sys
u = json.load(open(sys.argv[1]))["utc"]
t = datetime.datetime.strptime(u, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
d = abs((datetime.datetime.now(datetime.timezone.utc) - t).total_seconds())
print(u) if d < 600 else sys.exit("utc %s is %d s from now" % (u, d))
PY
)"; then pass "bench.utc: $out"; else fail "bench.utc: $out"; fi

# The timed span holds the body, not the harness: on the real clock, 8x the compute in Demo.Scale (the same outputs)
# must fail a 1.2 bar against the 1x build, and the 1x build must pass it against the 8x one. A margin this wide holds
# on a loaded machine; a harness that costs far more than the body (a lookup per byte) hides it.
HFIX=(--warmup 5 --iterations 60 --job 2)
limited spin1 "$BUILD/spin1" bench "$WORK/rec/scale" "${HFIX[@]}" --quiet --out "$WORK/spin1.json" > "$WORK/spin1.log" 2>&1
limited spin8 "$BUILD/spin8" bench "$WORK/rec/scale" "${HFIX[@]}" --quiet --out "$WORK/spin8.json" > "$WORK/spin8.log" 2>&1
limited spin8_bar "$BUILD/spin8" bench "$WORK/rec/scale" "${HFIX[@]}" --quiet --baseline "$WORK/spin1.json" --max-ratio 1.2 > "$WORK/h8.log" 2>&1; rc8=$?
limited spin1_bar "$BUILD/spin1" bench "$WORK/rec/scale" "${HFIX[@]}" --quiet --baseline "$WORK/spin8.json" --max-ratio 1.2 > "$WORK/h1.log" 2>&1; rc1=$?
if [ $rc8 -eq 1 ] && grep -q 'over the bar 1.200' "$WORK/h8.log"; then pass "bench.harness: 8x compute fails a 1.2 bar: $(grep '^B ' "$WORK/h8.log" | grep -o 'ratio=[0-9.]*')"
else tail -3 "$WORK/h8.log"; fail "bench.harness: 8x compute passed a 1.2 bar (exit $rc8): the harness dominates the timed span"; fi
if [ $rc1 -eq 0 ]; then pass "bench.harness: 1x against the 8x baseline passes: $(grep '^B ' "$WORK/h1.log" | grep -o 'ratio=[0-9.]*')"
else tail -3 "$WORK/h1.log"; fail "bench.harness: 1x against 8x (exit $rc1)"; fi

# Includes checked, not built with clang-cl: standard headers only, and no POSIX calls by name.
bad="$(grep -E '^#include <' "$NATIVE/devjobs/pk_bench.cpp" | grep -vE '<(algorithm|chrono|cmath|cstdint|cstdio|cstdlib|cstring|ctime|filesystem|map|string|system_error|utility|vector)>')"
posix="$(grep -nE 'gmtime_r|localtime_r|clock_gettime|gettimeofday|unistd|sys/|dirent|pthread' "$NATIVE/devjobs/pk_bench.cpp")"
if [ -z "$bad$posix" ]; then pass "bench.portable: includes checked: standard headers only, no POSIX calls"; else fail "bench.portable: $bad $posix"; fi

no_hangs
if [ $fails -eq 0 ]; then echo "BENCH_TEST PASS checks=$checks"; exit 0; fi
echo "BENCH_TEST FAIL $fails/$checks"; exit 1
