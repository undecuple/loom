#!/usr/bin/env bash
# The flake's `repro` check: Weft built twice from one synthetic disc, into folders of different names and depths.
# derived/ and project/ (the lift, the level and the installed library) must be byte-identical, and the level and the
# library must exist; derive's own records are left out (its cache is keyed by absolute paths, and each step's
# .derive.json holds the run's time). Prints "REPRO SAME <n> files" or another REPRO line; exit 0 only when same.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/weft-repro.XXXXXX")"
trap 'rm -rf "$T"' EXIT
python3 "$ROOT/samples/weft/make_disc.py" "$T/disc" > /dev/null
python3 "$ROOT/localbuild/repro/repro.py" twice --a "$T/a" --b "$T/second/build-b" \
    --include 'derived/**' --include 'project/**' \
    --require 'derived/level/**' --require 'project/bin/*.so' --ignore 'derived/.derive-hashes.json' --ignore 'derived/**/.derive.json' \
    -- python3 "$ROOT/samples/weft/build.py" "$T/disc" --work '{work}' --no-run
