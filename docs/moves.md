# Where Loom's code came from

Loom started as the shared half of three Godot ports (kz2-godot, kz3-godot and rc-godot). Code moves here when two
ports need it. Each move copies the files, credits their origin, and switches the port over in a separate commit; the
port's full checks must pass before its old copy is removed. Title-specific code (readers, job bodies, campaign data)
stays in each port.

## Rules for a move
- Generic code only: anything title-specific becomes a setting, an argument or a per-title data file first.
- Synthetic tests only. No game data, keys or extracted assets.
- Origins are named with the source repository and commit, here and in the moved file's header.
- **Native code contract:** nothing under `addons/port_kit/native/` interprets or emulates PPU, SPU or RSX code. `vm`
  is only the guest memory layout for lifted code, and `ci/guards/` checks for this.
- **Interim staging:** until a folder exists here, a port stages shared code under its own `port_kit/` with
  "MOVE TO loom/..." headers (older headers say "godot-port-tools", Loom's former name), then moves it once the folder
  lands.

## Route B layout
The ports' route B designs (kz2-godot `docs/route-b.md` at 6e57c7a, kz3-godot `docs/route-b.md` at 2acff35) share one
split: `lift/`, `translate/`, `localbuild/`, `ci/guards/` and `addons/port_kit/native/{vm,ppu,entry,lv2,hle,spu_rt,spurs,gfx,online}`.

## Moved
| Here | From | Notes |
|---|---|---|
| `ci/guards/paths.py`, `links.py`, `fixture_revision.py` | rc-godot `check_paths.py` (f689b45), `check_links.py` (015750d), `fixture_revision.py` (5832fca) | generalised, rewritten |
| `ci/goals/status.py`, `docs/goal-template.md` | rc-godot `campaign_status.py` and its GOAL files (015750d) | the roster became a file |
| `pack/inputs/sfo.py` | rc-godot `media.py` (5832fca), its parsing half | plus an optional PARAM.SFO identity gate in `check.py` |
| `pack/psarc/psarc.py` | rc-godot `psarc_toc.py` and `synthetic.py` (5832fca) | rewritten with bounds checks, streaming and extraction |
| `pack/geometry/` | kz2-godot `geometry.cpp` and `ci/geometry_test.cpp` (a9a053e) | unchanged |
| `addons/port_kit/viewer/`, `addons/port_kit/test/` | rc-godot `tooling/viewer.gd`, `tests/check_framing.gd` (015750d); kz2-godot `yard.gd` (a9a053e) | no `.uid` files |
| `addons/port_kit/viewer/viewer_menu.gd`, `menu_viewer.*`, `test/check_menu.gd` | the ports' native menu (adba1f2) | pack folder and title id became properties |
| `pack/gltf/` | rc-godot `games/rc1/` (015750d) | verifies through the viewer in a temporary project |
| `localbuild/launch/` | rc-godot's launch pattern (2234cde) | manifest and identity check instead of a title's media check |
| `pack/store/` | kz2-godot `generation.py` and the generic helpers of `fixture_store.py` (a9a053e) | the lock file became a setting |
| `fidelity/scene/` | rc-godot tooling (015750d) | the title record became an argument; Forward+ on lavapipe |
| `sandbox/private.sh` | kz2-godot `private.sh` (a9a053e) and rc-godot's linked-worktree `.git` mask (015750d) | sections and reference files became options |
| `addons/port_kit/input/port_pad.gd`, `fidelity/pad/` | rc-godot tooling (015750d) | player, schedules and compiler became arguments |
| `addons/port_kit/native/spurs/`, `spu_rt/`, `devjobs/` | kz3-godot `port_kit/native` (1d0f082) | the job ABI, registry and gate harness; `pk_spu_float.h` carries ps3recomp's credit |
| `lift/spu/spu_carve.py` | written here, from the KZ3 and RC1 ports' notes on how their SPU images are found | one layout file per title; fails closed |
| `addons/port_kit/native/spurs/pk_stopgap.*` | written here, to kz3-godot's interface decision 13 and rc-godot's RC1 route B plan (section 7.2) | |
| `addons/port_kit/native/devjobs/pk_bench.*` | written here, from the idea of a frozen recomp port's per-call job bench; none of its code | bars became the port's, baselines a named earlier run |
| `addons/port_kit/native/hle/` | written here, to the shape of the ports' import tables and guest-access and flip interfaces | the NID dispatch table, the service ABI, module needs, the guest access service (`port.guest`) and the display interface (`gcm.display`, no provider); the services themselves move later |
| `lift/ppu/` | kz3-godot `lifter/` and `shared/lift/pin_series.py` with its test (88aee95) | the same eight files byte for byte; patches cut to their lifter hunks; patch 1173's machine name replaced; `pinned.py` and `synth_ppc.py` written here |
| `lift/spu/ps3recomp/`, `files.txt`, `series.txt`, `patches/` | the frozen KZ3 port's patched ps3recomp tree and patch folder (the SPU lifter files named by kz3-godot m1/spu-lift-step, 971d23e) | the ten files byte for byte as the frozen port's current tree (pin plus every patch touching them: 36, two more than kz3-godot's list named); patches cut to those files; patch 1180's description and two upstream comments (Loom patch 9000) spell out "policy module"; `pinned.py`, `exec_spu_lift.py` and the test written here |
| `lift/ppu/lift_coverage.py`, `synth_elf.py` | kz3-godot `shared/lift/lift_coverage.py` and `tests/synth.py` with its test (88aee95) | the table is also read from the last chunk; `--json` and the `--baseline` count gate added; the carried lifter is the default decoder |

A Blender scene combiner from the same move went to Spindle (`spindle/core/combine.py`), Loom's GPL sibling.

## Still to come
- **From kz2-godot:** the KZ2-specific CI fixtures on top of `capture/`; trace tooling (ray_reference, verify_geometry,
  trace_walk); the bake scripts (`pack/godot`); section_batch and the fixtures template; generic `addons/port_kit/`
  parts (input motion, spatial voice, walker, ragdoll, FX shaders, doors, view warm-up, menus and profiles,
  preferences, lettering and startup, skinning), once their hardcoded paths and resource keys are settings.
- **From kz3-godot:** the converter core to `pack/`, the RPCS3 comparison to `fidelity/`, and more of `native/`.
- **From rc-godot and rc-blender:** generic Blender parts go to Spindle; title readers stay with their ports.
