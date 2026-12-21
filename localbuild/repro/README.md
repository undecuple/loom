# localbuild/repro: the reproducible-build check

Two builds from the same dump must give byte-identical output. Then a player's build can be compared with a
known-good one, and a bug can't hide in a build difference.

    python3 localbuild/repro/repro.py twice --a DIR --b DIR [FILTERS] [--json FILE] -- BUILD COMMAND with {work}
    python3 localbuild/repro/repro.py compare A B [FILTERS] [--json FILE]
    python3 localbuild/repro/repro.py fingerprint DIR [FILTERS] [--out FILE]
    FILTERS: [--include GLOB] [--ignore GLOB] [--require GLOB] [--allow-empty]

| Command | What |
|---|---|
| `twice` | Runs the port's build command once per folder (`{work}` is replaced by the folder), then compares them. Give the two folders different names and depths, so a path that leaks into the output shows up |
| `compare` | Two build folders, or a folder and a fingerprint, file by file. A differing lift source names the functions that differ (through [`lift/diff`](../../lift/diff)); a differing binary gets its first differing byte and whether it holds its own build folder's path |
| `fingerprint` | The SHA-256 and size of every compared file, to compare a build with later (`loom.repro-fingerprint/1`) |

`--include` limits the comparison to matching paths and `--ignore` leaves paths out: the build system's own files
(CMake caches, Ninja logs, object paths) and caches keyed by absolute paths. Globs use `/`, and `**` spans folders.
`--require` names an output that must exist: each one must match a compared path on both sides (and in the folder
`fingerprint` reads). With more than one `--include`, at least one `--require` is needed (exit 2 otherwise), so a
mistyped pattern or an output missing from both builds can't hide behind the other patterns: a build that makes its
level but not its library on either side passes a plain comparison, and fails `--require 'project/bin/*.so'`.

A selection of no files fails: two empty folders, a `twice` whose builds make only their folders, or a mistyped
`--include` (`*.gbl` for `*.glb`) prove nothing. `--allow-empty` accepts it where that is intended. `fingerprint`
writes nothing when its selection is empty or a required output is missing.

The folder roots are never printed; the output names files inside them only. The last line is `REPRO SAME <n> files`
or `REPRO DIFFERS <k> of <n>`, `REPRO MISSING <k> of <n> required outputs` (each listed above it) or `REPRO EMPTY`
(exit 0 for the first, 1 for the others; 2 on bad usage). `--json` writes `loom.repro-result/2`: `pass`, `files`,
`missing` and `differences`.

**A fingerprint is never committed.** Its hashes come from the player's game, so it defaults to
`local/repro-fingerprint.json`, and a path git tracks, or one inside a work tree that git doesn't ignore, is refused.

## Paths in the library

The first run of this check found the player's build folder inside the library: a `__FILE__` string from a godot-cpp
source generated in the build folder. Its length then shifted everything after it, so two builds in different folders
differed in thousands of bytes. [`localbuild/gdext`](../gdext) now rewrites the build folder, the port's source, the
lift and godot-cpp to fixed names (`-ffile-prefix-map`), so the library holds none of the player's paths.

## Checks

- `python3 -m unittest discover -s localbuild/repro`: a fake build that is deterministic, leaks its folder, or stamps
  a value per run; differing lift functions, extra files, fingerprints, and the git refusal; empty folders, builds
  that make nothing, a mistyped `--include`, several includes without `--require`, a library missing on both sides
  (folders and fingerprints) and an empty fingerprint.
- The flake's `repro` check ([`test/weft_twice.sh`](test/weft_twice.sh)): [Weft](../../samples/weft) built twice from
  one synthetic disc. `derived/` and `project/` must be byte-identical, and the level and the installed library must
exist; derive's own records are left out: its cache
  (`derived/.derive-hashes.json`) is keyed by absolute paths, and each step's `.derive.json` holds when it ran and for
  how long. With gdext's path maps removed it fails with "a path leak".
