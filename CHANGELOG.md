# Changelog

All notable changes to Loom. Each public release is one commit holding a reviewed tree; from 0.2.0 that commit sits
on top of the previous release. Both are checked with [`ci/export`](ci/export).

Rows that fix a finding of the engineering review of 0.1.0 (public commit `6239108`, 16 findings reproduced with
synthetic data) carry its stable ID, `loom-6239108/F1` to `loom-6239108/F16`. [`docs/changes.json`](docs/changes.json)
lists each ID with the paths it touched, the test that covers it, its must-fail control, its status and what remains.

The short commit IDs and PR numbers in brackets are from Loom's development history. The public repository holds one
commit per release, so they don't resolve there; they are kept to trace each change.

## 0.2.0 - 2026-12-21

Fixes for 14 of the review's 16 findings, edge-by-edge lift coverage, exact fatal-line reading in import_status, a
pk_lzma truncation fix, the online-play guide, and checks for one-commit exports.

### What a port will notice

- **derive** refuses a step folder it did not write (a non-empty `WORK/ID` without its own marker and record) and a
  work folder that overlaps the inputs, and checks every input, tool file and tool before the first step runs: a
  missing file stops a cold build as well as a warm one.
- **derive guard and leaks** refuse a missing root, a missing `--work` and a scan that reads no files (exit 2), and
  guard needs step records unless `--marker-only` is given.
- **lift_coverage**: the exit code, the last line and the JSON's `gate.failures` always agree, and `--audit-log` needs
  all three totals; an empty or cut-off audit log fails.
- **job_status**: gate results record the build and the record set they came from. Results written by an older
  devjobs are `unbound` and must be rerun before a job counts as gated.
- **repro** fails an empty selection or a missing required output, and more than one `--include` needs `--require`
  (or `--allow-empty`).
- **The toolchain probe** exits 1 unless it verified godot-cpp's revision (a git checkout's HEAD, or the install
  stamp with the pinned archive hash).
- **pack/gltf** embeds Spindle's per-instance colours in the GLB and refuses an export whose colour file is missing
  or short.
- **lift_coverage edges**: each direct branch is classified by the functions that emitted its label. New counts
  (`unresolved`, `mid intra unverified`, `labels shared`, the jump-table counts, and `gap label cross:missing`,
  `gap label unresolved`, `gap label intra unverified`) appear in the JSON and the console line. A baseline that
  bounds `mid cross:missing` now also bounds `unresolved` and `jump-table cases unlabelled` at 0 unless it names
  them, so rerun the port's lift gate on its real lift after re-pinning.
- **import_status --fatal** reads only the fatal line's typed field (`NID 0x...` or `syscall N`, or the older
  one-field forms) and now marks syscall rows. A line with several values or none prints `FIRST FATAL unparsed` and
  marks nothing; the JSON's `fatal` object gains `syscalls` and `unparsed`.
- **pk_lzma** decodes known-size streams that stop at their compressed length without an end marker, which it
  refused as truncated before.

### Changes

- `loom-6239108/F1` derive: replace only the runner's own step folders; unique staging per run (1a74ed8)
- `loom-6239108/F2` derive: publishing keeps the last good result; restart recovers an interrupted publish (157e3dd)
- `loom-6239108/F3` derive: check every input, tool file and tool before any step runs (c973530)
- `loom-6239108/F4` derive: guard and leaks read what they are given, or refuse (7272127)
- `loom-6239108/F5` pack/gltf: embed Spindle's per-instance colours; the launcher refuses incomplete ones (e64b402)
- `loom-6239108/F6` jobprof: forward the test decrementer source through the counting io (5e5bfec)
- `loom-6239108/F7` lift_coverage: a failed audit never shows green (670275a)
- `loom-6239108/F8` job_status: count a gate only when its plain run and controls are one run (e74eb80)
- `loom-6239108/F11` fidelity: compare the exact changed fraction and mean against the limits (81880b3)
- `loom-6239108/F12` repro: an empty selection or a missing required output fails (218c845)
- `loom-6239108/F13` capture/bench_report: --require-focus needs a valid focus count (065778b)
- `loom-6239108/F14` pack/store: a rebuild repairs a damaged generation (e07367d)
- `loom-6239108/F15` localbuild/toolchain: the probe reports godot-cpp's revision only when it verified it
  (7ff0eb5)
- `loom-6239108/F16` port_kit lzma test: a driver without its status line fails with its exit code and stderr
  (cf8b14f)
- docs: online play goes through open-net's Godot add-on (0a855c3)
- ci/export: the export tree check, this changelog and the change index
- lift_coverage: classify each edge by the functions that emitted its label, so a label shared by overlapping
  functions no longer counts as a missing entry (PR #63)
- import_status: mark only the import or syscall a fatal line names in its typed field (PR #65)
- pk_lzma: a known-size stream without an end marker is not truncated (PR #66)
- ci/export: `verify_export --parent` checks an export whose one parent is the previous public release (PR #67)

### Not yet addressed

- `loom-6239108/F9` derive: a source rename can leave stale scene metadata (the cache key has no file names). Rebuild
  name-sensitive steps with `--force` after a rename.
- `loom-6239108/F10` derive: a linked subdirectory inside an input folder is left out of the folder hash.

## 0.1.0 - 2026-12-21

The first public release: one commit, exported from the development history. Tools for native Godot ports of
console games built on the player's machine from the player's own files: the pinned PPU and SPU lifters with their
reports and count gates, the derive build planner, the reproducible-build check, the generation store, the glTF
packer, the headless capture and fidelity tools, the toolchain without Nix, port_kit (the Godot add-on and its
native layer), and the Weft sample port.
