#!/usr/bin/env bash
# sandbox/private.sh on synthetic projects: isolation, the .git mask, local/ and its external store, sections,
# reference binds and refusals. Needs bwrap and user namespaces; exits 77 (skip) where the kernel refuses
# a user namespace. A bwrap that is missing, or that fails although namespaces work, is a failure.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
box=$here/private.sh
t=$(mktemp -d "${TMPDIR:-/tmp}/sandbox-test.XXXXXX")
trap 'chmod -R u+w "$t" 2>/dev/null; rm -rf "$t"' EXIT
fails=0 checks=0
ok() { checks=$((checks+1)); }
bad() { fails=$((fails+1)); echo "FAIL $*" >&2; }
expect() { local label=$1; shift; if "$@"; then ok; else bad "$label"; fi; }
mkdir -p "$t/p" && echo data >"$t/p/file"
if ! bwrap --unshare-all --dev-bind / / --proc /proc -- "$(command -v true)" 2>/dev/null; then
  bwrap --version >/dev/null || { echo "FAIL bwrap is missing or does not start" >&2; exit 1; }
  # Ask the kernel without bwrap (as `unshare -U true` would): only its own no is a reason to skip.
  userns=$(python3 -c 'import os
try: os.unshare(os.CLONE_NEWUSER); print("yes")
except OSError: print("no")') || userns=unknown
  [ "$userns" = no ] || { echo "FAIL bwrap cannot make a sandbox (user namespaces: ${userns:-no answer})" >&2; exit 1; }
  echo "sandbox: user namespaces unavailable here; skipped"; exit 77
fi
run() { (cd "$t/p" && SECRET=hidden "$box" "$@"); }

# Isolation: read-only project, writable local/, cleared environment, loopback only, synthetic user.
out=$(run -- bash -c 'pwd; cat file; echo x >local/w && echo wrote; echo y 2>/dev/null >file || echo ro;
  echo "S=${SECRET:-none} H=$HOME"; awk "NR>2{printf \"%s \", \$1}" /proc/net/dev; echo; id -un')
expect "starts in /viewer" grep -qx /viewer <<<"$out"
expect "reads the project" grep -qx data <<<"$out"
expect "writes local/" test -f "$t/p/local/w"
expect "project read-only" grep -qx ro <<<"$out"
expect "environment cleared" grep -qx "S=none H=/tmp" <<<"$out"
expect "no network but loopback" grep -qx "lo: " <<<"$out"
expect "synthetic user" grep -qx player <<<"$out"
out=$(cd "$t/p" && PICK=me "$box" --env PICK --mount /work --pythonpath /work/tools -- bash -c 'echo "$PICK $PYTHONPATH $PWD"')
expect "--env, --mount, --pythonpath" test "$out" = "me /work/tools /work"

# .git masks: a folder becomes an empty tmpfs; a linked worktree's .git file reads as empty.
mkdir -p "$t/p/.git/objects" && echo secret >"$t/p/.git/config"
expect ".git folder masked" test "$(run -- bash -c 'ls -A .git | wc -l')" = 0
rm -rf "$t/p/.git" && echo "gitdir: $t/main/.git/worktrees/p" >"$t/p/.git"
expect ".git file masked" test "$(run -- bash -c 'wc -c <.git')" = 0

# local/ as a link is refused.
mkdir -p "$t/q" "$t/elsewhere" && ln -s "$t/elsewhere" "$t/q/local"
rc=0; (cd "$t/q" && "$box" -- true) 2>/dev/null || rc=$?
expect "linked local/ refused" test "$rc" = 2

# External store: items in local/ link into one store, which is writable at its real path.
mkdir -p "$t/store/levels" "$t/other/x"
ln -s "$t/store/levels" "$t/p/local/levels"
run -- bash -c 'echo built >local/levels/out' && ok || bad "write through the store link"
expect "lands in the store" test "$(cat "$t/store/levels/out" 2>/dev/null)" = built
ln -s "$t/other/x" "$t/p/local/x"
rc=0; run -- true 2>/dev/null || rc=$?
expect "two stores refused" test "$rc" = 2
(cd "$t/p" && PORT_LOCAL_STORE=$t/store "$box" -- true) && ok || bad "PORT_LOCAL_STORE chooses the store"
rm "$t/p/local/x"
mv "$t/store" "$t/store.away"
rc=0; run -- true 2>/dev/null || rc=$?
expect "unmounted store refused" test "$rc" = 2
mv "$t/store.away" "$t/store"

# Sections: only local/NAME is writable; a section link must point at the same name inside the store.
out=$(run --section maps -- bash -c 'echo m >local/m && echo ok; echo n 2>/dev/null >local/levels/n || echo store-ro')
expect "section writable" test -f "$t/p/local/maps/m"
expect "store read-only for a section" grep -qx store-ro <<<"$out"
run --section levels -- bash -c 'echo s >local/s' && ok || bad "section through the store link"
expect "section link lands in the store" test -f "$t/store/levels/s"
mkdir -p "$t/store/wrong" && ln -s "$t/store/wrong" "$t/p/local/named"
rc=0; run --section named -- true 2>/dev/null || rc=$?
expect "misnamed section link refused" test "$rc" = 2
rc=0; run --section ../up -- true 2>/dev/null || rc=$?
expect "bad section name refused" test "$rc" = 2

# Reference binds are read-only and confined to /reference/.
mkdir -p "$t/game" && echo eboot >"$t/game/EBOOT.ELF"
out=$(run --ref "$t/game:/reference/game" --ref-try "$t/none:/reference/none" -- \
  bash -c 'cat /reference/game/EBOOT.ELF; echo z 2>/dev/null >/reference/game/z || echo ro; test -e /reference/none || echo absent')
expect "reference readable" grep -qx eboot <<<"$out"
expect "reference read-only" grep -qx ro <<<"$out"
expect "--ref-try skips a missing source" grep -qx absent <<<"$out"
for bad_ref in "$t/game:/etc/game" "$t/game:/reference/../etc" "$t/missing:/reference/m"; do
  rc=0; run --ref "$bad_ref" -- true 2>/dev/null || rc=$?
  expect "refused --ref $bad_ref" test "$rc" = 2
done
rc=0; run --mount /tmp/x -- true 2>/dev/null || rc=$?
expect "bad mount refused" test "$rc" = 2
rc=0; run 2>/dev/null || rc=$?
expect "missing command refused" test "$rc" = 2

echo "sandbox: $checks checks, $fails failures"
((fails == 0))
