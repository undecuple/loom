# fidelity/placement: scoped placement identity

`placement_id.py` checks that every placed object in a converted scene keeps its identity through export and
import: the same key, the same logical parent, the same world matrix and the same mesh sharing as an **intent
record** written before export. It checks the GLB twice:

- **raw:** the GLB's own node extras, node graph, node matrices and mesh data (Python standard library, no Godot);
- **runtime:** after Godot loads the GLB through port_kit's viewer, the same way a port shows a scene.

It is separate from [`fidelity/scene`](../scene), whose probe looks only at visible meshes in scene order.

```sh
python3 -I -B fidelity/placement/placement_id.py ref --intent intent.json --glb scene.glb -o scene.ref.json
python3 -I -B fidelity/placement/placement_id.py raw --intent intent.json --ref scene.ref.json scene.glb
python3 -I -B fidelity/placement/placement_id.py runtime --intent intent.json --ref scene.ref.json scene.glb \
    [--route route.json] [--receipt receipt.json] [--godot godot]
```

Both checks take `--mode strict` (the default) or `--mode reconstruct --map map.json`, and `--json` to print the
whole result. **Exit 0** when every key is observed (status `observed`) or reconstructed through the map
(`reconstructed`), **1** when the comparison fails, with one `FAIL code key detail` line per failure, and **2** when
an input is refused.

## The key

A placement node carries its key in its glTF node extras, written by the converter before export, including on
empty logical parents:

```json
{"extras": {"loom_v": "1", "loom_profile": "toy", "loom_container": "room-a", "loom_object": "17",
            "loom_part": "a", "loom_occurrence": "0"}}
```

- The key is the ordered tuple (profile, container, object, part, occurrence). The container scopes the object, so
  object 17 in room-a and object 17 in room-b are different keys.
- All five values are non-empty canonical strings: no surrounding spaces, printable, NFC.
- The occurrence is unsigned decimal with no leading zero except `0`. It is a placement ordinal from the source,
  assigned before any sorting or splitting, and every part of one placement shares it.
- The part `@root` is reserved for a placement's logical parent; no other value may start with `@`.
- A node with any `loom_` field must be a complete key with `loom_v` `"1"`, and nothing else: otherwise it fails
  `bad_key`. A node with no `loom_` field is unkeyed and ignored (Godot's own scene root, for example).

Nodes are joined to the intent by their key only: never by display name, position in the file or the scene, mesh,
or nearest transform.

## The intent record

Frozen before export, and independent of any one file:

```json
{
  "format": "loom.placement-intent/1",
  "mesh_sources": {"tri": {"geometry": "<sha256>"}},
  "nodes": [
    {"key": ["toy", "room-a", "17", "@root", "0"], "parent": null,
     "world": {"basis": [[-1, 0, 0], [0, 1, 0], [0, 0, 1]], "origin": [10, 0, 0]}, "mesh": null, "name": "root"},
    {"key": ["toy", "room-a", "17", "a", "0"], "parent": ["toy", "room-a", "17", "@root", "0"],
     "world": {"basis": [[-1, 0, 0], [0, 1, 0], [0, 0, 1]], "origin": [9, 0, 0]},
     "mesh": {"mesh_source": "tri", "sharing_group": "tri/base", "copy_reason": null, "variant": null}}
  ]
}
```

- **`parent`** is the expected logical parent's key, or null. In a file it is the nearest keyed ancestor, so unkeyed
  nodes in between don't matter.
- **`world`** is the Godot-space world matrix: the basis as three rows, and the origin, in metres. glTF and Godot are
  both right-handed and Y-up in metres and the runtime import doesn't re-orient nodes, so the raw check's conversion
  is the identity, applied once.
- **`mesh`**: `mesh_source` names the source mesh, and placements in one `sharing_group` must share one mesh.
  A source split over more than one group is a declared copy. Each group then gives `copy_reason`
  (`baked_vertex_color` is the one reason) and a `variant`, and no two groups may have the same variant: a copy
  declaration can't excuse a split that changes nothing.
- **Digests:**
  - `geometry` (per source) is the SHA-256 of the mesh's triangles. Each triangle is its sorted triple of positions,
    quantised to 1e-5 m; the triangles are sorted and written as compact JSON.
  - `variant` is the same with each position paired with its RGBA8 colour, or null for a mesh without colours.
  - Winding and vertex order change neither digest. Godot reverses glTF's winding on import.
- `name` is optional, the display name at export, used only in messages.
- **Refused** (exit 2): unknown or missing fields, an unknown format, a repeated key, a parent not in the intent,
  a parent cycle, a part whose occurrence differs from its `@root`, a singular or non-finite world, NaN or repeated
  JSON members, an unknown mesh source or copy reason, and a split without declared copies.

## What is compared

The observation is the same shape for both checks, and one comparison reads both:

- **Keys:** every node's extras go into a multimap before any uniqueness check. Then:
  - a key seen twice fails `duplicate`;
  - a key not in the intent fails `unexpected`;
  - an expected key that is missing fails `identity_lost`;
  - a keyed node outside the GLB's default scene fails `unreachable` (raw only: Godot never loads it).
- **Parents:** the observed keyed parent must be the intent's (`parent`). A node moved to another parent fails even
  when its matrix compensates and its world is unchanged.
- **Worlds:** a world is compared in all nine basis elements and three origin components, to 1e-5 absolute, and
  the determinant's sign is compared on its own (`reflection`). A non-finite matrix fails `nonfinite`, and a
  singular one fails `singular`. A decomposition into absolute scales and angles would lose a reflection, so none is
  used.
- **Sharing:** placements are grouped by their live mesh within one load (the mesh index raw, the `Mesh` resource at
  run time) and compared with the intent's groups as sets of keys (`sharing`). Mesh identities are never compared
  between runs.
- **Mesh data:** each mesh's geometry must equal its source's (`geometry`) and its colours its declared variant
  (`variant`). A mesh where the intent has none, or the reverse, fails `mesh`.
- **Results:** the result's `records` are sorted by the complete key. `sharing` lists the observed groups, and the
  raw check adds `order_digest`, a digest of the node array in file order. A valid reorder changes the order digest
  but not the result.

### Collapsed parents

If an importer merges a keyed parent into its only child, the parent's key is gone from the file.

- **Strict mode** (independent parent identity required): the parent fails `identity_lost`, and the survivor's parent
  fails too, whatever map is given.
- **Reconstruct mode:** the parent can be reconstructed through a map captured when it was merged (for example by
  an import hook):

```json
{"format": "loom.placement-map/1",
 "collapsed": [{"source": ["toy", "room-c", "30", "@root", "0"], "survivor": ["toy", "room-c", "30", "a", "0"],
                "source_local": {"basis": [[0, 0, 1], [0, 1, 0], [-1, 0, 0]], "origin": [0, 0, 5]}}]}
```

  - **Map checks:** an entry is used only when its source is in the intent and absent from the file, and its
    survivor is observed once and is the source's only expected child. Otherwise the entry fails `bad_map`.
  - **The reconstructed world** is the captured `source_local` under the source's observed parent, and must match
    the intent's world. The survivor's own world is checked as usual, and its observed parent must be the source's
    parent.
  - **The result:** the source's record says `reconstructed`, never `observed`, and so does the result's status.
  - **No guessing:** without a verified entry the parent fails `identity_lost`, even when the geometry matches.
    A missing key is never filled in from the intent.

## The file reference and stale files

`ref` writes `{"format": "loom.placement-file/1", "glb_sha256", "intent_sha256"}`. Both checks refuse a GLB or
an intent whose SHA-256 differs (`stale_file`, `stale_intent`).

A mutated or re-exported GLB gets a fresh reference, while the intent stays the original one. The intent describes
the scene, not a file.

## The runtime route

The runtime check copies `addons/port_kit` and `placement_probe.gd` into a temporary project and runs Godot
headless once for all its GLBs.

- **The load:** each GLB is read with `viewer.read_scene(path, 30)`. That is `GLTFDocument.append_from_file` with
  flags 0 and no base path, then `generate_scene` at 30 FPS, untrimmed, with constant tracks removed. The scene is
  added under a `Node3D` parent with an identity transform.
- **The traversal:** after one process frame, the probe records the scene root and every descendant. Unowned,
  hidden and non-mesh nodes are included, and nothing is filtered or deduplicated in GDScript.
- **The route record:** the probe reports the route: the engine version and build hash, the precision, the
  registered glTF extensions, and the loader's fixed values.
  - `check_route` refuses a route other than those fixed values.
  - With `--route` (the `route` of an earlier receipt), any difference is refused (exit 2), so results from two
    routes are never compared.
  - A test checks that `viewer.gd`'s `read_scene` still makes exactly these calls.
- **Static scenes only:** a GLB with animations or skins, external URIs or sparse accessors is refused.
- **Colours:** Godot 4.7 keeps vertex colours as 8 bits, truncating.
  - RGBA8 colours (normalised `UNSIGNED_BYTE`) give the same variant raw and at run time for every value.
  - A float colour between two 8-bit steps comes back one step lower at run time, so its variant differs. Export
    colours as RGBA8.

## Tests

`python3 -m unittest discover -s fidelity/placement/test`, on GLBs written by
[`test/fixtures.py`](test/fixtures.py), a small standard-library GLB writer. Every fixture runs through the raw
check, and with Godot on `PATH` (the flake's `scene` check) through the runtime check too.

| Fixture | Expected |
|---|---|
| Reorder | Node array and sibling order reversed, indices remapped, every display name the same: passes. Only the part keys swapped: `transform` for both. |
| Mirrored parent | `@root` at (10, 0, 0) with basis diag(-1, 1, 1), parts at local (1, 0, 0) and (0, 2, 0): A at (9, 0, 0), B at (10, 2, 0), determinants -1, one shared mesh. Without the reflection: `reflection`, also for B, whose origin is the same. |
| Hierarchy and scope | Parent key dropped: `identity_lost` and `parent`. B reparented with a compensating matrix: `parent`. Object 17 again in room-b: passes. The full room-a tuples twice: `duplicate`. |
| Single-child collapse | Strict: `identity_lost`, with or without a map. Reconstruct without a map: `identity_lost`; with a verified map: `reconstructed`. A wrong captured transform, a swapped map, or a map for a parent that is still there: `transform` or `bad_map`. |
| Mesh copies | Shared: passes. An unannounced copy: `sharing`. A declared red/blue split: passes; with red twice: `variant`; with a moved vertex: `geometry`. Red and blue recombined into one mesh: `sharing` and `variant`. |
| Hidden nodes | A hidden mesh part and a hidden marker are observed, and seen hidden at run time. An unexpected hidden keyed node: `unexpected`. |
| Malformed keys | `loom_v` "2", a missing field, a number: `bad_key`. |

Without Godot the tests also check:

- **Inputs:** the intent and map refusals, stale files with fresh references, the order digest, the raw GLB
  refusals, and non-finite and singular observed matrices.
- **Digests and the command line:** the digests' independence from winding and vertex order, and the command line.

With Godot they also check the route and its refusals, the colour precision above, and the command line with
`--route` and `--receipt`.

**Plants:** copies of `placement_id.py`, each with one guard removed, must fail the named tests in both checks:

| Plant | Must fail |
|---|---|
| Join by display name | reorder passes; swapped part keys fail by transform |
| Compare decomposed scale and angles instead of the full basis | reflection removed fails even for B |
| Uniqueness check before the multimap | full tuple duplicated |
| Collapse accepted without a map | collapse strict; collapse without map; parent key dropped |

**Later:** writing the keys from Spindle's converter, a check through Godot's editor import (its own preset, root
scale, node processing, mesh compression, LOD and instancing frozen separately), and Blender and exporter pins
for real exports.
