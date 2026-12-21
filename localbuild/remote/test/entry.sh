#!/bin/sh
# Test stand-in for /port/build.sh: the nix shell is already loaded, and the kit is this checkout (LOOM_ROOT).
exec python3 -I "$LOOM_ROOT/localbuild/remote/build.py" "$@"
