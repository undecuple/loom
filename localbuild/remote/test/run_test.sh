#!/usr/bin/env bash
# Remote kit test, offline: a fake runner client (test/fake_client.py) stands in for the build server, so this checks
# the booking gate, staging, hold and gdext end to end with a synthetic lift, and the refusals. Run in the nix shell:
#   nix develop ./nix -c localbuild/remote/test/run_test.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
kit=$(cd "$here/../../.." && pwd)
out=$(mktemp -d "${TMPDIR:-/tmp}/port-remote-test.XXXXXX")
trap 'rm -rf "$out"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
export LOOM_ROOT=$kit FAKE_WORK=$out/server FAKE_COMMANDS=$kit/localbuild/remote/port.commands FAKE_ENTRY=$here/entry.sh
remote() { python3 -I "$kit/localbuild/remote/remote.py" "$@"; }
mkdir -p "$out/cert"
fmt='%Y-%m-%d %H:%M'
cat >"$out/bookings.md" <<EOF
## main
| # | Project | Start | End | Purpose | Quiet CPU | Status |
|---|---|---|---|---|---|---|
| c-ok | testport | 2020-01-01 10:00 | 2020-01-01 11:00 | in the wrong table | no | booked |

## builds

| # | Project | Start | End | Job (cores / memory) | Status |
|---|---|---|---|---|---|
| c-ok | testport (dev) | $(date -d '-1 hour' +"$fmt") | $(date -d '+1 hour' +"$fmt") | test build (4 / 8 GB) | booked |
| c-old | testport | 2020-01-01 10:00 | 2020-01-01 11:00 | old | done 10:40 |
| c-other | otherport | $(date -d '-1 hour' +"$fmt") | $(date -d '+1 hour' +"$fmt") | other | booked |
| c-later | testport | after c-ok ends | about 60 min later | queued | booked |
| c-future | testport | $(date -d '+2 hour' +"$fmt") | $(date -d '+3 hour' +"$fmt") | later | booked |
| c-gone | testport | $(date -d '-3 hour' +"$fmt") | $(date -d '-2 hour' +"$fmt") | earlier | booked |
EOF
book=(--bookings "$out/bookings.md" --table builds --project testport)

echo "== booking gate"
remote check-booking "${book[@]}" --booking c-ok >/dev/null || fail "a current booking was refused"
remote check-booking "${book[@]}" --booking c-later | grep -q "status checked only" || fail "a queued booking"
for bad in c-old c-other c-future c-gone c-none; do
  remote check-booking "${book[@]}" --booking "$bad" >/dev/null 2>&1 && fail "booking $bad was accepted"
done
remote check-booking --bookings "$out/bookings.md" --project testport --booking c-ok >/dev/null 2>&1 \
  && fail "a booking check without a table name"
LOOM_BOOKING_TABLE=builds remote check-booking --bookings "$out/bookings.md" --project testport --booking c-ok >/dev/null \
  || fail "the table name from LOOM_BOOKING_TABLE"
remote check-booking --bookings "$out/bookings.md" --table main --project testport --booking c-ok >/dev/null 2>&1 \
  && fail "a row of another table was accepted"
echo "ok: current and queued bookings pass; done, foreign, future, past and missing rows, other tables and a missing table name are refused"

echo "== staging (tracked files only)"
repo=$out/repo
mkdir -p "$repo/port/src" "$repo/local"
cp "$kit/localbuild/gdext/test/liftext/src/entry.cpp" "$repo/port/src/"
printf 'entry.cpp\n' >"$repo/port/sources.txt"
printf 'local/\n' >"$repo/.gitignore"
echo private >"$repo/local/data.bin"
git -C "$repo" init -q && git -C "$repo" add -A
git -C "$repo" -c user.name=t -c user.email=t@example.invalid commit -q -m port
echo untracked >"$repo/port/src/scratch.cpp"
cat >"$out/remote.json" <<'EOF'
{"name": "liftprobe", "source_root": "port/src", "sources": "port/sources.txt", "lift_ref": "REF",
 "lift_unity": 0, "lift_jobs": 2}
EOF
remote stage --repo "$repo" --path port --path local --manifest "$out/remote.json" --out "$out/tree-ignored" \
  >/dev/null 2>&1 && fail "an ignored folder was staged"
remote stage --repo "$repo" --path port --manifest "$out/remote.json" --out "$out/tree" >/dev/null || fail "stage"
[[ -f $out/tree/port/src/entry.cpp && -f $out/tree/remote.json ]] || fail "staged tree is incomplete"
[[ ! -e $out/tree/port/src/scratch.cpp && ! -e $out/tree/local ]] || fail "untracked or ignored files were staged"
ln -s /etc/hostname "$repo/port/link" && git -C "$repo" add -A && git -C "$repo" -c user.name=t \
  -c user.email=t@example.invalid commit -q -m link
remote stage --repo "$repo" --path port --manifest "$out/remote.json" --out "$out/tree2" >/dev/null 2>&1 \
  && fail "a tracked link was staged"
echo "ok: only tracked files are staged; ignored folders and links are refused"

echo "== hold a lift, then build against it (fake server)"
python3 "$kit/localbuild/gdext/test/synth_lift.py" "$out/lift" --functions 3000 --chunks 6 >"$out/synth.log"
expect=$(sed -n 's/.*expect gpr\[3\] = \([0-9]*\).*/\1/p' "$out/synth.log")
remote stage-lift --lift "$out/lift" --out "$out/lifttree" >/dev/null || fail "stage-lift"
remote run "${book[@]}" --booking c-gone --cert "$out/cert" --client "$here/fake_client.py" --cmd hold \
  --tree "$out/lifttree" --out "$out/outputs/refused" >/dev/null 2>&1 && fail "a run without a current booking"
env -u LOOM_RUNNER_CLIENT python3 -I "$kit/localbuild/remote/remote.py" run "${book[@]}" --booking c-ok --cert "$out/cert" \
  --cmd hold --tree "$out/lifttree" --out "$out/outputs/noclient" >/dev/null 2>&1 && fail "a run without a runner client"
[[ -z $(ls -A "$out/server/src" 2>/dev/null) ]] || fail "something was submitted without a booking or a client"
remote run "${book[@]}" --booking c-ok --cert "$out/cert" --client "$here/fake_client.py" --cmd hold \
  --tree "$out/lifttree" --out "$out/outputs/hold" --poll 0.1 >"$out/hold.log" 2>&1 || { cat "$out/hold.log"; fail "hold"; }
ref=$(sed -n 's/.*"lift_ref": "\([a-z0-9-]*\)".*/\1/p' "$out/hold.log")
[[ -n $ref ]] || { cat "$out/hold.log"; fail "hold printed no lift_ref"; }
python3 - "$out/outputs/hold/result/receipt.json" <<'PY' || fail "hold receipt"
import json, sys
r = json.load(open(sys.argv[1]))
assert r["kind"] == "lift" and r["files"] == 8 and len(r["sha256"]) == 64 and r["bytes"] > 0, r
PY
sed -i "s/\"REF\"/\"$ref\"/" "$out/tree/remote.json"
remote run "${book[@]}" --booking c-ok --cert "$out/cert" --client "$here/fake_client.py" --cmd gdext \
  --tree "$out/tree" --out "$out/outputs/build" --jobs 4 --poll 0.1 >"$out/build.log" 2>&1 \
  || { cat "$out/build.log"; tail -30 "$out"/server/logs/*.log; fail "gdext run"; }
res=$out/outputs/build/result
python3 - "$res" <<'PY' || fail "gdext results"
import json, os, sys
res = sys.argv[1]
m = json.load(open(os.path.join(res, "measure.json")))
assert [p["phase"] for p in m["phases"]] == ["configure", "compile lift", "compile rest and link"], m
assert all(p["status"] == 0 for p in m["phases"]) and m["library_mb"] > 0, m
t = json.load(open(os.path.join(res, "toolchain.json")))
assert t["clang"] and t["clang"].startswith("clang version 21"), t
assert t["jobs"] == 4 and t["ninja_jobs"] == 4, t
args = json.load(open(os.path.join(res, "configure-args.json")))
assert "-DPORT_LIFT_JOBS=2" in args and any(a.startswith("-DPORT_LIFT_DIR=") and a.endswith("/src/" + a.rsplit("/", 1)[1]) for a in args), args
assert os.path.isfile(os.path.join(res, "libliftprobe.so")), os.listdir(res)
assert json.load(open(os.path.join(os.path.dirname(res), "request", "status.json")))["exit"] == 0
PY
grep -q '"phase": "compile lift"' "$out/build.log" || fail "run did not print measure.json"
nm -D --defined-only "$res/libliftprobe.so" | grep -q " T liftprobe_init$" || fail "entry missing"
nm -D --defined-only "$res/libliftprobe.so" | grep -q "func_" && fail "lifted symbols exported"
ls -a "$out/server/build" | grep -q '^\.tree-' && fail "the build tree was left on the server"
mkdir -p "$out/proj" && cp "$kit/localbuild/gdext/test/project/quit.gd" "$out/proj/" && cp "$res/libliftprobe.so" "$out/proj/"
printf 'config_version=5\n' >"$out/proj/project.godot"
printf '[configuration]\nentry_symbol = "liftprobe_init"\ncompatibility_minimum = "4.7"\n\n[libraries]\nlinux.x86_64 = "res://libliftprobe.so"\n' \
  >"$out/proj/liftprobe.gdextension"
mkdir -p "$out/proj/.godot" && printf 'res://liftprobe.gdextension\n' >"$out/proj/.godot/extension_list.cfg"
PORT_GDEXT_PROBE=$out/lift.txt godot --headless --path "$out/proj" --script res://quit.gd >"$out/godot.log" 2>&1 \
  || { cat "$out/godot.log"; fail "godot run of the fetched library"; }
[[ $(<"$out/lift.txt") == "functions=3000 gpr3=$expect expect=$expect" ]] || fail "fetched library gave '$(<"$out/lift.txt")'"
echo "ok: lift held once, built by reference, measured, fetched to the output folder and run in Godot (gpr3=$expect)"

echo "== server-side refusals"
bad() {  # bad LABEL JSON: build.py must refuse this remote.json with exit 2
  local id=bad$RANDOM; mkdir -p "$out/server/src/$id" "$out/server/build/$id"
  cp -r "$out/tree/port" "$out/server/src/$id/"; printf '%s' "$2" >"$out/server/src/$id/remote.json"
  RUNNER_SRC=$out/server/src/$id RUNNER_BUILD=$out/server/build/$id python3 -I "$kit/localbuild/remote/build.py" \
    gdext "$id" --jobs 1 >"$out/bad.log" 2>&1 && fail "$1 was accepted"
  grep -q "remote: refused" "$out/bad.log" || { cat "$out/bad.log"; fail "$1: no refusal message"; }
}
base='"name": "liftprobe", "source_root": "port/src", "sources": "port/sources.txt"'
bad "a missing lift_ref" "{$base, \"lift_ref\": \"0123abcd\"}"
bad "a lift_ref path" "{$base, \"lift_ref\": \"../src\"}"
bad "a parent path" "{\"name\": \"liftprobe\", \"source_root\": \"../..\", \"sources\": \"port/sources.txt\"}"
bad "an absolute path" "{\"name\": \"liftprobe\", \"source_root\": \"/etc\", \"sources\": \"port/sources.txt\"}"
bad "an unknown key" "{$base, \"shell\": \"true\"}"
bad "a reserved cache value" "{$base, \"cmake\": {\"PORT_LIFT_DIR\": \"/etc\"}}"
bad "the runtime headers redirected" "{$base, \"cmake\": {\"PORT_LIFT_RUNTIME_DIR\": \"/work/src\"}}"
bad "a foreign cache value" "{$base, \"cmake\": {\"CMAKE_CXX_COMPILER_LAUNCHER\": \"sh\"}}"
bad "shell text in flags" "{$base, \"lift\": \"port\", \"lift_flags\": \"-O2;\$(id)\"}"
bad "too many lift jobs" "{$base, \"lift\": \"port\", \"lift_jobs\": 999}"
bad "a bad name" "{\"name\": \"lift probe\", \"source_root\": \"port/src\", \"sources\": \"port/sources.txt\"}"
id=badhold; mkdir -p "$out/server/src/$id" "$out/server/build/$id"; cp "$out/lift"/* "$out/server/src/$id/"
echo x >"$out/server/src/$id/notes.txt"
RUNNER_SRC=$out/server/src/$id RUNNER_BUILD=$out/server/build/$id python3 -I "$kit/localbuild/remote/build.py" \
  hold "$id" --jobs 1 >/dev/null 2>&1 && fail "hold accepted a non-lift file"
echo "ok: missing or escaping lift refs, parent and absolute paths, unknown keys, reserved or foreign cache values, lift jobs,"
echo "    shell text in flags, bad names and non-lift files in a hold are refused"
echo "remote test: PASS"
