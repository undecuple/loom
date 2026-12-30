<p align="center">
  <img src="docs/assets/banner.png" alt="Loom: your own disc in, native code woven into a Godot game out" width="100%">
</p>

<p align="center">
  <b>Build a native Godot port of a console game on your own machine, from your own disc.</b><br>
  <sub>MIT · Godot 4.7.2 (Forward+) · clang 21 · Nix or pinned downloads · early development</sub>
</p>

---

Loom is the shared toolkit behind native Godot ports of console games. A port built with Loom ships **native code
plus Godot, and nothing that emulates the console**. The game's own code is recompiled ahead of time into a Godot
extension, its jobs become native functions, and Godot does the rendering, audio, input and saves.

The build runs **on the player's machine, from the player's own copy**. Loom checks the player's files, runs the
title's conversion steps, compiles the extension with a pinned toolchain and assembles the Godot project. Nothing
from the game is ever distributed: not code, not data, not keys.

Its sibling [Spindle](https://github.com/undecuple/spindle) reads game data into Blender and exports glTF for Godot.
Spindle spins the thread; Loom weaves the game.
For online play, ports use [open-net](https://github.com/undecuple/open-net)'s Godot add-on (rooms, matchmaking, NAT
traversal and an optional relay); the game's own netcode stays unchanged. See [docs/online.md](docs/online.md).

## What it does

- **Route B local builds.** The player supplies their own already-decrypted files. Loom checks them against the
  title's manifest (names, sizes, SHA-256, the disc's identity) before anything reads them, and it refuses anything
  else. There are no keys and no key handling anywhere.
- **No emulation.** Nothing interprets PPU, SPU or RSX code at run time. Lifted code calls native platform services,
  SPU jobs run as native functions, and graphics are hooked above the command stream into Godot's RenderingDevice.
  The CI guards check for this.
- **Derived data, privately.** Title-defined conversion steps run in order on the player's files, rebuild only what
  changed, and keep everything they write out of anything shared.
- **Pinned and reproducible.** One Nix flake pins Godot 4.7.2, clang 21 with lld, Mesa (llvmpipe and lavapipe for
  headless tests) and the godot-cpp commit, for every port and every check. Without Nix, the same versions come as
  hash-checked official downloads (or an offline bundle), and every check runs from one command.
- **Fidelity you can measure.** Image, scene and input comparisons against reference captures that developers supply,
  with must-fail controls next to every gate.
- **Tested without game data.** Every test uses synthetic inputs it makes itself, so the suite runs anywhere,
  including in CI and inside the Nix build sandbox.

## Quick start

```sh
nix develop ./nix                 # Godot 4.7.2, clang 21, CMake, Ninja, Mesa, Python
nix flake check ./nix             # every test, headless, synthetic data only

# Or without Nix: the same pinned versions, downloaded after one confirmation and hash-checked
python3 localbuild/toolchain/toolchain.py fetch
eval "$(python3 localbuild/toolchain/toolchain.py env)"
python3 ci/check/check.py         # the flake's checks (system packages: localbuild/toolchain/README.md)

# Check a game folder against a title's manifest (names, sizes, SHA-256, disc identity)
python3 pack/inputs/check.py check MANIFEST.json GAME_FOLDER

# Show a converted scene only after the player's files pass
python3 localbuild/launch/launch_scene.py MANIFEST.json GAME_FOLDER scene.glb

# Build a port's GDExtension with the pinned toolchain
cmake -S localbuild/gdext -B build -DPORT_NAME=myport -DPORT_SOURCE_ROOT=/abs/src -DPORT_SOURCES=/abs/sources.txt \
  -DGODOT_CPP_DIR=$PORT_GODOT_CPP -DGODOT_CPP_PROFILE=/abs/profile.json -DPORT_PROJECT_DIR=/abs/godot-project
cmake --build build -j 8
```

To see the whole player path at once, build [Weft](samples/weft), the sample title, from a synthetic disc:
`python3 samples/weft/make_disc.py DISC && python3 samples/weft/build.py DISC --work WORK`. The player-facing
guide is [docs/building.md](docs/building.md).

A port pins Loom at a fixed commit: as a Nix flake input, building its own shell with Loom's `mkShell` helper
([nix/README.md](nix/README.md)), or without Nix as a git submodule or a hash-checked source archive
([localbuild/use](localbuild/use)). `install_addon.py` installs the Godot addon into the port's project and checks it
in the port's CI. A tooling change never moves under a port: it upgrades by bumping the pin, and the
bump must pass the port's full checks.

## Parts

New here? Start with the [code map](docs/code-map.md): every part, its entry points, and diagrams of how they fit.

| Part | What it is |
|---|---|
| [`localbuild/`](localbuild) | The player-facing build. [`derive`](localbuild/derive) runs a title's conversion steps on the player's files; [`toolchain`](localbuild/toolchain) fetches the pinned toolchain without Nix (Linux, Windows, macOS); [`use`](localbuild/use) pins Loom in a port without Nix and installs the addon; [`gdext`](localbuild/gdext) builds the GDExtension (godot-cpp or the C interface, lifted code in parallel chunks); [`launch`](localbuild/launch) shows a scene only after the inputs pass; [`doctor`](localbuild/doctor) checks a player's setup and prints a report safe to share; [`repro`](localbuild/repro) checks that two builds give the same bytes; [`repin`](localbuild/repin) runs a port's gates against its current Loom and a candidate pin and reports every changed result; [`remote`](localbuild/remote) runs heavy builds on a build server |
| [`samples/`](samples) | [Weft](samples/weft), a tiny synthetic title that goes through the whole player path: input check, derive, a lift stand-in, the clang build and Godot. The player-facing guide is [docs/building.md](docs/building.md) |
| [`lift/`](lift) | Route B steps on the player's executable: [`spu`](lift/spu) carves the SPU images (task ELFs, job modules, policy modules), their index and the constants native job bodies read, and carries the SPU lifter (ps3recomp at the same pin, with its own patch series); [`imports`](lift/imports) lists the firmware imports and syscalls against the port's handlers; [`diff`](lift/diff) compares two lift outputs function by function; [`ppu`](lift/ppu) is the PPU lifter (ps3recomp at a pinned commit with a recorded patch series); [`upstream`](lift/upstream) checks a newer ps3recomp commit against both carried series, offline |
| [`pack/`](pack) | Inputs and assets: the [manifest checker](pack/inputs) and PARAM.SFO reader, a [PSARC reader](pack/psarc), [geometry](pack/geometry) helpers, [glTF packing](pack/gltf) and a content-addressed [generation store](pack/store) |
| [`addons/port_kit/`](addons/port_kit) | The Godot addon each port installs at `res://addons/port_kit` (`plugin.cfg`, Loom's [`VERSION`](VERSION)): the viewer and menus, pad input, and [`native/`](addons/port_kit/native), the C++ that runs inside the game (the job ABI and registry, big-endian and SPU float helpers, the SPU stopgap adapter, the bit-exact job gate and the job bench, the HLE dispatch table and service ABI, and the behaviour check for native rewrites of lifted functions) |
| [`capture/`](capture) | Headless runs and captures under Xvfb and Mesa: frame dumps, non-blank checks and the frame-time bench |
| [`fidelity/`](fidelity) | Comparisons against reference captures: image regions, [scene loads](fidelity/scene) at a reference camera, [placement](fidelity/placement) of each keyed node, and [pad input](fidelity/pad) poll by poll |
| [`trace/`](trace) | [`service`](trace/service) compares a port's native service calls with a reference recording of a synthetic contract and names the first boot blocker |
| [`ci/`](ci) | [Guards](ci/guards) (no keys, no emulation, credits, paths, links, fixture identity), [goal status](ci/goals) for each title's checklist, [`check`](ci/check), the flake's checks without Nix, [`export`](ci/export), the public export's checks, [`runner`](ci/runner), the CI runner, and [`titles`](ci/titles), the lift tools' counts on each title's real inputs |
| [`sandbox/`](sandbox) | A bwrap runner for anything that touches game files: read-only reference binds, a private output folder, no network |
| [`nix/`](nix) | The flake: the shared shell, the `mkShell` helper and every check |

`blender/` and `formats/` are reserved for code still to move in from the ports. [docs/moves.md](docs/moves.md)
lists where each part came from and what comes next.

## Targets

- **Fidelity:** match or beat reference captures for features, graphics, effects and animation. A feature counts as
  working only after it passes against matched captures.
- **Renderer:** Forward+ on desktop, because recompiled games need RenderingDevice; the Mobile renderer comes later.
- **Frame time:** 1080p, Forward+, p99 at or under 16.7 ms on the reference GPU.

## Status

**Loom is in early development.** The local-build pipeline (input checks, derive steps, GDExtension builds, launch),
the asset helpers, the headless capture and fidelity tools, the guards and the native job layer are in place and
tested. The PPU and SPU lifters (pinned, with their gates), the SPU image carve and the HLE dispatch ABI are in place;
shader translation and the native platform service providers are still to move in from the ports.

**Known gaps:** comments inside the hunks of the carried lifter patches (`lift/ppu/patches`, `lift/spu/patches`), and
so in the carried ps3recomp files, still name the title the patches were first written for, its environment switches
and its test tool paths. They are kept as written, because changing them changes the patches and the lifted output;
they will be reworded at a later relift. Each patch's description is a neutral summary, and its origin and credit are
in the audit tables of [lift/ppu](lift/ppu/README.md) and [lift/spu](lift/spu/README.md).

**Contributing:** see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT; see [LICENSE](LICENSE). Code from GPL sources never goes into anything compiled into a game (`addons/port_kit/`,
`localbuild/gdext/`); it may only live in separate build-time tools with their own GPL licence file. Outside projects
Loom uses or ports from are credited in [CREDITS.md](CREDITS.md); the rules are in
[docs/outside-code.md](docs/outside-code.md).

---

<sub>PlayStation is a registered trademark of Sony Interactive Entertainment Inc. Godot is a trademark of the Godot
Foundation. Game titles are trademarks of their respective owners. Loom is an independent project, not affiliated
with or endorsed by any of them, and it contains no material from them.</sub>
