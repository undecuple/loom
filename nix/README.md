# nix

The shared development shell for the ports. It pins Godot 4.7.2 through `flake.lock` (nixpkgs 151fa4e8, the same
revision kz2-godot used) and refuses to evaluate if the pin ever yields another Godot version.

| Output | What it is |
|---|---|
| `devShells.x86_64-linux.default` | Godot, Python 3, clang 21 and lld (the default compiler), gcc, CMake, Ninja, bubblewrap, Xvfb (xorg-server), xauth, openbox, xwininfo, ImageMagick, FFmpeg |
| `devShells.x86_64-linux.fixtures` | The minimal CI set: coreutils, grep, Godot, Python 3, clang 21, gcc, Xvfb |
| `packages.x86_64-linux.godot` | The pinned Godot |
| `lib.x86_64-linux.mkShell` | Builds a port's shell from the shared one: `{ packages ? [ ], env ? { }, fixtures ? false }` |
| `checks.x86_64-linux.tests` | Runs the fidelity/, pack/inputs/ and capture/ unit tests |

Both shells set `PORT_GODOT_VERSION`, `PORT_MESA` (Mesa's `lib/dri`, for llvmpipe GL on a hidden display) `PORT_VULKAN_ICD` (Mesa's lavapipe ICD file, for headless Forward+ through `capture/run.sh --vulkan`), `CC=clang` and `CXX=clang++` with `PORT_CLANG_MAJOR` (the pinned LLVM major, 21), and `PORT_GODOT_CPP` and `PORT_GODOT_CPP_COMMIT` (godot-cpp at the shared pin, fetched by hash; also `packages.godot-cpp`).

```sh
nix develop ./nix                    # the full shell, from this repo
nix develop ./nix#fixtures
nix flake check ./nix                # the unit tests and guards, then the Godot-running suites (about 3 minutes)
nix build -L ./nix#checks.x86_64-linux.gdext   # one suite: tests, capture, gdext or remote
```

Without Nix, [`localbuild/toolchain`](../localbuild/toolchain) fetches the same Godot, clang major and godot-cpp
commit as official downloads (its test fails if `pins.json` and this flake disagree), and
[`ci/check`](../ci/check) runs this flake's checks from `ci/check/checks.json` (its test fails if a check is added
here and not there).

## How a port adds its own inputs

A port pins this repo at a commit and builds its shell with `mkShell`. It adds its own title-specific inputs
(readers, converters, extra packages) and environment names. Nothing title-specific belongs here.

```nix
{
  inputs.port-tools.url = "git+ssh://git@github.com/<owner>/loom?dir=nix&rev=<commit>";
  inputs.nixpkgs.follows = "port-tools/nixpkgs";   # one nixpkgs, so Godot stays at the shared pin

  outputs = { self, nixpkgs, port-tools }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      tools = port-tools.lib.${system};
      myReaders = builtins.fetchTarball { url = "..."; sha256 = "..."; };   # a title-specific pin
    in {
      devShells.${system}.default = tools.mkShell {
        packages = [ pkgs.some-extra-tool ];
        env = { MYPORT_READERS = "${myReaders}/..."; MYPORT_MESA = "${pkgs.mesa}/lib/dri"; };
      };
      devShells.${system}.fixtures = tools.mkShell { fixtures = true; };
    };
}
```

A port that still uses its own environment names (for example `KZ2_MESA`) maps them in `env`, as above. To
upgrade, bump `rev` on the port's own branch and run the port's full checks.

**Checks.** `tests` runs the unit tests, the scrub guard and the credits guard. Then come `capture`, `gdext` and `remote`,
each running its suite's `run_test.sh` in the Nix sandbox:
- the full shell's packages and variables;
- a private HOME, and every core;
- Mesa software rendering, with no GPU and no network;
- synthetic data only.

All four run on every branch, before review.
