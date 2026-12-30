#!/usr/bin/env bash
# The flake's `replay` check: Weft replay's fixed 120-tick fixture. The pad's poll boundaries on the C player and on
# port_pad.gd against the hand-written packets, and the test-only extension variant (WeftReplayProbe) with its
# absence from the player build, each with planted faults. Synthetic data only.
# Run inside the Loom shell: nix develop ./nix -c samples/weft/test/replay_test.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)

echo "== model and checker"
( cd "$here" && python3 -W error -m unittest test_replay ) || { echo "weft replay: FAIL: unit tests" >&2; exit 1; }

echo "== poll boundaries: the C player and port_pad.gd, with plants"
python3 -I "$here/check_poll_boundaries.py"

echo "== the test-only variant: player, absence, test build, positive probe, player again, plants"
python3 -I "$here/replay_variant.py" --jobs "${PORT_GDEXT_JOBS:-4}"
