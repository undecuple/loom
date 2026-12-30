#!/usr/bin/env bash
# The behaviour check (README, "The behaviour check (gate)") on synthetic lifted functions (no game code or data):
#   - the independence of the reference: the reference harness template names no pk_bc file, and the runner names
#     one only in its own two guards (grep here, and again inside bcheck_ref.py);
#   - bcheck_suite.py: the reference runner against its models, layout_check, test_bcheck, the gate harness in the
#     check-switch and production-switch builds, every unit's twin gate and its flip, noop, lifted, poison and repeat
#     controls in both, the result identities, fpmode, the native-body contract, every plants.tsv row on a copy of the
#     sources, and the twin gates under ASan and UBSan.
# Prints one line per step and "BCHECK PASS checks=N" or "BCHECK FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/bcheck/run_test.sh       (CXX defaults to clang++; BCHECK_WORK names a new folder to
#                                                         work in, else one is made under TMPDIR and left there)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export CXX="${CXX:-clang++}" NM="${NM:-nm}"
WORK="${BCHECK_WORK:-$(mktemp -d "${TMPDIR:-/tmp}/bcheck.XXXXXX")}"
if grep -n -e 'pk_bc' -e 'bcheck/' -e 'gate/' "$HERE/bcheck_ref_harness.cpp.in"; then
    echo "FAIL bcheck.ref the reference harness template names a pk_bc file or a folder of the gate's sources"
    echo "BCHECK FAIL independence"
    exit 1
fi
# Any pk_bc in the runner but its own two guards (whatever the line shape of its compile command) fails.
if grep -n 'pk_bc' "$HERE/bcheck_ref.py" | grep -v -F -e 'if "pk_bc" in template:' \
        -e 'fail("the reference template names a pk_bc file; it must include nothing of the gate")' \
        -e 'if any("pk_bc" in c for c in cmd):' -e 'fail("the reference harness'"'"'s compile command names a pk_bc path")'; then
    echo "FAIL bcheck.ref the reference runner names a pk_bc file outside its own guards"
    echo "BCHECK FAIL independence"
    exit 1
fi
echo "PASS independence: no pk_bc name or gate folder in the reference template, nor a pk_bc name in the runner outside its guards"
python3 -I -B "$HERE/bcheck_suite.py" "$WORK" "$@"
