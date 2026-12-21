# Loom build-server image for a project's container runner (see README.md: setup-runner.sh).
# It realises the shared nix shell (Godot 4.7.2, clang 21 with lld, CMake, Ninja, Python 3, the godot-cpp pin) at
# image BUILD, with root and network only then. The running container is a non-root uid with no network, as
# the runner requires. It carries no keys, tokens, game files or lifted code.
#
# Build (whoever sets up the project's runner, as root). The context is ONLY nix/, localbuild/ and the lifter's two
# runtime headers (lift/ppu/ps3recomp/runtime/ppu) of a reviewed commit:
#   LOOM=path/to/loom; REV=main; CTX=$(mktemp -d)
#   git -C "$LOOM" archive "$REV" nix localbuild lift/ppu/ps3recomp/runtime/ppu | tar -x -C "$CTX"
#   docker build -f "$CTX/localbuild/remote/Dockerfile" --build-arg UID=<allocated uid> -t <project>-gdext:<date> "$CTX"
# Then: setup-runner.sh --project <project> --image <project>-gdext:<date> --uid <uid>
#        --commands localbuild/remote/port.commands ...
# FROM digest: nixos/nix 2.35.2, pinned.
FROM docker.io/nixos/nix:2.35.2@sha256:7a007c766426c1877758ddc5cb87a965ac131fc78c582ce0083d922d51ae945c
ARG UID=4000

RUN printf '%s\n' 'experimental-features = nix-command flakes' 'sandbox = false' 'filter-syscalls = false' \
      'max-jobs = auto' 'cores = 0' >> /etc/nix/nix.conf

COPY nix /port/kit/nix
COPY localbuild /port/kit/localbuild
# ppu_vmx.h and ppu_setjmp.h, which every lifted chunk includes; lifted.cmake finds them here, at the image's pin.
COPY lift/ppu/ps3recomp/runtime/ppu /port/kit/lift/ppu/ps3recomp/runtime/ppu
# --profile keeps the shell's closure as a GC root; print-dev-env writes the environment build.sh sources (no nix call
# at run time). Everything is in cache.nixos.org for x86_64-linux (minutes, no source builds).
RUN nix develop path:/port/kit/nix --profile /port/shell-profile --command true \
 && nix print-dev-env path:/port/kit/nix > /port/env.sh

# Basic tools the runner needs before the shell is loaded (coreutils with timeout, sed, awk, grep, flock, tar).
RUN nix profile add --profile /port/tools --inputs-from path:/port/kit/nix nixpkgs#coreutils nixpkgs#gnused nixpkgs#gawk \
      nixpkgs#gnugrep nixpkgs#findutils nixpkgs#gnutar nixpkgs#gzip nixpkgs#util-linux

RUN cp /port/kit/localbuild/remote/build.sh /port/build.sh && chmod 0555 /port/build.sh \
 && chmod -R a+rX /port && mkdir -p /work/src /work/build /work/logs && chown -R "$UID:$UID" /work

ENV PATH=/port/tools/bin:/nix/var/nix/profiles/default/bin:/usr/bin:/bin HOME=/tmp LOOM_ROOT=/port/kit PORT_KIT=/port/kit
LABEL org.loom.stack="gdext-runner"
USER $UID:$UID
