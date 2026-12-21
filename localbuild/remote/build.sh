#!/bin/sh
# The runner's entry in the image (port.commands): load the realised shared shell, then run the build-server side.
set -eu
. "${PORT_ENV:-/port/env.sh}"
export CC=clang CXX=clang++
exec python3 -I "${LOOM_ROOT:-${PORT_KIT:-/port/kit}}/localbuild/remote/build.py" "$@"
