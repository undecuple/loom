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
- **Verification:** the GLB is loaded headless in a temporary project holding a copy of `addons/port_kit` and
  `check_import.gd`. Godot must report visible geometry, with no errors and no leaks. Its one-line report (meshes,
  surfaces, textured surfaces, triangles, bounds) is printed.
- **Storage:** `OUT/<sha256>.glb`. Importing the same scene again gives the same file, and an existing object must
  match byte for byte.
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
- with Godot, the coloured export imports with the same report as the plain one.

The texture is a generated PNG.

**Origin:** rc-godot `games/rc1/import_scene.py`, `check_import.gd` and `test_import_scene.py` (integration
015750d), moved under MIT. The Godot project, output folder and binary became arguments; the
test's R&C art became a generated PNG.
