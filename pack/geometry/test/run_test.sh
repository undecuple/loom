#!/usr/bin/env bash
# Build geometry.cpp and its checks with the shell's clang, warnings as errors, and run them.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
flags=(-std=c++17 -O2 -Wall -Wextra -Werror -ffp-contract=off)
"${CXX:-clang++}" "${flags[@]}" "$here/../geometry.cpp" "$here/geometry_test.cpp" -o "$work/geometry_test"
"$work/geometry_test"
"${CXX:-clang++}" "${flags[@]}" -fPIC -shared "$here/../geometry.cpp" -o "$work/libgeometry.so"
python3 - "$work/libgeometry.so" <<'PY'
import ctypes, sys
lib = ctypes.CDLL(sys.argv[1])
D3 = ctypes.c_double * 3
m = (ctypes.c_double * 12)(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
out = (ctypes.c_float * 3)()
lib.place.restype = ctypes.c_bool
assert lib.place(m, D3(1, 2, 3), out, ctypes.c_size_t(1)) and list(out) == [1.0, 3.0, -2.0], list(out)
print("geometry: shared library loads through ctypes; Z-up (1,2,3) -> Y-up (1,3,-2)")
PY
echo "geometry test: PASS"
