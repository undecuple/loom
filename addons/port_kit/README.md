# addons/port_kit: shared Godot pieces for the ports

A port installs this folder as `res://addons/port_kit/` with
[`localbuild/use/install_addon.py`](../../localbuild/use) (a stamped copy, without the tests, that `--check` verifies
in the port's CI). Scripts refer to each other by relative path or by that address. The folder ships no `.uid` files:
each port's project generates its own when it imports the addon, and a reinstall keeps them.

`plugin.cfg` lists the addon under Project Settings > Plugins with Loom's version. Enabling it adds the **Port
status** dock (below); everything else in the addon works whether or not it is enabled.

## status/: the Port status dock

One row per report, with its state (PASS, FAIL or INFO), a one-line summary, and the problems underneath (failing
rows open, the first 50 lines, then a count):

| Report | Written by | Row |
|---|---|---|
| `loom.lift-coverage/1` | [`lift_coverage.py --json`](../../lift/ppu) | functions lifted of those listed, gap and mid-function targets, unhandled markers; PASS or FAIL when run with `--baseline`, INFO without |
| `loom.job-status/1` | [`job_status.py --json`](../../lift/spu) | SPU jobs: native, stopgap, null and missing; FAIL on any problem |
| `loom.import-status/1` | [`import_status.py --json`](../../lift/imports) | imports and syscalls: native, reviewed stubs and missing, plus the latest boot's fatal report; FAIL on any problem or a fatal report |

The dock reads the files and folders in the project setting `port_kit/status/reports` (a folder's `*.json` files,
not its subfolders; a relative path is relative to the project folder). The default is `../local/status`, the port
repository's ignored `local/` folder, so a port writes each tool's `--json` report there. Other JSON files are
skipped. A file that isn't valid JSON shows as a failed row. With two reports of one kind, the newer counts. The
dock rereads when a file changes, or on Refresh. The reports hold counts, key numbers and names only.
`status_panel.gd` is a plain Control, so a port's own tools can show it outside the editor too.

## viewer/

A scene viewer for converted scenes and fixtures.

```sh
godot --path PROJECT res://addons/port_kit/viewer/viewer.tscn -- scene.glb [--pose pose.json]
godot --path PROJECT res://addons/port_kit/viewer/viewer.tscn            # the procedural demo yard
```

- **Framing:** fits every visible mesh on the camera's cull mask into view, for either aspect mode. It refuses
  hidden or culled meshes, points, lines and non-finite bounds; flat surfaces are fine.
- **Poses:** `{"eye": [x, y, z], "target": [x, y, z], "fov": degrees}`. Non-finite values, a FOV outside 1-179,
  an eye on its target and a straight-up view are refused.
- **Controls:** RMB look, WASD fly, Q/E down and up, Shift four times faster, R back to the first camera, Esc quit.
- **Exit 2** when the GLB is unreadable or has no visible geometry, or the pose is invalid.
- **Embedding:** set `use_command_line = false` to embed the viewer in a scene or a test. It then shows the demo
  yard, and `read_scene`, `frame_scene` and `load_pose` are called directly.
- **`demo_yard.gd`:** an original pump station built from boxes and labels, with no game art. It is the no-argument
  scene and a fixed render subject for capture checks.

## viewer/ with a start menu

`menu_viewer.tscn` is the viewer behind a start menu (`viewer_menu.gd`, a Control) with Open viewer, Controls and
Exit. It takes arrow keys, Enter, Esc, mouse clicks and controller A, B and D-pad. Prompts follow the last device
used. Esc or Start returns to the menu. A GLB given on the command line skips the menu.

- **UI pack (optional):** set `pack_folder` and `title_id` on the scene. The pack is `menu.json`
  (`{"schema": 1, "title": ID, "labels": {"start": ..., "controls": ..., "quit": ..., "accept": ..., "back": ...}}`,
  each label at most 30 characters) plus up to four PNG glyphs (`key_accept`, `key_back`, `pad_accept`,
  `pad_back`, each at most 512x512 and 1 MiB). Only those fixed, inert files are read. A pack for another title, or
  a malformed one, leaves the current labels. A port keeps its pack private; the addon ships none.
- **The default labels are drafts**: their final wording is still to come.

## Test

```sh
nix develop ./nix -c addons/port_kit/test/run_test.sh     # also the flake's port_kit check
```

The test copies the addon into a temporary project and imports it, checking that the addon ships no `.uid` files.
It then runs:
- `check_menu` headless: keys, pad and mouse, the Controls page, no flying behind the menu, Esc back, and UI packs
  (accepted, another title's, a broken glyph, an over-long label);
- a capture of the start menu on Forward+, where the selected row must show the accent colour;
- `check_framing` and `check_viewer` headless: the yard, flying and Shift, the R reset, a pose and seven refused
  poses, a synthetic GLB written, read and framed, and refused paths;
- a capture of the yard on Forward+ (lavapipe), which must be busy and colourful, with an impossible check as a
  negative control;
- a run with a missing GLB, which must exit 2;
- `check_status` headless: a row for each report kind, its state and summary, a gate failure, a fatal boot report,
  60 problems capped at 50, an unknown schema skipped, the newest report kept, a broken file shown as failed, the
  signature changing on a rewrite, and the panel filled from the project setting;
- the editor, headless, with the plugin enabled: no errors, the dock added to the layout, and nothing written into
  `project.godot`.

The menu comes from rc-godot's tooling repository, at adba1f2: `menus/viewer_menu.gd`,
`boot.gd` (here `menu_viewer.gd`) and `tests/check_menu.gd`. The pack folder and title became properties, and the
checks are counted.

## Scripted pad (`input/port_pad.gd`)

`port_pad.gd` replays a pad schedule, one state per host poll. Its format is the unanchored subset of the PAD_SCRIPT
v2 schedules the PS3 recomp ports use:
- tokens `AT:VALUE[/DURATION]`, where `#` starts a comment;
- a hex `VALUE` is a button mask, held for 40 polls unless a duration is given. A press of a button that's still
  held waits for the release;
- 4 or 6 numbers are the sticks, plus optionally the L2 and R2 triggers, held for the duration (default 1 s). The
  newest stick event wins.

`parse(text)` refuses anything else. `poll(seconds)` returns `{mask, axes, analog}`. `test/check_pad.gd` checks the
rules, and `fidelity/pad/` compares it with a port's own C player. It moved from rc-godot `native/port_pad.gd`
(tooling 015750d) under MIT.

**Origin:** rc-godot `tooling/viewer.gd` and `tests/check_framing.gd` (015750d), and kz2-godot `yard.gd` (a9a053e,
the same in rc-godot), moved under MIT. The changes: `use_command_line`, the relative
`demo_yard.gd` preload, and addon paths. rc-godot's startup-handoff check stays in rc-godot.
