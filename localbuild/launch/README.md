# localbuild/launch: show a scene only after the player's files pass

`launch_scene.py` is the pattern a local build follows before it shows anything made from the player's game:

```sh
python3 localbuild/launch/launch_scene.py MANIFEST.json GAME_FOLDER SCENE.glb|SCENE.gltf [--probe] [--godot GODOT]
                                          [--anim-plan default|strict]
```

1. **Input check:** `pack/inputs/check.py` checks GAME_FOLDER against the title's manifest: the PARAM.SFO identity
   first, then names, sizes and SHA-256. If it fails, the input report is printed and nothing is loaded.
2. **Scene check:** the scene (a glTF Separate export is packed by `pack/gltf` first) is loaded headless through
   port_kit's viewer. It must report visible geometry with no errors. Spindle's per-instance colours must be
   complete first: packing embeds them, and a GLB's sidecar references are checked in place, so a missing or short
   sidecar refuses the scene (see `pack/gltf`). An animated scene gets its bake plan first (`pack/gltf/anim_plan.py`),
   for the version the Godot it runs reports, and is loaded at that rate here and in the viewer. A scene the planner
   cannot settle loads at the engine's own rate, as before, with a note naming why; with `--anim-plan strict` it is
   refused and nothing is loaded.
3. **Viewer:** only then does the viewer open it in a window. `--probe` stops after step 2 and prints Godot's
   one-line report.

Exit 1 when the inputs or the scene are refused.

**Test:** `python3 -m unittest discover -s localbuild/launch`, with Godot (the flake's `gltf` check runs it). It
covers a probe of a glTF and a GLB after a passing check, the wrong version (refused before Godot runs), a changed
executable, an empty GLB, a file that isn't a scene, and a complete export with per-instance colours. Without Godot,
a glTF export and a GLB whose colour sidecar is missing or short are refused before Godot would run, and so is a
STEP-animated export in strict mode, and a 60 Hz pulse probes on a stand-in Godot reporting 4.8 with a plan for
4.8. With Godot, a 60 Hz pulse probes in both modes and with the pin read as 4.6.0, and a STEP track probes by
default with an `engine-default` note. All inputs are synthetic, including the PARAM.SFO.

**Origin:** rc-godot `launch_scene.py` (2234cde), moved under MIT. The manifest check
replaces R&C's title.json media check. The packing tool behind it, `blender_scene.py`, went to Spindle as
`spindle/core/combine.py`.
