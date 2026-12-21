# Code map

A guide to where things are in Loom and how they fit together. Each part has its own README with the details; this
page tells you which one to open.

Who uses each part:
- **Player build:** runs on the player's machine when they build a port from their own disc dump.
- **In the game:** compiled into a port's GDExtension or loaded by its Godot project.
- **Developer:** used while writing a port (gates, captures, comparisons), never shipped to players.
- **CI:** checks that run on every change.

## The player's path

A port's build runs five steps on the player's machine. The player's game folder is only read. Everything made from
the game goes to a private work folder, and the port's own source folder never changes.

```mermaid
flowchart TD
    dump[/"Player's own disc dump<br>(read only)"/] --> check["1. Check the files<br>pack/inputs"]
    check --> derive["2. Derive<br>localbuild/derive"]
    derive --> lift["Lift the code<br>lift/ppu"]
    derive --> carve["Carve SPU images<br>lift/spu"]
    derive --> assets["Convert assets"]
    lift --> build["3. Build the extension<br>localbuild/gdext"]
    tools[["Pinned toolchain<br>nix or localbuild/toolchain"]] --> build
    build --> guard["4. Guard the source<br>derive.py guard"]
    carve --> guard
    assets --> guard
    guard --> play(["5. Play in Godot"])
    work[("Private work folder")] -.- derive
```

If a check fails, nothing after it runs, and the message says why. [Weft](../samples/weft) runs this whole path on
made-up data; [building.md](building.md) is the player's guide.

## How the parts fit

The folders depend on each other in one direction. An arrow means "is used by": the build steps use the readers,
checkers and native code, and the build steps in turn are used by the sample title. The checks and the toolchain
sit under everything.

```mermaid
flowchart LR
    pack["pack<br>inputs, psarc, gltf,<br>store, geometry"] --> localbuild["localbuild<br>derive, gdext, launch,<br>remote, use"]
    lift["lift<br>spu, ppu, imports, diff"] --> localbuild
    native["addons/port_kit/native<br>job ABI, stopgap, lzma"] --> localbuild
    addon["addons/port_kit<br>viewer, menus, pad, status dock"] --> localbuild
    localbuild --> weft["samples/weft"]
    capture["capture"] --> fidelity["fidelity"]
    addon --> fidelity
    toolchain["nix and<br>localbuild/toolchain"] --> ci["ci<br>guards, goals, check"]
    ci -.checks.-> localbuild
```

## The parts

### localbuild: the player's build

| Folder | What it is | Entry points | Reads and writes | Who |
|---|---|---|---|---|
| [`derive`](../localbuild/derive) | Runs a title's conversion steps in order and reruns only what changed | `derive.py plan`, `run`, `adopt`, `guard`, `leaks`; the title's `steps.json` | Reads the checked game files and earlier outputs; writes step folders, each marked `.port-derived` | Player build |
| [`doctor`](../localbuild/doctor) | The setup doctor: the player's input folders against the port's manifests, the toolchain, the carried lifters and typed-override rows against the lifter pins, Vulkan, disk and machine, as a short report with no paths, names or hashes | `doctor.py --config PORT-doctor.json --input game=FOLDER` | Reads the input folders, the port's Loom copy and override tables; writes nothing but an optional JSON report | Player build |
| [`repro`](../localbuild/repro) | The reproducible-build check: a build run twice in different folders, or two builds or fingerprints, compared file by file; names differing lift functions and path leaks | `repro.py twice -- BUILD {work}`, `compare A B`, `fingerprint DIR` | Reads build folders; a fingerprint goes to an ignored folder | Developer, CI and player |
| [`gdext`](../localbuild/gdext) | CMake template for a port's GDExtension, from an allow-listed source list, through godot-cpp at the pin or the C interface | `cmake -S localbuild/gdext ...`; [`lifted.cmake`](../localbuild/gdext/lifted.cmake) builds lifted code in chunks; [`measure.py`](../localbuild/gdext/measure.py) times the phases | Reads the port's sources and the lift; writes the library and the `.gdextension` file into the port's Godot project | Player build |
| [`launch`](../localbuild/launch) | Shows a converted scene only after the player's files pass | `launch_scene.py MANIFEST GAME_FOLDER SCENE` | Reads the game folder and a scene; opens the viewer | Player build |
| [`remote`](../localbuild/remote) | Runs heavy builds on a build server through a container runner | `remote.py` (client), `build.py`/`build.sh` (server), [`Dockerfile`](../localbuild/remote/Dockerfile) | Uploads a staged tree; fetches the library and measurements | Developer |
| [`toolchain`](../localbuild/toolchain) | The pinned toolchain without Nix: Godot, clang, CMake, Ninja, godot-cpp, and optionally Blender | `toolchain.py probe`, `fetch`, `bundle`, `env`, `verify-pins`; [`pins.json`](../localbuild/toolchain/pins.json) | Downloads hash-checked archives into one folder (or takes an offline bundle) | Player build |
| [`use`](../localbuild/use) | Pins Loom in a port without Nix and installs the Godot addon | [`bootstrap_loom.py`](../localbuild/use/bootstrap_loom.py) (a port copies it), [`install_addon.py`](../localbuild/use/install_addon.py) | Unpacks a pinned Loom archive; copies `addons/port_kit` into a project with a stamp | Player build, CI |

### pack: reading and checking files

| Folder | What it is | Entry points | Who |
|---|---|---|---|
| [`inputs`](../pack/inputs) | Checks a game folder against the title's manifest: the disc's identity, then names, sizes and SHA-256 | `check.py check MANIFEST FOLDER`, `check.py make`; [`sfo.py`](../pack/inputs/sfo.py) reads PARAM.SFO | Player build |
| [`psarc`](../pack/psarc) | Reads PlayStation archives (zlib or LZMA blocks), streaming | `psarc.py info`, `list`, `cat`, `extract`; `psarc.Archive` from Python | Player build |
| [`gltf`](../pack/gltf) | Packs a glTF Separate export (with Spindle's per-instance colours) into one GLB, kept only after Godot loads it | `import_scene.py` | Player build |
| [`store`](../pack/store) | Verified generations of build outputs, with rollback | `generation.py` (`publish`, `select`, `selected`, `verify`), `store.py` | Player build |
| [`geometry`](../pack/geometry) | Point transforms from Z-up to Godot's Y-up, as a small C ABI | `place`, `compose` in [`geometry.cpp`](../pack/geometry/geometry.cpp) | Player build |

### lift: the game's code

| Folder | What it is | Entry points | Who |
|---|---|---|---|
| [`lift/spu`](../lift/spu) | Carves SPU images (task ELFs, job modules, policy modules) out of the player's executable, against the title's layout file, and writes their index | `spu_carve.py propose`, `spu_carve.py carve`; [`titles.json`](../lift/spu/titles.json) holds each title's job-key tag | Player build |
| [`lift/spu/ps3recomp`](../lift/spu/ps3recomp) | The SPU lifter: ps3recomp v0.19.0 cut to the ten SPU lift files, with 37 patches cut to those files; the pin record and its check, a synthetic program lifted, built and run, and port_kit's SPU estimates checked against its helpers | `spu_lifter.py --auto-functions ELF ELF -o OUT`, `lift_jobmods.py`, `wrap_spu_elf.py`; `pinned.py`, `../ppu/pin_series.py --compare`, `exec_spu_lift.py`, [`estimates_oracle.sh`](../addons/port_kit/native/test/devjobs/estimates_oracle.sh) | Player build; developer and CI |
| [`lift/spu/job_profile.py`](../lift/spu/job_profile.py) | Reads a job profile (`loom.job-profile/1`, from `pk_jobprof_write`), sums its frames and prints the top jobs by time, calls, bytes, queue wait, longest call or errors | `job_profile.py PROFILE.json [--by] [--top] [--frames] [--json]` | Developer |
| [`lift/spu/rewrite_triage.py`](../lift/spu/rewrite_triage.py) | Ranks the jobs still on a stopgap or NULL_ZERO placeholder (from the job status report) by run-time share times calls per frame (from a job profile), so the costliest go native first; fails when the two files disagree on a kind | `rewrite_triage.py --status --profile [--kinds] [--frames] [--json]` | Developer |
| [`lift/spu/job_families.py`](../lift/spu/job_families.py) | Job families: carved job images doing the same work (identical code, the same code with other immediates, or similar opcode runs), so one native body can serve a family | `job_families.py CARVE_DIR [--threshold] [--json]` | Developer |
| [`lift/spu/job_status.py`](../lift/spu/job_status.py) | The job status table: every layout key with its registered kind (native, stopgap, NULL_ZERO, null) and gate result; fails on an unexpected stopgap, a stale allow entry, a native body without a passing gate (plain run and both controls from one build and one record set), a manifest of another ABI or written before the freeze, or a placeholder past its milestone | `job_status.py --layout --manifest [--results] [--allow] [--milestone]` | Developer and CI |
| [`lift/diff`](../lift/diff) | Compares two lift outputs function by function (changed, added, removed, with a diff each); a determinism check with `--expect-same` | `lift_diff.py OLD NEW [--diff-dir] [--expect-same]` | Developer and CI |
| [`lift/ppu`](../lift/ppu) | The PPU lifter: ps3recomp v0.19.0 cut to the eight lift files, with 16 patches cut to those files; the pin record and its check, the series rebuild and a synthetic program | `ppu_lifter.py EBOOT.ELF -o OUT`, `lift_coverage.py --baseline` (the lift report and count gate), `override_check.py check` (the stale-override check and the rows' lifter pins), `pinned.py` (`--print-pin`: the lifter pin id), `pin_series.py --compare`; `crash_map.py` (a crash's frames to guest functions and blocks), `hot_funcs.py rank`/`diff` (profiler samples by guest function, two runs compared) | Player build; developer and CI |
| [`lift/imports`](../lift/imports) | The system-call list: the executable's firmware imports (read statically) and the lifted code's syscalls against the port's handler rows, as native, reviewed-stub or missing, with the first fatal of a boot run; fails on a missing import or syscall | `elf_imports.py EBOOT.ELF`, `import_status.py --registry --imports [--syscalls] [--fatal]` | Developer and CI |

### addons/port_kit: the Godot addon

A port installs this folder at `res://addons/port_kit` with [`install_addon.py`](../localbuild/use/install_addon.py).
[`plugin.cfg`](../addons/port_kit/plugin.cfg) lists it under Godot's plugins with Loom's [`VERSION`](../VERSION).

| Folder | What it is | Entry points | Who |
|---|---|---|---|
| [`viewer`](../addons/port_kit/viewer) | Scene viewer, a start menu, and a procedural demo yard | `viewer.tscn`, `menu_viewer.tscn` | In the game, developer |
| [`status`](../addons/port_kit/status) | The Port status dock: lift counts, SPU job status and import coverage from the port's reports | [`status_panel.gd`](../addons/port_kit/status/status_panel.gd), added by [`plugin.gd`](../addons/port_kit/plugin.gd) | Developer |
| [`input`](../addons/port_kit/input) | Scripted pad input for automated play | [`port_pad.gd`](../addons/port_kit/input/port_pad.gd) | In the game, developer |
| [`native`](../addons/port_kit/native) | The C and C++ that runs inside the game in place of console jobs (below) | headers in `spurs/`, `spu_rt/`, `lzma/` | In the game |

### addons/port_kit/native: native jobs

Nothing here models an SPU. A former SPU job becomes a function with a fixed signature. The registry finds it by
its key and runs it. Until a job's native body is written, a translated body can run through the stopgap adapter,
which turns each of its memory transfers into one checked copy, or a NULL_ZERO placeholder can stand in, zeroing
the outputs the title declares and completing. The devjobs gate, used only by developers, proves a
native body matches the original byte for byte.

```mermaid
flowchart TD
    code["Lifted game code and<br>the port's runtime"] --> reg["Job registry<br>pk_job_registry"]
    reg --> nat["Native body"]
    reg --> sg["Stopgap adapter<br>pk_stopgap"]
    reg --> nz["NULL_ZERO placeholder<br>pk_null_zero"]
    sg --> copies["Checked copies and<br>lock-line stores"]
    copies --- lock["Line stripes<br>pk_lockline, shared<br>with the PPU side"]
    nat --> done["Completion<br>counter and event flag"]
    copies --> done
    nz --> done
    lzma["Native LZMA decoder<br>pk_lzma"] --> nat
    gate[["devjobs gate<br>developer only, never shipped"]] -.proves.-> nat
```

| Folder | What it is | Entry points | In player builds |
|---|---|---|---|
| [`spurs`](../addons/port_kit/native/spurs) | The job ABI: arguments, I/O through `pk_job_io`, flags and status codes; the registry and its job profiler (per key and frame: calls, time, bytes, queue wait; off by default); completion helpers; the stopgap adapter | [`pk_job.h`](../addons/port_kit/native/spurs/pk_job.h), [`pk_job_registry.h`](../addons/port_kit/native/spurs/pk_job_registry.h), [`pk_stopgap.h`](../addons/port_kit/native/spurs/pk_stopgap.h), [`pk_stopgap_lifted.hpp`](../addons/port_kit/native/spurs/pk_stopgap_lifted.hpp) | Yes; stopgap entries only until each job's native body passes its gate |
| [`spurs` NULL_ZERO](../addons/port_kit/native/spurs/pk_null_zero.h) | Placeholder bodies (`PK_JOB_F_NULL_ZERO`): zero the outputs the title declares for each call, then complete; listed at boot and removed when the native body passes its gate | [`pk_null_zero.h`](../addons/port_kit/native/spurs/pk_null_zero.h) (`PK_NULL_ZERO_JOB`, `pk_nz_register`) | Yes, while a job is a placeholder |
| [`spurs` line stripes](../addons/port_kit/native/spurs/pk_lockline.h) | 256 striped locks keyed by the 128-byte line: every stopgap lock-line store takes its line's stripe, and so do the port's PPU reservation stores and any consumer that must see a multi-word store whole | [`pk_lockline.h`](../addons/port_kit/native/spurs/pk_lockline.h) | Yes |
| [`spu_rt`](../addons/port_kit/native/spu_rt) | Big-endian loads and stores, and SPU float arithmetic as native functions | [`pk_be.h`](../addons/port_kit/native/spu_rt/pk_be.h), [`pk_spu_float.h`](../addons/port_kit/native/spu_rt/pk_spu_float.h) | Yes |
| [`lzma`](../addons/port_kit/native/lzma) | A streaming LZMA decoder that fails closed on bad data | [`pk_lzma.h`](../addons/port_kit/native/lzma/pk_lzma.h) | Yes |
| [`devjobs`](../addons/port_kit/native/devjobs) | The bit-exact gate: job I/O records, a recorded guest memory, the `devjobs` command; record capture from a replay run, and `capture.py` to collect, gate and shrink failing records | [`pk_gate.h`](../addons/port_kit/native/devjobs/pk_gate.h), [`pk_jrec.h`](../addons/port_kit/native/devjobs/pk_jrec.h), [`pkjr.py`](../addons/port_kit/native/devjobs/pkjr.py), [`pk_capture.h`](../addons/port_kit/native/devjobs/pk_capture.h), [`capture.py`](../addons/port_kit/native/devjobs/capture.py) | Never |

The exact rules of the stopgap adapter (which channels and commands it accepts, and what is fatal) are in the
[native README](../addons/port_kit/native/README.md#the-stopgap-adapter).

One job call through the stopgap adapter:

```mermaid
sequenceDiagram
    participant Game as Game code
    participant Reg as Registry
    participant SG as Stopgap adapter
    participant Body as Translated body
    participant Mem as Guest memory
    Game->>Reg: run job (key, parameters)
    Reg->>SG: call with size checks
    SG->>Body: enter with a local buffer
    Body->>SG: DMA get
    SG->>Mem: one copy, if allowed
    Body->>SG: DMA put
    SG->>Mem: one copy, if allowed
    Body-->>SG: return
    SG-->>Reg: status
    Reg-->>Game: done, or a fatal report
```

### Checking and comparing

| Folder | What it is | Entry points | Who |
|---|---|---|---|
| [`capture`](../capture) | Headless runs on a hidden display with software rendering, frame dumps, image checks, a frame-time bench | [`run.sh`](../capture/run.sh), [`frames.gd`](../capture/frames.gd), [`checks.py`](../capture/checks.py), [`bench.gd`](../capture/bench.gd), [`bench_report.py`](../capture/bench_report.py) | Developer, CI |
| [`fidelity`](../fidelity) | Compares matched images region by region against limits | [`compare.py`](../fidelity/compare.py) | Developer |
| [`fidelity/scene`](../fidelity/scene) | Repeatable scene loads at a reference camera | [`scene_check.py`](../fidelity/scene/scene_check.py) | Developer |
| [`fidelity/pad`](../fidelity/pad) | The Godot pad against the port's own C pad player, poll by poll | [`compare_pad.py`](../fidelity/pad/compare_pad.py) | Developer |
| [`sandbox`](../sandbox) | Runs a command with no network, a read-only checkout and one writable folder | [`private.sh`](../sandbox/private.sh) | Developer, player build |

### ci: the gates

| Folder | What it is | Entry points | Who |
|---|---|---|---|
| [`ci/titles`](../ci/titles) | The lift tools (carve, job status, lift report, imports) on each title's real inputs, counts compared between two checkouts | [`check_titles.py`](../ci/titles/check_titles.py) | local |
| [`ci/guards`](../ci/guards) | No keys or decryption code, credits match, no private or generated paths, links resolve, fixture identity | [`scrub.py`](../ci/guards/scrub.py), [`credits.py`](../ci/guards/credits.py), [`paths.py`](../ci/guards/paths.py), [`links.py`](../ci/guards/links.py), [`fixture_revision.py`](../ci/guards/fixture_revision.py) | CI |
| [`ci/goals`](../ci/goals) | Reads each title's GOAL file and prints what is done and what is next | [`status.py`](../ci/goals/status.py); the [goal template](goal-template.md) | Developer |
| [`ci/check`](../ci/check) | Runs every check of the Nix flake without Nix | [`check.py`](../ci/check/check.py), [`checks.json`](../ci/check/checks.json) | CI, developer |
| [`ci/export`](../ci/export) | A public export's tree is the reviewed tree and its one parent is the previous public head (or none); the changelog and the change index name the same review findings | [`verify_export.py`](../ci/export/verify_export.py), [`changes.py`](../ci/export/changes.py); [`changes.json`](changes.json) | Release, CI |

### Toolchains and checks

There are two ways to get the same pinned tools, and two ways to run the same checks. Tests compare the two sides
and fail if they ever differ.

```mermaid
flowchart LR
    flake["nix/flake.nix"] --> shell["nix develop"]
    pins["toolchain/pins.json"] --> fetch["fetch or<br>offline bundle"]
    fetch --> env["toolchain.py env"]
    shell --> nixcheck["nix flake check"]
    env --> pycheck["ci/check/check.py"]
    nixcheck --> same{{"Same suites"}}
    pycheck --> same
    flake <-.drift tests.-> pins
    flake <-.drift tests.-> list["ci/check/checks.json"]
    list --> pycheck
```

| Folder | What it is | Entry points |
|---|---|---|
| [`nix`](../nix) | The flake: the shared shell, the `mkShell` helper for ports, and every check | `nix develop ./nix`, `nix flake check ./nix`; [nix/README.md](../nix/README.md) |
| [`localbuild/toolchain`](../localbuild/toolchain) | The same versions as official downloads, for Linux, Windows and macOS | `toolchain.py` (see above) |

### How a port uses Loom

A port pins Loom at one commit in one of three ways, installs the Godot addon into its project, and builds its
extension with Loom's template.

```mermaid
flowchart TD
    flake["Nix flake input"] --> loom[("Loom at a pinned commit")]
    sub["git submodule"] --> loom
    arch["Archive and hash<br>bootstrap_loom.py"] --> loom
    loom --> addon["install_addon.py<br>into the port's Godot project"]
    loom --> gdext["cmake localbuild/gdext<br>the port's extension"]
    addon --> game(["The port's game"])
    gdext --> game
```

Details: [localbuild/use](../localbuild/use).

### Samples and docs

| Path | What it is |
|---|---|
| [`samples/weft`](../samples/weft) | A tiny made-up title that goes through the whole player path: [`make_disc.py`](../samples/weft/make_disc.py) makes a synthetic disc, [`build.py`](../samples/weft/build.py) checks, derives, builds, guards and runs it |
| [`docs/building.md`](building.md) | The player's guide to building a port |
| [`docs/moves.md`](moves.md) | Where Loom's code came from, and the rules for moving code in |
| [`docs/outside-code.md`](outside-code.md) | How outside code and references are used and credited |
| [`docs/goal-template.md`](goal-template.md) | The template for a title's GOAL file |
| [`CREDITS.md`](../CREDITS.md) | Every outside project used, with its licence |
| [`VERSION`](../VERSION) | Loom's version, also in `plugin.cfg` |

`blender/`, `formats/` and `trace/` hold only placeholder files for now.
