#!/usr/bin/env bash
# Compare Loom's SPU estimate helpers (pk_spu_frsqest, pk_spu_frest, pk_spu_fi in spu_rt/pk_spu_float.h) with a
# reference runtime's spu_frsqest, spu_frest and spu_fi, as black boxes. The reference is a ps3recomp tree with a
# patch series applied: the flake's estimates_oracle check passes Loom's carried SPU lifter tree (lift/spu/ps3recomp,
# at its pin with its series), and a developer may pass a port's patched tree instead, from which nothing enters this
# repository. Checks frsqest's 64 table entries, frsqest on all 2^32 inputs, fi(|x|, frsqest(x)) on all 2^32 inputs,
# frest's 32 table entries, frest on all 2^32 inputs, fi(x, frest(x)) on all 2^32 inputs, fi on 2^28 random pairs and
# 2^26 each with rb's exponent 0 and 255, and the recorded sweep hashes (estimate_sweeps.h). Prints counts and hashes
# only. One to three minutes on one core.
#   addons/port_kit/native/test/devjobs/estimates_oracle.sh lift/spu/ps3recomp           (the flake's check)
#   addons/port_kit/native/test/devjobs/estimates_oracle.sh PATCHED_PS3RECOMP_TREE       (CC defaults to clang)
# Exit: 0 every count is 0 and every hash matches; 1 a difference; 2 bad usage or build failure.
set -uo pipefail
[[ $# -eq 1 && -f "$1/runtime/spu/spu_helpers.h" ]] || { echo "usage: $0 PATCHED_PS3RECOMP_TREE (with runtime/spu/spu_helpers.h)" >&2; exit 2; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
REF="$(cd "$1" && pwd)"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/estimates-oracle.XXXXXX")"
trap 'rm -rf "$BUILD"' EXIT
# The reference's own build rules: SSE4.1 (its shipped vector path), no contraction, no fast math.
"${CC:-clang}" -std=gnu11 -O2 -msse4.1 -ffp-contract=off -fno-fast-math -w -I "$REF" -I "$REF/runtime" -I "$REF/include" \
  -I "$NATIVE" "$HERE/estimates_oracle.c" -o "$BUILD/oracle" -lm 2> "$BUILD/build.log" \
  || { head -20 "$BUILD/build.log"; echo "ESTIMATES ORACLE FAIL build" >&2; exit 2; }
"$BUILD/oracle"
