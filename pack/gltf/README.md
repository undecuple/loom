# pack/gltf: glTF exports into verified GLBs

`import_scene.py` turns a glTF 2.0 Separate export (`.gltf` with its `.bin` files and PNG or JPEG textures, as
Blender or Spindle writes it) into one GLB, then keeps it only after Godot has loaded it through port_kit's viewer.

```sh
python3 pack/gltf/import_scene.py export/scene.gltf [--out local/imports] [--godot godot]
```

- **Packing (`pack()`):**
  - checks every buffer, view and image against the export folder. Only relative local URIs pass: no schemes,
    queries, fragments, absolute paths, dot-files or links, and nothing outside the folder;
  - refuses compressed exports (Draco, meshopt, Basis) and WebP;
  - writes a deterministic GLB: one buffer with its views re-based, and each image embedded once by content.
- **Verification:** the GLB is loaded headless in a temporary project holding a copy of `addons/port_kit` and
  `check_import.gd`. Godot must report visible geometry, with no errors and no leaks. Its one-line report (meshes,
  surfaces, textured surfaces, triangles, bounds) is printed.
- **Storage:** `OUT/<sha256>.glb`. Importing the same scene again gives the same file, and an existing object must
  match byte for byte.
- **Exit 1** on any refusal, with the reason.

**Test:** `python3 -m unittest discover -s pack/gltf`. Without Godot, only the packing refusals run. The flake's
`gltf` check runs all three cases with Godot 4.7.2:
- a two-placement textured triangle (the exact Godot report, shared image embedding, idempotent storage, a
  truncated texture, an empty scene);
- a parent transform with indices;
- eight unsafe URIs, view and buffer length errors, a compressed or empty or wrong-version export, and a non-PNG
  texture.

The texture is a generated PNG.

**Origin:** rc-godot `games/rc1/import_scene.py`, `check_import.gd` and `test_import_scene.py` (integration
015750d), moved under MIT. The Godot project, output folder and binary became arguments; the
test's R&C art became a generated PNG.
