#!/usr/bin/env bash
# The runner's setup and control from a machine where `gh` is signed in, over SSH into the runner's container.
#
#   LOOM_CI_SSH="ssh -i KEY -p PORT USER@HOST" ci/runner/register.sh install | register | unregister | ACTION
#
#   install     copies ctl.sh to the container and installs the runner at the nixpkgs revision of nix/flake.lock
#   register    refuses unless LOOM_CI_REPO (default: this checkout's origin) is private, then asks GitHub for a
#               registration token for it and pipes it
#               straight into `ctl.sh register` on the container: it is never printed, stored or passed as an argument
#   unregister  the same with a removal token (run before the repository goes public)
#   ACTION      start, stop, status or gc, passed to ctl.sh
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
[ -n "${LOOM_CI_SSH:-}" ] || { echo "register: set LOOM_CI_SSH to the ssh command for the container" >&2; exit 2; }
read -r -a ssh_cmd <<< "$LOOM_CI_SSH"
repo="${LOOM_CI_REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
ctl="/work/ci/ctl.sh"
case "${1:-}" in
  install)
    rev="$(python3 -c "import json, sys; print(json.load(open(sys.argv[1]))['nodes']['nixpkgs']['locked']['rev'])" \
      "$root/nix/flake.lock")"
    "${ssh_cmd[@]}" "mkdir -p /work/ci && cat > $ctl && chmod +x $ctl" < "$here/ctl.sh"
    "${ssh_cmd[@]}" "$ctl install $rev" ;;
  register)
    # A runner on a public repository would run code from anyone's pull request: refuse anything not private.
    visibility="$(gh repo view "$repo" --json visibility -q .visibility)"
    [ "$visibility" = "PRIVATE" ] || { echo "register: $repo is ${visibility:-unknown}, not PRIVATE; refusing" >&2; exit 2; }
    gh api -X POST "repos/$repo/actions/runners/registration-token" -q .token \
      | "${ssh_cmd[@]}" "$ctl register https://github.com/$repo" ;;
  unregister)
    gh api -X POST "repos/$repo/actions/runners/remove-token" -q .token | "${ssh_cmd[@]}" "$ctl unregister" ;;
  start|stop|status|gc)
    "${ssh_cmd[@]}" "$ctl $1" ;;
  *)
    echo "usage: register.sh install | register | unregister | start | stop | status | gc" >&2; exit 2 ;;
esac
