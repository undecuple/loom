# The plain Debian setup the non-Nix route is tested on: distribution packages only, then
#   python3 localbuild/toolchain/toolchain.py fetch --yes && eval "$(python3 localbuild/toolchain/toolchain.py env)"
#   python3 ci/check/check.py
FROM docker.io/library/debian:trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 git ca-certificates xz-utils binutils libc6-dev libgcc-14-dev libstdc++-14-dev \
    xvfb xauth openbox x11-utils bubblewrap libgl1-mesa-dri mesa-vulkan-drivers libvulkan1 libgl1 libegl1 \
    libx11-6 libxcursor1 libxinerama1 libxrandr2 libxi6 libxext6 libxrender1 libxkbcommon0 libfontconfig1 libdbus-1-3 \
    && rm -rf /var/lib/apt/lists/*
