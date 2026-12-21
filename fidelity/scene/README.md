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

**Origin:** rc-godot `tools/scene_check.py`, `tests/scene_probe.gd` and their tests (tooling 015750d), moved under
MIT. The title record became an argument, the probe runs in a temporary project holding port_kit, and the render is
Forward+ rather than Compatibility. The helpers come from `pack/store`.
