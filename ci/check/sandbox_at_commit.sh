#!/usr/bin/env bash
# sandbox_at_commit.sh: the sandbox check on exactly the commit that is checked out, for a pull request whose CI could
# not run it (ci/runner/README.md, "When a run counts as green"). Load the toolchain first, as for check.py:
#
#   nix develop ./nix -c ci/check/sandbox_at_commit.sh
#
# The last line is the one to put in the pull request, with the full commit and tree:
#   SANDBOX PASS at COMMIT, tree TREE
# Anything else is an exit of 1: a tree with changed, staged or untracked files, a check that skips itself or fails, and
# files or a commit that changed while it ran.
set -euo pipefail
die() { echo "SANDBOX NOT PASSED: $*" >&2; exit 1; }
[ $# = 0 ] || { echo "usage: sandbox_at_commit.sh" >&2; exit 2; }
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
look() {                                           # the commit and tree, then one line for every file that differs
  git -C "$root" rev-parse --verify HEAD && git -C "$root" rev-parse --verify 'HEAD^{tree}' \
    && git -C "$root" status --porcelain --untracked-files=all
}
before="$(look)" || die "git cannot read $root"
{ read -r commit; read -r tree; read -r changed || true; } <<< "$before"
[ -z "$changed" ] || die "the tree is not clean ($changed ...): commit or remove what git status shows"
rc=0
text="$(python3 "$root/ci/check/check.py" sandbox)" || rc=$?
echo "$text"
[ "$rc" = 0 ] || die "the check failed at $commit"
case "$text" in
  "PASS sandbox "*) ;;
  "SKIP sandbox "*) die "the check could not run here either, at $commit" ;;
  *) die "no result of the sandbox check at $commit" ;;
esac
[ "$(look)" = "$before" ] || die "the commit or the files changed while the check ran"
echo "SANDBOX PASS at $commit, tree $tree"
