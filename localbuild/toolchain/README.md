# localbuild/toolchain: the pinned toolchain without Nix

The Nix flake is one way to get Loom's toolchain. This folder is the other: the same versions, downloaded from each
project's official releases after one confirmation, hash-checked before anything is unpacked, and installed in one
folder that a single `env` command puts on `PATH`. Standard library Python only: 3.12 or newer (3.10.12 and 3.11.4 also work; older ones lack safe tar extraction).

| Component | Version | From | Licence |
|---|---|---|---|
| Godot | 4.7.2 (standard, not .NET) | godotengine/godot releases | MIT |
| LLVM (clang, clang-cl, lld, llvm-nm) | 21.1.8 | llvm/llvm-project releases | Apache-2.0 WITH LLVM-exception |
| CMake | 4.4.3 | Kitware/CMake releases | BSD-3-Clause |
| Blender (optional: `--with blender`) | 5.2.2 LTS, the version Spindle is tested with | download.blender.org (no Linux ARM64 build) | GPL-3.0-or-later |
| Ninja | 1.13.2 | ninja-build/ninja releases | Apache-2.0 |
| godot-cpp | `7d69bf21` (the flake's pin) | GitHub's source archive of that commit | MIT |

[`pins.json`](pins.json) holds the URL and hash of every archive for each platform, and the path of each tool inside
it. Where the hashes come from: Godot from the release's `SHA512-SUMS.txt`, CMake from its `SHA-256.txt`, LLVM and
Ninja from the SHA-256 digests GitHub records for release assets, and godot-cpp from the SHA-256 of the source
archive. `verify-pins` re-downloads every archive as a stream and checks the hash and the tool paths.

## Platforms

| Platform | Pins | Tested | You also need |
|---|---|---|---|
| `linux-x86_64` | yes | yes: every check on a plain Debian 13 container (see below) | the system linker (binutils), glibc and libstdc++ headers; for the headless checks an X server and Mesa |
| `linux-arm64` | yes | archives verified only | as linux-x86_64 |
| `windows-x86_64` | yes | archives verified only | the MSVC C++ libraries and Windows SDK (Visual Studio Build Tools); clang-cl uses them |
| `macos-arm64` | yes | archives verified only | the Xcode Command Line Tools (the macOS SDK) |

On Windows and macOS the toolchain, the GDExtension template and the Python tools are meant to work; the
headless test scripts (`run_test.sh`, Xvfb, bwrap) are Linux only. Reports from those platforms are welcome.

## Use

```sh
python3 localbuild/toolchain/toolchain.py probe              # what's there, what's missing, the machine
python3 localbuild/toolchain/toolchain.py fetch              # shows the downloads, asks once, installs
eval "$(python3 localbuild/toolchain/toolchain.py env)"      # PATH, CC, CXX, PORT_GODOT_CPP, ... like nix develop
python3 localbuild/toolchain/toolchain.py probe --compile    # and a C++ test compile, link and run
```

- `probe` reports godot-cpp in the root apart from the compiler: whether it is a godot-cpp source tree
  (`CMakeLists.txt`, `binding_generator.py`, `include/godot_cpp/`, `src/` and `gdextension/extension_api*.json`),
  and whether its revision is the pin (a git checkout's `HEAD`, or the stamp `fetch` writes, with its archive
  hash). A tree with neither a `.git` nor a stamp is reported `revision unverified`, and a recorded revision other
  than the pin fails; both make `probe` exit 1. `--compile` compiles, links and runs a test program with the found
  compiler only: godot-cpp itself is compiled by the port's build ([`localbuild/gdext`](../gdext)), whose CMake
  checks the same revision records.
- Blender is optional, for ports that run [Spindle](https://github.com/undecuple/spindle) headless as a build
  step: `fetch --with blender` (or `--only blender`), and `probe --with blender`. It runs as a separate program and
  nothing of it is compiled into a port. On macOS its disk image is unpacked with `hdiutil` and `ditto`.
- `fetch --missing` installs only the tools that aren't already on `PATH` at the pinned version, and godot-cpp.
- `fetch --offline DIR` installs from a bundle and downloads nothing. `bundle DIR` makes one on a machine with
  network: the platform's archives and `pins.json`.
- `env` also sets `CMAKE_GENERATOR=Ninja`, so CMake uses the fetched Ninja rather than a system make or Visual
  Studio project files.
- `env --shell fish|powershell|cmd` prints the lines for that shell. On Windows:
  `python localbuild\toolchain\toolchain.py env | Invoke-Expression` in PowerShell.
- `--root DIR` puts the toolchain elsewhere. The default is the user's cache folder: `~/.cache/loom/toolchain`,
  `~/Library/Caches/loom/toolchain`, or `%LOCALAPPDATA%\loom\toolchain`.

On Linux x86-64 the downloads are 2.2 GB (LLVM is most of it) and the toolchain folder is 13 GB with them; the
downloads (`ROOT/downloads`) may be deleted after the install. A folder in the root is
replaced only if this tool made it (it carries a stamp); anything else there is refused, never removed.

On Linux, `env` also sets `PORT_MESA` and `PORT_VULKAN_ICD` to the system's Mesa (llvmpipe and lavapipe) when it
finds them, for the headless checks.

## Run the checks without Nix

```sh
eval "$(python3 localbuild/toolchain/toolchain.py env)"
python3 ci/check/check.py            # every check of `nix flake check ./nix`
python3 ci/check/check.py --list     # each check and the tools it needs
python3 ci/check/check.py sample     # one check
```

The system packages the checks use on Debian 13 (the tested setup):

```sh
sudo apt install python3 git ca-certificates xz-utils binutils libc6-dev libgcc-14-dev libstdc++-14-dev \
  xvfb xauth openbox x11-utils bubblewrap libgl1-mesa-dri mesa-vulkan-drivers libvulkan1 libgl1 libegl1 \
  libx11-6 libxcursor1 libxinerama1 libxrandr2 libxi6 libxext6 libxrender1 libxkbcommon0 libfontconfig1 libdbus-1-3
```

Other distributions need the same things under their own names. [`ci/check`](../../ci/check) keeps its list of
checks in step with the flake: a test fails when they differ.

## Origin

`fetch.py` and `toolprobe.py` moved here from kz3-godot `port_kit/` (21aeaee) under MIT, with their tests. The
changes are noted at the top of each file.
