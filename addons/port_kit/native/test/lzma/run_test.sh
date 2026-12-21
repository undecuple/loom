#!/usr/bin/env bash
# pk_lzma: build with clang (warnings as errors), once plain and once with AddressSanitizer and UBSan, and run the
# Python suite against Python's lzma through the sanitized driver.
# Run inside the Loom shell: nix develop ./nix -c addons/port_kit/native/test/lzma/run_test.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../../lzma" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
flags=(-std=c++17 -O2 -Wall -Wextra -Werror -Wconversion -Wno-sign-conversion -I "$src")
"${CXX:-clang++}" "${flags[@]}" -c "$src/pk_lzma.cpp" -o "$work/pk_lzma.o"
"${CXX:-clang++}" "${flags[@]}" -fsanitize=address,undefined -fno-sanitize-recover=all -g \
  "$src/pk_lzma.cpp" "$here/lzma_driver.cpp" -o "$work/lzma_driver"
printf '#include "pk_lzma.h"\nint main(void) { return pk_lzma_new(0) == 0; }\n' >"$work/c_api.c"
"${CC:-clang}" -std=c99 -Wall -Wextra -Werror -Wno-unused-command-line-argument -fsyntax-only -I "$src" "$work/c_api.c"
LZMA_DRIVER=$work/lzma_driver ASAN_OPTIONS=detect_leaks=1 python3 -W error -m unittest discover -s "$here" -v 2>&1 \
  | tee "$work/log" | grep -E "^(Ran|OK|FAILED)|FAIL:|ERROR:" || true
grep -q "^OK" "$work/log" || { cat "$work/log"; echo "lzma test: FAIL" >&2; exit 1; }
echo "lzma test: PASS"
