# pack/gltf: glTF exports into verified GLBs

`import_scene.py` turns a glTF 2.0 Separate export (`.gltf` with its `.bin` files and PNG or JPEG textures, as
Blender or Spindle writes it) into one GLB, then keeps it only after Godot has loaded it through port_kit's viewer.

```sh
python3 pack/gltf/import_scene.py export/scene.gltf [--out local/imports] [--godot godot] [--anim-plan default|strict]
```

- **Packing (`pack()`):**
  - checks every buffer, view and image against the export folder. Only relative local URIs pass: no schemes,
    queries, fragments, absolute paths, dot-files or links, and nothing outside the folder;
  - refuses compressed exports (Draco, meshopt, Basis) and WebP;
  - writes a deterministic GLB: one buffer with its views re-based, and each image embedded once by content;
  - embeds Spindle's per-instance colours (below).
- **Per-instance colours:** a Spindle export keeps RGBA8 per-vertex colours for a placement of a shared mesh in the
  node's `extras.spindle_instance_colors`: `format` (`RGBA8`), `space`, `vertices`, and either `file`, `offset` and
  `length` into a `.bin` sidecar beside the export (`OUT.instance-colors.bin`) or `data` in base64 (the inline
  option). The sidecar is outside the glTF's buffers, so packing resolves it explicitly:
  - the file must be a safe relative `.bin` in the export folder, hold `offset + length` bytes, and `length` must be
    four bytes per vertex (inline data likewise); a missing or short sidecar, a mismatched count, another format or
    a malformed reference refuses the export;
  - the bytes are embedded once by content in a buffer view, and the reference is rewritten to
    `{format, space, vertices, bufferView}` (the node's other extras are kept). The sidecar and inline forms of the
    same colours pack to the same GLB, and a changed colour byte changes it.

  Embedding rather than refusing keeps the GLB self-contained, as for buffers and images. Loom has no Godot-side
  reader of these colours yet: Godot keeps node extras as the node's `extras` metadata, and a consumer would read the
  named view from the GLB (for example `GLTFBufferView.load_buffer_view_data`).
- **Animation bake plan (`anim_plan.py`):** Godot's import samples every animation on one grid from time 0 (30 Hz
  by default), so keys between grid points are lost. Before Godot runs, the planner picks one rate for the GLB:
  - candidates are 30, 60 and 120 Hz plus each animation's integral `extras.spindle_fps` up to 120 (a hint only adds
    a candidate; any other hint, such as a fraction or an oversized number, is ignored; of more than 8 distinct hints
    besides the base rates the 8 smallest count and the plan's `reasons` name the rest); the smallest rate whose grid
    holds every key time of every channel wins (policy `linear-grid-v1`). **A 25 or 50 fps clip needs its hint:**
    without it no candidate's grid holds its keys and the file falls back (below). Spindle writes the hint;
  - a key time holds when it is within 1e-5 s of a grid point or, where float32 key times are coarser (from 64 s
    on), within two float32 steps at that time (6.1e-5 s at 400 s); a time where float32 cannot place a grid point
    within a quarter step (from 16384 s at 120 Hz) is on no grid;
  - the planner reads LINEAR translation, rotation and scale channels on float inputs inside the GLB's own chunk.
    Counts, key times, hint candidates (8) and the predicted baked keys are bounded before reading; each sampler input
    is read and scanned once however many channels share it, and a candidate's baked keys are counted before its
    scan, so the work stays within at most 11 candidate scans of the bounded key times;
  - a scene without animation channels gets 0 and loads exactly as before, with no plan file;
  - **what the planner cannot settle**: a STEP, CUBICSPLINE, morph-weight or pointer track, sparse or non-float
    inputs, a file past a resource limit, keys no candidate's grid holds (such as 25 and 60 Hz clips in one file),
    and malformed animation data (key times not finite, non-negative and strictly increasing, an accessor, view or
    buffer out of bounds or of the wrong type, a container or JSON chunk it cannot read):
    - **default mode** refuses nothing that imported before and keeps today's behaviour: the plan's policy is
      `engine-default`, rate 0 (the engine's own 30 Hz call), and `reasons` lists each unsupported track, the
      animation, target, time and distance of the first key off the 120 Hz grid, or what is malformed. The scene
      goes on to Godot exactly as before (if Godot itself rejects the file, it did so before too), and the policy
      shows in the plan and in scene receipts;
    - **strict mode** (`--anim-plan strict`) refuses the scene with the first reason, before Godot runs. It is for a
      port whose own animation tests pass and that wants a lossy bake or bad animation data to stop the build;
  - the plan, `OUT/<sha256>.animation-plan.json` beside the GLB, records `schema` (`loom.animation-plan/1`),
    `glb_sha256`, `policy`, `bake_hz`, `reasons`, the import flags (`trim` false, `remove_immutable_tracks` true), the
    key-time tolerance (`time_tolerance_s`, `time_tolerance_ulps`) and the Godot version it is for. For a planned rate
    that is the version the Godot that loads the GLB reports (`GODOT --version`, `MAJOR.MINOR[.PATCH]`), so a Godot
    other than Loom's pin plans for itself. import_scene, launch_scene, scene_check and `anim_plan.py --godot` read
    it after planning and only for a planned rate, in a process group of its own that is stopped (TERM, 2 s, KILL)
    on a timeout, and on a SIGINT (Ctrl-C), SIGTERM or SIGHUP to the script, which is raised again after that; on
    Windows the group comes from `CREATE_NEW_PROCESS_GROUP` and only the process itself is killed.
    When the version cannot be read (odd output, no line, a failure or a timeout), the default mode falls back to
    `engine-default` with that reason and strict mode refuses. An `engine-default` plan holds on any engine, reads no
    version and names Loom's pin. port_kit's viewer uses a `linear-grid-v1` plan only for those bytes, that engine
    version (compared as numbers, a missing patch read as 0) and the planner's tolerance, and only at a rate among the
    plan's candidates; an `engine-default` plan (rate 0) on any engine version (`plan_rate`,
    `-- scene.glb --plan PLAN`).

  ```sh
  python3 pack/gltf/anim_plan.py scene.glb [--out plan.json] [--godot GODOT | --engine VERSION]
                                 [--anim-plan default|strict]
  # ANIMATION PLAN PASS policy=linear-grid-v1 bake_hz=60 ... | PASS policy=engine-default ... reasons=N first: ...
  # | FAIL: reason
  ```
- **Verification:** the GLB is loaded headless in a temporary project holding a copy of `addons/port_kit` and
  `check_import.gd`. Godot must report visible geometry, with no errors and no leaks. An animated GLB is loaded at
  its plan's rate. Its one-line report (meshes, surfaces, textured surfaces, triangles, bounds) is printed, then the
  stored path, the plan's path, and for an `engine-default` plan its first reason. Godot gets up to 900 s
  (`IMPORT_TIMEOUT`; `import_scene(..., timeout=)`), so a loaded machine is waited for; a Godot still running after
  that fails as `import check: Godot did not finish checking the scene within 900 s (it hung or the machine is
  overloaded); nothing was stored`.
- **Storage:** `OUT/<sha256>.glb`, and for an animated scene its plan beside it. Importing the same scene again
  gives the same file, and an existing object must match byte for byte. The GLB keeps the source keys, so a new
  policy only rewrites the plan. A scene baked from it (a port's `world.scn`) keeps the tracks it was baked with:
  its producer bakes at the plan's rate and rebuilds when the GLB's SHA-256, the plan's policy or rate, or the engine
  changes. Loom itself writes no `.scn`.
- **Exit 1** on any refusal, with the reason.

**Test:** `python3 -m unittest discover -s pack/gltf`. Without Godot, only the packing cases run. The flake's
`gltf` check runs every case with Godot 4.7.2:
- a two-placement textured triangle (the exact Godot report, shared image embedding, idempotent storage, a
  truncated texture, an empty scene);
- a parent transform with indices;
- eight unsafe URIs, view and buffer length errors, a compressed or empty or wrong-version export, and a non-PNG
  texture;
- per-instance colours (these three run without Godot): two differently coloured placements of one mesh get their
  own views with the right bytes, equal runs share one, inline and sidecar pack identically, and one changed colour
  byte changes the GLB; refusals for a missing sidecar, a short one, a wrong vertex count or length, an offset past
  the end or negative, another format, an unsafe or non-`.bin` file, both or neither of file and data, bad base64 and
  a non-object reference;
- with Godot, the coloured export imports with the same report as the plain one;
- an animated export (a 60 Hz pulse on the triangle) imports with its plan stored beside the GLB (60 Hz in both
  modes); a STEP track, 25 plus 60 Hz clips and a sampler with its key times out of order import by default with an
  `engine-default` plan and its reason, and are refused before Godot runs in strict mode (also through the command
  line); with a stand-in Godot reporting 4.8 (no Godot needed), an animated export imports in the default mode,
  planned and `engine-default` alike, the planned one naming 4.8, and a static one asks no version; a stand-in whose
  version cannot be read (`4.7.2-custom`, two lines, none) still imports an animated export by default at the
  engine's rate, and strict mode refuses it; with the real Godot and the pin read as 4.6.0, an animated export still
  imports, planned for the Godot's own version;
- with stand-in Godots (no Godot needed), the default wait is at least 600 s and a slow one that finishes inside the
  wait is stored, and one that runs past a 2 s wait fails the import check by its message and stores nothing (with
  the wait removed, the test fails on its missing error).

`test_anim_plan.py` (no Godot) covers the planner: the static scene (0), 60 Hz pulses and a 61-key clip (60, the same in
both modes), a 25 Hz-only pulse (25), the mixed 25/60 file (refused in strict mode with its clip, target, time and
distance; `engine-default` with that reason by default), the smallest fitting rate, keys deciding over hints,
out-of-range, non-integral and oversized hints ignored (a 401- and a 5000-digit number), nine distinct hints planned as
usual with the largest ignored and named, every channel checked; float32 times on a 400 s clip (60 Hz kept; 1 ms off and
a time past float32's 120 Hz resolution fall back); 8000 channels on one 15000-key input planned in well under 2 s, as
one channel is, and a 3e7-key bake refused before any scan; STEP, CUBICSPLINE, weights, a missing target node, sparse,
non-float and external inputs and each resource limit (strict refuses, default falls back listing every unsupported
track, at most 16 plus a count); bad times, out-of-bounds accessors, views and strides, broken containers, non-finite
JSON numbers and an error no named check covers (strict refuses, default records the reason); engine versions (4.8
equals 4.8.0, 4.7.2 differs from 4.7.3, malformed ones refused in both modes); `godot_version` on stand-in binaries
(stable, patch-0, rc and dev lines; no line, two lines, a failing, missing or hanging binary refused; a wrapper that
hangs after starting a child, and one that exits leaving the child holding its output, both return soon after the
timeout with no process left) and `plan_for` (planned for the running Godot; a static scene, an `engine-default` plan
and a strict refusal run none; an unreadable version falls back by default and is refused in strict mode); the plan's
fields; and the command line (0, 1 and 2; `--godot` asked only for a planned rate). The Godot side, with plans accepted
and refused by the viewer, is in `fidelity/scene/test_anim_bake.py`.

The texture is a generated PNG.

**Origin:** rc-godot `games/rc1/import_scene.py`, `check_import.gd` and `test_import_scene.py` (integration
015750d), moved under MIT. The Godot project, output folder and binary became arguments; the
test's R&C art became a generated PNG.
