#!/usr/bin/env bash
# may_not_run.sh OUT NAME SCRIPT: run a flake check that some machines cannot run (nix/flake.nix, mayNotRun).
# Nix knows only success and failure, so a check that cannot run would fail everywhere it cannot. Instead:
#   the script passes:            exit 0, OUT is left alone;
#   it says it cannot run here:   exit 0, and OUT says "NOT RUN: <reason>", which ci/runner/result.py puts in the
#                                 result line. That takes exit 77 and exactly one line of output, "NAME: REASON; skipped";
#   anything else:                its own exit status, so the check fails. An exit 77 after other output is a failure.
# The script has a bash of its own, because `SCRIPT || rc=$?` would switch off its stop at the first error.
set -uo pipefail
[ $# = 3 ] || { echo "usage: may_not_run.sh OUT NAME SCRIPT" >&2; exit 2; }
out=$1 name=$2 script=$3
log="$(mktemp)" || exit 1
trap 'rm -f "$log"' EXIT
bash -euo pipefail -c "$script" 2>&1 | tee "$log"
rc=${PIPESTATUS[0]}
[ "$rc" = 77 ] || exit "$rc"
text="$(cat "$log")"
if [[ $text != *$'\n'* && $text == "$name: "?*"; skipped" ]]; then
  reason="${text#"$name: "}"
  echo "NOT RUN: ${reason%; skipped}" > "$out"
  exit 0
fi
echo "$name: exit 77 without the one line that says why it cannot run here; counted as a failure" >&2
exit 1
