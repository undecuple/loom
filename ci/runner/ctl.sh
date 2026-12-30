#!/usr/bin/env bash
# The CI runner's control script, inside its container on the build server (copied there by register.sh).
#
#   ctl.sh install NIXPKGS_REV     the GitHub Actions runner from nixpkgs at that revision (Loom's flake.lock pin)
#   ctl.sh register REPO_URL       registers the runner to one repository; the token comes on stdin, never as an
#                                  argument, and is passed to the runner through its environment
#   ctl.sh start | stop | status   the runner process (its PID file; stop kills only that PID)
#   ctl.sh unregister              removes the registration; the removal token comes on stdin
#   ctl.sh gc                      removes Nix store paths unused for 14 days
#
# State lives under LOOM_CI_BASE (default /work/ci): the runner package link, its registration (RUNNER_ROOT), the
# job work folder, the PID file and the log. Nothing starts at boot. Jobs see LOOM_CI_CORES (default 4).
set -euo pipefail
base="${LOOM_CI_BASE:-/work/ci}"
pkg="$base/runner-pkg"
pidfile="$base/runner.pid"
export RUNNER_ROOT="$base/state"
die() { echo "ctl: $*" >&2; exit 1; }
running() { [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; }
mkdir -p "$base" "$RUNNER_ROOT"
case "${1:-}" in
  install)
    [ -n "${2:-}" ] || die "install needs the nixpkgs revision"
    nix build --out-link "$pkg" "github:NixOS/nixpkgs/$2#github-runner"
    echo "installed $(basename "$(readlink "$pkg")")" ;;
  register)
    [ -n "${2:-}" ] || die "register needs the repository URL"
    [ -x "$pkg/bin/config.sh" ] || die "install first"
    token="$(cat)"
    [ -n "$token" ] || die "no token on stdin"
    ACTIONS_RUNNER_INPUT_TOKEN="$token" "$pkg/bin/config.sh" --unattended --url "$2" --name "loom-ci-1" \
      --labels loom-ci --no-default-labels --work "$base/work" --disableupdate --replace
    unset token ;;
  start)
    running && die "already running (PID $(cat "$pidfile"))"
    LOOM_CI_CORES="${LOOM_CI_CORES:-4}" LOOM_CI_DISK="${LOOM_CI_DISK:-/work}" \
      nohup "$pkg/bin/run.sh" >> "$base/runner.log" 2>&1 &
    echo $! > "$pidfile"
    echo "started (PID $!)" ;;
  stop)
    running || { rm -f "$pidfile"; echo "not running"; exit 0; }
    pid="$(cat "$pidfile")"
    kill "$pid"
    for _ in $(seq 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    kill -0 "$pid" 2>/dev/null && die "PID $pid did not stop within 30 s"
    rm -f "$pidfile"
    echo "stopped" ;;
  status)
    if running; then echo "running (PID $(cat "$pidfile"))"; else echo "not running"; fi
    [ -f "$RUNNER_ROOT/.runner" ] && echo "registered" || echo "not registered"
    df -P --block-size=1G "${LOOM_CI_DISK:-/work}" | awk 'NR == 2 { print $4 " GB free" }'
    tail -n 5 "$base/runner.log" 2>/dev/null || true ;;
  unregister)
    running && die "stop the runner first"
    token="$(cat)"
    [ -n "$token" ] || die "no token on stdin"
    ACTIONS_RUNNER_INPUT_TOKEN="$token" "$pkg/bin/config.sh" remove --unattended
    unset token ;;
  gc)
    nix-collect-garbage --delete-older-than 14d ;;
  *)
    die "usage: ctl.sh install REV | register URL | start | stop | status | unregister | gc" ;;
esac
