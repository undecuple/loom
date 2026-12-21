#!/usr/bin/env bash
# Record capture, gate and shrink on a synthetic replay run (no game code or data):
#   - capdemo replays a made-up workload of three synthetic bodies (Demo.Sum, Demo.Scale, Demo.Bump), capturing every
#     call with pkdev::capture_job (devjobs/pk_capture.*); three runs, two of them identical;
#   - devjobs/capture.py collects them (identical calls kept once) and gates them with the same bodies: every record
#     must replay EXACT, which proves the capture (reads after the call's own writes, CAS stores, events included);
#   - the same records gated with the planted-fault build (-DPK_JOB_NEGCTL) must fail exactly where the faults are
#     (Sum with more than 3 words, Scale with more than 1 float; never Bump). Every failing record is shrunk; each
#     shrunk record must still fail the same way under that build, pass under the correct one, and be no larger;
#   - a record padded with 4 KiB of memory the body never reads must shrink to the 20 bytes it does read;
#   - refusals: a file that isn't a record, and gating with nothing collected.
# Prints "JOBCAPTURE PASS checks=N" or "JOBCAPTURE FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/capture/run_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/jobcapture-build.XXXXXX")"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/jobcapture-work.XXXXXX")"
trap 'rm -rf "$BUILD" "$WORK"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math)
SRC=("$NATIVE"/spurs/pk_job_registry.cpp "$NATIVE"/devjobs/pk_jrec.cpp "$NATIVE"/devjobs/pk_memio.cpp
     "$NATIVE"/devjobs/pk_gate.cpp "$NATIVE"/devjobs/pk_capture.cpp "$NATIVE"/test/devjobs/demo_jobs.cpp
     "$HERE/capture_demo.cpp")
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name extra-flags...
    local name="$1"; shift
    "$CXX" "${FLAGS[@]}" "$@" "${SRC[@]}" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "JOBCAPTURE FAIL build $name"; exit 1; }
}
build capdemo
build capdemo_negctl -DPK_JOB_NEGCTL
build capdemo_asan -g -fsanitize=address,undefined -fno-sanitize-recover=all
CAP=(python3 -B "$NATIVE/devjobs/capture.py")

ok=1
for run in "run1 1" "run2 1" "run3 2"; do
    set -- $run; mkdir -p "$WORK/$1"
    "$BUILD/capdemo" replay "$WORK/$1" --seed "$2" > "$WORK/$1.log" || ok=0
done
mkdir -p "$WORK/asan"; "$BUILD/capdemo_asan" replay "$WORK/asan" --seed 3 > "$WORK/asan.log" 2>&1 || mkdir -p "$WORK/asan-failed"
[ $ok -eq 1 ] && pass "replay: $(cat "$WORK/run1.log")" || fail "replay"
[ -d "$WORK/asan-failed" ] && { tail -5 "$WORK/asan.log"; fail "replay under ASan+UBSan"; } || pass "replay under ASan+UBSan: $(tail -1 "$WORK/asan.log")"

out="$("${CAP[@]}" collect "$WORK/out" "$WORK/run1" "$WORK/run2" "$WORK/run3")"
# 3 runs x 36 calls; run2 repeats run1, and run3 shares one call with it (Scale with no floats): 71 distinct.
[ "$out" = "COLLECT records=108 new=71 into $WORK/out/records" ] && pass "collect: identical calls kept once: $out" || fail "collect: $out"

if out="$("${CAP[@]}" gate "$WORK/out" --devjobs "$BUILD/capdemo")" && grep -q '^CAPTURE PASS records=71 units=3$' <<< "$out"; then
    pass "the same bodies replay every capture exactly: $(tail -1 <<< "$out")"
else echo "$out" | head; fail "the same bodies replay every capture exactly"; fi
[ -f "$WORK/out/results/job_1.json" ] && pass "gate results written for job_status" || fail "gate results missing"

out="$("${CAP[@]}" gate "$WORK/out" --devjobs "$BUILD/capdemo_negctl")"; rc=$?
echo "$out" | grep -E '^(FAIL|SHRUNK)' | head -4 | sed 's/^/     /'
if [ $rc -eq 1 ] && grep -q '^CAPTURE FAIL records=71 ' <<< "$out"; then pass "planted faults fail: $(tail -1 <<< "$out")"; else echo "$out" | tail -3; fail "planted faults not reported"; fi
if python3 -B - "$WORK/out" "$NATIVE/devjobs" <<'PY'
import json, os, struct, sys
out, devjobs = sys.argv[1], sys.argv[2]
sys.path.insert(0, devjobs)
import pkjr
report = json.load(open(os.path.join(out, "capture.json")))
bad = []
for r in report["records"]:
    rec = pkjr.read(os.path.join(out, r["file"]))
    params = rec.find("in.params")[3]
    count = struct.unpack(">I", params[4:8])[0]
    should_fail = (rec.unit == "job:1" and count > 3) or (rec.unit == "job:2" and count > 1)
    if (r["verdict"] != "EXACT") != should_fail:
        bad.append((r["file"], r["verdict"], count))
    if r["verdict"] != "EXACT" and "shrunk" not in r:
        bad.append((r["file"], "not shrunk"))
assert not bad, bad
failing = [r for r in report["records"] if r["verdict"] != "EXACT"]
assert failing and all(r["verdict"] == "DIFF" for r in failing), failing[:2]
assert all(r["shrunk"]["in_bytes"][1] <= r["shrunk"]["in_bytes"][0] for r in failing)
sums = [r for r in failing if r["unit"] == "job:1"]
assert sums and all(r["shrunk"]["in_bytes"][1] == r["shrunk"]["in_bytes"][0] - 8 for r in sums), sums[:2]
print("failing=%d (sum %d, scale %d)" % (len(failing), len(sums), len(failing) - len(sums)))
PY
then pass "exactly the planted-fault records fail, each shrunk; Sum loses its 8 unread output bytes"; else fail "failing set or shrink sizes"; fi

# Each shrunk record: the same failure under the planted build, a pass under the correct one.
same=1; clean=1
for unit_dir in "$WORK"/out/shrunk/*/; do
    for f in "$unit_dir"*.pkjr; do
        unit="$(python3 -B -c "import sys; sys.path.insert(0, '$NATIVE/devjobs'); import pkjr; print(pkjr.read('$f').unit)")"
        orig="$WORK/out/records/$(basename "$unit_dir")/$(basename "$f")"
        a="$("$BUILD/capdemo_negctl" gate "$unit" "$orig" | grep '^R ' | sed "s|$orig||")"
        b="$("$BUILD/capdemo_negctl" gate "$unit" "$f" | grep '^R ' | sed "s|$f||")"
        [ "$a" = "$b" ] || { same=0; echo "  $f: $a | $b"; }
        "$BUILD/capdemo" gate "$unit" "$f" --quiet > /dev/null || clean=0
    done
done
[ $same -eq 1 ] && pass "shrunk records fail the same way under the planted build" || fail "a shrunk record fails differently"
[ $clean -eq 1 ] && pass "shrunk records pass under the correct bodies" || fail "a shrunk record fails under the correct bodies"

# A padded record: 4 KiB of memory around 5 words the body reads; it must shrink to those 20 bytes.
mkdir -p "$WORK/run4"
python3 -B - "$WORK/run4/padded.pkjr" "$NATIVE/devjobs" <<'PY'
import struct, sys
sys.path.insert(0, sys.argv[2])
import pkjr
words = [0x01020304 * (i + 1) & 0xFFFFFFFF for i in range(5)]
total, h = 0, 0x9E3779B9
for v in words:
    total = (total + v) & 0xFFFFFFFF
    h = ((h ^ v) * 16777619) & 0xFFFFFFFF
mem = bytearray(range(256)) * 16                       # 4 KiB at 0x20000
mem[0x400:0x414] = struct.pack(">5I", *words)          # the words at 0x20400
r = pkjr.Record("job:1").add("in.params", struct.pack(">5I", 0x20400, 5, 0x50000, 0, 0))
r.add("in.mem", bytes(mem), ea=0x20000).meta("note", "synthetic padding")
r.add("out.mem", struct.pack(">2I", total, h), ea=0x50000).add("out.status", b"\0\0\0\0").add("out.events", b"")
r.write(sys.argv[1])
PY
"${CAP[@]}" collect "$WORK/pad" "$WORK/run4" > /dev/null
out="$("${CAP[@]}" gate "$WORK/pad" --devjobs "$BUILD/capdemo_negctl")"
if grep -q 'in.mem 4096 -> 20 bytes, blobs 6 -> 5' <<< "$out"; then pass "padded record shrinks to the bytes read: $(grep '^SHRUNK' <<< "$out" | sed 's/.*: //')"; else echo "$out"; fail "padded record"; fi
if "$BUILD/capdemo" gate job:1 "$WORK"/pad/shrunk/job_1/*.pkjr --quiet > /dev/null; then pass "the shrunk padded record passes under the correct body"; else fail "shrunk padded record under the correct body"; fi

# Refusals.
mkdir -p "$WORK/junk" && echo "not a record" > "$WORK/junk/x.pkjr"
"${CAP[@]}" collect "$WORK/junkout" "$WORK/junk" > /dev/null 2>&1; rc=$?
[ $rc -eq 2 ] && [ ! -d "$WORK/junkout/records" ] && pass "a file that isn't a record: exit 2, nothing copied" || fail "junk record: exit $rc"
"${CAP[@]}" gate "$WORK/empty" --devjobs "$BUILD/capdemo" > /dev/null 2>&1; rc=$?
[ $rc -eq 2 ] && pass "gate with nothing collected: exit 2" || fail "gate with nothing collected: exit $rc"

if [ $fails -eq 0 ]; then echo "JOBCAPTURE PASS checks=$checks"; exit 0; fi
echo "JOBCAPTURE FAIL $fails/$checks"; exit 1
