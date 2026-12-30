# fidelity/scene: repeatable scene loads at a reference camera

`scene_check.py` checks that a scene converted from the player's game loads the same way every time and is seen
from the camera of a matched reference (an RPCS3 capture or footage the developer supplied). It then keeps a
receipt: no scene data leaves the machine, and nothing here extracts game data.

```sh
python3 fidelity/scene/scene_check.py --title title.json local/view.glb local/view.json [--render | --view]
python3 fidelity/scene/scene_check.py --title title.json            # pick up one reference from local/
```

**`title.json`** names the port: `{"id": "...", "profile": "...", "program_sha256": "<verified executable>"}`.

**The reference record**, `view.json`, has its two evidence files beside it: `view.save` (the starting save) and
`view.input` (the ordered input record).

```json
{
  "title": "<id>", "profile": "<profile>", "level": "<level id>",
  "program_sha256": "<the verified executable>", "scene_sha256": "<view.glb>",
  "save_sha256": "<view.save>", "input_sha256": "<view.input>",
  "start_us": 0, "end_us": 100000,
  "camera": {"eye": [0, 0, 4], "target": [0, 0, 0], "fov": 60}
}
```

Coordinates are Godot Y-up metres, the FOV is vertical degrees, the roll is zero, and times are microseconds from
the reference's start.

**What is checked:**
- **The title, profile and program** must match `title.json`. The scene, save and input SHA-256 values must match
  their files.
- **The GLB** must be self-contained, with no external URIs.
- **Animation:** an animated GLB gets a plan from `pack/gltf/anim_plan.py`; the probe loads it at that rate, and the
  receipt records the policy, rate and engine: for a planned rate the version the Godot that runs reports (not
  necessarily Loom's pin; one whose version cannot be read loads at the engine's own rate), else Loom's pin. A scene the
  planner cannot settle (unsupported tracks, no fitting rate, malformed animation data) loads at the engine's own rate
  as before, with policy `engine-default` in the receipt; `--anim-plan strict` refuses it with the reason before Godot
  runs. A static scene's receipt is unchanged.
- **Two loads:** `scene_probe.gd` loads the scene twice through port_kit's viewer, in a temporary project. Both loads
  must agree exactly on the meshes, the meshes inside the camera's frustum (at least one), the geometry hash and the
  camera, and the camera must match the reference.
- **`--render`** also takes a 1280x720 Forward+ frame on a display (run it under `capture/run.sh --vulkan`). The
  frame must change when the meshes are hidden, and both frames must be identical.
- **Receipt:** stored as `local/scene-checks/<sha256>.json` (plus `.png` with `--render`). `--view` then opens the
  viewer at the reference camera.

**Pickup:** with no file arguments, the check reads `local/view.json` or the single `local/references/*.json`. It
finds the GLB with the matching SHA-256 in `local/`, `references/`, `imports/` or `export/` (content-addressed imports
from `pack/gltf` included). It searches one level deep, ignores file links, and refuses linked folders and more than
one reference.

**Exit 2** with the reason on any refusal.

**Test:** the flake's `scene` check. It runs:
- headless: repeated loads, the viewer hand-off, a bad pose stopping both the viewer and the probe, the command
  line, pickup and the identity refusals;
- under `capture/run.sh --vulkan`: a back-facing triangle that is inside the frustum but draws nothing is refused,
  and the front view changes the frame.

Without Godot, only pickup and the identity checks run (in `tests`).

## Animation poses through the viewer

Godot's glTF import samples every animation on one grid from time 0, at 30 Hz unless told otherwise, so a key
between two grid points is lost while the animation's length stays right. `test_anim_bake.py` checks this on GLBs
it writes itself, loaded by `anim_probe.gd` through port_kit's `read_scene` in a temporary project:

- **The pulse:** node `pulse` moves along X through 0, 1, 0 at 0, 1/60 and 2/60 s (LINEAR). With the old call
  (`read_scene(path)`, rate 0) the pose at 1/60 s comes back as 0 on Godot 4.7 while the length is still 2/60 s.
  With `read_scene(path, 60)` every pose holds.
- **The comparison:** poses are sampled at every source key and every midpoint and compared with a piecewise-linear
  expectation computed from the keys the test wrote, within 1e-5. Godot's own numbers are never the reference.
- **Must-fail control:** a pulse whose middle key is flattened has the same length and key count; it fails the
  comparison at exactly that source key.
- **Static scenes:** a lone marker at (3, 0, 0) loads the same at rate 0 and 60, with no animation player.
- **Refusals:** a negative rate, one above 120 Hz, NaN and infinity read nothing.
- **Packed scenes:** the 60 Hz pulse and the marker are also packed, saved as `world.scn`, reloaded through
  `world_scene` and compared again.

**Planned rates:** the same probe takes the rate from a plan through the viewer's `plan_rate`. The 60 Hz pulse
gets 60 and keeps every pose after a `.scn` round trip too; a 25 Hz pulse gets 25 and keeps its peak; the marker
gets 0 and loads unchanged; the 25 and 60 Hz pulses in one GLB are refused in strict mode, and by default get an
`engine-default` plan that loads exactly as the engine's own call (baked at 60 Hz the 25 Hz peak is shown lost). A
plan made for other bytes, another engine version (the next patch, or a version without its patch unless the engine's
patch is 0), a malformed version (reported, also in an `engine-default` plan), another schema or policy, other import
flags, a rate above 120 Hz or not a whole number, a rate given as text, a rate not among the plan's candidates (45, or
25 without the hint recorded), candidates without the base rates, a linear-grid plan with another key-time tolerance
(1e-4 s, 3 float32 steps, none), or an `engine-default` plan with a rate is refused (-1), and nothing is read. A rate
among recorded candidates (45 beside 30, 60 and 120) is accepted, and an `engine-default` plan made on another engine
version loads exactly as the engine's own call.
`test_scene_check.py` checks the receipts: 60 and 25 Hz plans, and `engine-default` for the mixed file and a STEP
track and a sampler with its key times out of order, which strict mode refuses; with the pin read as 4.6.0 an
animated scene still passes, its receipt naming the running Godot's version.

The flake's `scene` check runs it; without Godot only the comparator and planner cases run.

**Origin:** rc-godot `tools/scene_check.py`, `tests/scene_probe.gd` and their tests (tooling 015750d), moved under
MIT. The title record became an argument, the probe runs in a temporary project holding port_kit, and the render is
Forward+ rather than Compatibility. The helpers come from `pack/store`.
