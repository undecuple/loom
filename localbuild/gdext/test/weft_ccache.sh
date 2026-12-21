#!/usr/bin/env bash
# The flake's `ccache` check: gdext's optional compiler cache. Weft is built clean twice with PORT_COMPILER_CACHE=auto
# and one shared cache, the second time in a work folder at another depth. The second build must take every object
# from the cache (no miss) and give a byte-identical library; a build with the cache off must not touch it.
# Prints "CCACHE PASS ..." or "CCACHE FAIL ..."; exit 0 only on pass.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/weft-ccache.XXXXXX")"
trap 'rm -rf "$T"' EXIT
export CCACHE_DIR="$T/cache"
fail() { echo "CCACHE FAIL ($*)"; exit 1; }
stat() { ccache --print-stats | awk -v k="$1" '$1 == k { print $2 }'; }
python3 "$ROOT/samples/weft/make_disc.py" "$T/disc" > /dev/null
build() { PORT_COMPILER_CACHE="$1" python3 "$ROOT/samples/weft/build.py" "$T/disc" --work "$2" --no-run > "$T/build.log" 2>&1 \
  || { cat "$T/build.log"; fail "the build in $(basename "$2") failed"; }; }
build auto "$T/a"
first=$(stat cache_miss)                          # what the first build compiled, all into the cache
[ "${first:-0}" -gt 0 ] || fail "the first build stored nothing"
ccache -z > /dev/null
build auto "$T/second/b"
[ "$(stat cache_miss)" = 0 ] || fail "the second build compiled $(stat cache_miss) objects"
[ "$(stat direct_cache_hit)" = "$first" ] || fail "second build: $(stat direct_cache_hit) hits for $first objects"
cmp -s "$T/a/project/bin/libweft.so" "$T/second/b/project/bin/libweft.so" || fail "the libraries differ"
ccache -z > /dev/null
build "" "$T/c"
[ "$(stat cache_miss)" = 0 ] && [ "$(stat direct_cache_hit)" = 0 ] || fail "the cache was used with PORT_COMPILER_CACHE off"
echo "CCACHE PASS (second build: all $first objects from the cache, none compiled; libraries identical; off means off)"
