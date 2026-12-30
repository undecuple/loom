#!/usr/bin/env bash
# The CI job (.github/workflows/check.yml): runs in the runner's container on the build server, from the checkout.
# 1. Space: skips (and fails the status) when the work disk has less than LOOM_CI_MIN_FREE_GB (default 20) free.
# 2. `nix flake check`. Two setups, told apart by the container:
#      with a memory-backed build folder (LOOM_CI_BUILD_DIR, default /build, a tmpfs): Nix builds there, up to
#      LOOM_CI_JOBS (default 3) checks at once, each with LOOM_CI_CORES / LOOM_CI_JOBS cores, rounded up;
#      without one: Nix's own build folder, one check at a time (LOOM_CI_JOBS default 1) with every core.
#    The run stops, and fails by name, when the build folder has less than LOOM_CI_BUILD_FLOOR_MB (default 512) free:
#    a check on a full disk can fail for the wrong reason, or pass a test that expects a failure.
# 3. result.md: one result line (result.py), printed and posted by the workflow. It names the commit and tree tested, and
#    on a pull request (GITHUB_EVENT_PATH) the head and whether that tree is the head's.
# Exit: the flake check's status, or 1 when the build folder ran full, or when Nix succeeded and result.py still finds
# no pass (a check that did not run and is not allowed to say so). Game files never reach the runner, so suites that
# need them skip as usual.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
cores="${LOOM_CI_CORES:-$(nproc)}"
# What was tested. On a pull request that is GitHub's merge of the head into main, so the line names the head as well and
# says whether both hold the same files. The checkout is shallow: the head itself may not be in it.
short='rev-parse --verify --quiet --short=12'
sha="$(git -C "$root" $short HEAD)"
tree="$(git -C "$root" $short 'HEAD^{tree}')"
about="tree $tree"
if [ -n "${GITHUB_EVENT_PATH:-}" ]; then
  # Empty for a push. An event that cannot be read, or a pull request without a head, is "unknown".
  head="$(python3 -I -c 'import json, re, sys
event = json.load(open(sys.argv[1], encoding="utf-8"))
if "pull_request" in event:
    print(re.fullmatch("[0-9a-f]{40}", event["pull_request"]["head"]["sha"]).group())' "$GITHUB_EVENT_PATH" 2>/dev/null)" \
    || head=unknown
  if [ -n "$head" ]; then
    about="$about; pull request head ${head:0:12}"
    if ! head_tree="$(git -C "$root" $short "$head^{tree}" 2>/dev/null)" || [ -z "$head_tree" ]; then
      about="$about, tree of the head unknown"
    elif [ "$head_tree" = "$tree" ]; then about="$about, equal to the tree of the head"
    else about="$about, NOT the tree of the head ($head_tree)"; fi
  fi
fi
sha="$sha ($about)"
free_gb="$(df -P --block-size=1G "${LOOM_CI_DISK:-$root}" | awk 'NR == 2 { print $4 }')"
if [ "${free_gb:-0}" -lt "${LOOM_CI_MIN_FREE_GB:-20}" ]; then
  echo "CHECK SKIPPED nix flake check at $sha: only ${free_gb} GB free on the build server" | tee result.md
  exit 1
fi

build="${LOOM_CI_BUILD_DIR-/build}"
if [ -n "$build" ] && [ "$(stat -f -c %T "$build" 2>/dev/null)" != tmpfs ]; then
  # Asked for by name and not there: say so. The default folder is only used where the container has it.
  if [ -n "${LOOM_CI_BUILD_DIR:-}" ]; then
    echo "CHECK FAIL nix flake check at $sha: LOOM_CI_BUILD_DIR $build is not a tmpfs in this container" | tee result.md
    exit 1
  fi
  build=""
fi
jobs="${LOOM_CI_JOBS:-$([ -n "$build" ] && echo 3 || echo 1)}"
floor_mb="${LOOM_CI_BUILD_FLOOR_MB:-512}"
for v in "$cores" "$jobs" "$floor_mb"; do
  [[ $v =~ ^[1-9][0-9]*$ ]] || { echo "CHECK FAIL nix flake check at $sha: '$v' is not a count" | tee result.md; exit 1; }
done
each=$(( (cores + jobs - 1) / jobs ))
options=(--max-jobs "$jobs" --cores "$each")
free_mb() { df -P --block-size=1M "$build" | awk 'NR == 2 { print $4 }'; }
if [ -n "$build" ]; then
  options+=(--option build-dir "$build")
  # A cancelled run is killed before Nix can clean up, and what it leaves would hold memory. Nix names a build folder
  # nix-PID-RANDOM: remove those whose Nix is gone, and nothing else.
  for d in "$build"/nix-*-*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    pid="${d##*/nix-}"; pid="${pid%%-*}"
    [[ $pid =~ ^[0-9]+$ ]] || continue
    [[ "$(cat "/proc/$pid/comm" 2>/dev/null)" == nix* ]] && continue          # nix, nix-build, nix-daemon
    chmod -R u+w "$d" 2>/dev/null
    rm -rf -- "$d" && echo "removed $d, left by a cancelled run"
  done
fi

start=$(date +%s)
nix flake check "$root/nix" -L --keep-going "${options[@]}" > flake.log 2>&1 &
nix_pid=$!
trap 'kill "$nix_pid" 2>/dev/null; wait "$nix_pid"; exit 143' INT TERM
full="" low=""
if [ -n "$build" ]; then
  low="$(free_mb)"
  while kill -0 "$nix_pid" 2>/dev/null; do
    now="$(free_mb)"
    [ "${now:-0}" -lt "$low" ] && low="$now"
    if [ "${now:-0}" -lt "$floor_mb" ]; then
      full="the build folder $build ran full ($now MB free, $floor_mb MB needed)"
      echo "error: $full: stopping" >> flake.log
      kill "$nix_pid"
      break
    fi
    sleep "${LOOM_CI_POLL_S:-1}"
  done
fi
wait "$nix_pid"
rc=$?
# Filled and emptied again between two looks: the log still names it, also when every check then passed.
if [ -n "$build" ] && [ -z "$full" ] && grep -qF "No space left on device" flake.log; then
  full="a check ran out of space (build folder $build, $low MB free at the lowest look)"
fi
[ -n "$full" ] && [ "$rc" = 0 ] && rc=1
[ -n "$build" ] && echo "build folder $build: $low MB free at the lowest"
nix eval --json "$root/nix#checks.x86_64-linux" --apply 'builtins.mapAttrs (name: check: check.outPath)' \
  > outputs.json 2>/dev/null || rm -f outputs.json
python3 -I "$here/result.py" --rc "$rc" --log flake.log --sha "$sha" --seconds $(( $(date +%s) - start )) \
  --outputs outputs.json --cores "$cores" --jobs "$jobs" --stopped "$full" --out result.md || { [ "$rc" != 0 ] || rc=1; }
exit "$rc"
