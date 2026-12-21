# localbuild/derive: derived-data steps on the player's own files

A port's local build turns the player's own game files into what the Godot project needs: the lifted code, the
engine's type schema, converted scenes. Each title declares those steps; this runner runs them in order, rebuilds
only what changed, and keeps everything it writes private.

- **The title's tools stay in the title's repository.** This runner is game-agnostic. It knows steps, inputs,
  outputs and hashes, never formats.
- **Inputs are the player's files** (checked first by `pack/inputs`), or earlier steps' outputs.
- **Programs come from the build,** fetched at a pinned version (Spindle, Blender, a lifter). Steps name them, and
  the build passes their paths with `--tool`.
- **Outputs are derived from the game.** They are never shipped, committed or uploaded. Each step folder carries a
  `.port-derived` marker, and `derive.py guard` fails on any tree that holds a derived file.

## steps.json (in the title's repository)

```json
{"schema": "port-derive/1",
 "steps": [
   {"id": "rtti", "version": "rtti_dump 1",
    "cmd": ["python3", "tools/rtti_dump.py", "{in:eboot}", "{out}/rtti.json"],
    "tool_files": ["tools/rtti_dump.py"],
    "inputs": {"eboot": "input:game/USRDIR/EBOOT.ELF"},
    "outputs": ["rtti.json"]},
   {"id": "levels", "version": "1", "tools": ["blender", "spindle"],
    "cmd": ["{tool:blender}", "-b", "--factory-startup", "-P", "tools/convert_levels.py", "--",
            "{in:rtti}", "{in:disc}", "{out}/scenes"],
    "tool_files": ["tools/convert_levels.py"],
    "inputs": {"rtti": "step:rtti/rtti.json", "disc": "input:disc/data_ps3.psarc"},
    "outputs": ["scenes"]}]}
```

| Key | Meaning |
|---|---|
| `id` | Lowercase id; also the step's folder under `--work` |
| `version` | The tool's version string. A change reruns the step |
| `cmd` | argv, never a shell line. `{in:NAME}` is an input's absolute path, `{tool:NAME}` a named tool's real path, `{out}` the step's output folder, `{repo}` the title repository. The tool runs in the repository, with `PORT_DERIVE_STEP`, `PORT_DERIVE_OUT` and `PORT_TOOL_<NAME>` (one per named tool) set |
| `tool_files` | The title's files the tool depends on (scripts, pins, patch lists). Their hashes are recorded, so editing one reruns the step |
| `tools` | Names of programs the build provides (`--tool NAME=PATH`). Each one's content hash is recorded (a folder skips `.git`, `__pycache__` and `*.pyc`), so a new pin reruns the step; a missing one blocks it |
| `inputs` | `input:PATH`: one of the player's files or folders. If PATH's first part is a role given with `--input ROLE=DIR`, the rest is under DIR (`input:disc` alone is DIR itself); otherwise PATH is under `--inputs`. `step:ID/PATH`: an earlier step's output. A cycle, a forward reference, `..` or an absolute path is refused. An input may be a link (the player's choice); links inside an input folder are refused |
| `outputs` | Files or folders the tool must leave in `{out}` |
| `timeout` | Optional, in seconds |

## Use

```sh
D=localbuild/derive/derive.py
IN="--input game=$HOME/games/kz3/game --input disc=/media/disc/PS3_GAME/USRDIR"   # or --input-map roles.json, or --inputs DIR
TOOLS="--tool blender=$PWD/local/tools/blender/blender --tool spindle=$PWD/local/tools/spindle"   # or --tool-map tools.json
python3 $D plan  --steps ../kz3-godot/steps.json $IN $TOOLS --work local/derived
python3 $D run   --steps ../kz3-godot/steps.json $IN $TOOLS --work local/derived [--only levels] [--force]
python3 $D adopt --steps ../kz3-godot/steps.json $IN $TOOLS --work local/derived --step lift --from /path/to/existing
python3 $D guard --work local/derived out/bundle      # before anything is packed or shared
python3 $D leaks --work local/derived --path ~/game out/project   # the built project holds none of your folder paths
```

- **Inputs:** `--inputs DIR` (one folder), `--input ROLE=PATH` (repeatable), `--input-map FILE` (a JSON object
  ROLE → PATH), or a mix; a role wins over a folder of the same name under `--inputs`. Roles let a driver point at
  the player's disc and game folders where they are, without building a folder of links.
- **Tools:** `--tool NAME=PATH` (repeatable) or `--tool-map FILE`. Fetching the pinned versions is the build's job;
  derive only runs them and records their hashes.
- **Hash cache:** hashes are cached in `WORK/.derive-hashes.json`, keyed by real path, size, inode, mtime and
  ctime. An unchanged multi-gigabyte archive is hashed once, not on every `plan`. A file changed in the last two
  seconds is hashed but not cached, and `--rehash` ignores the cache.

- **`plan` is the dry run.** For each step it lists `ok`, `run` or `blocked`, with the reason: never run, which
  input, tool file, version or command changed, which earlier step runs first, or a missing input. It runs
  nothing.
- **`run`:**
  - runs the `run` steps in order. A step that uses a rerun step reruns too;
  - a blocked step stops everything before anything runs;
  - `--only ID` runs a step and what it needs;
  - `--force` reruns everything selected.
- **A step writes into a fresh folder,** which replaces `WORK/ID` only when the tool exited 0 and left every output.
  A failed or interrupted run leaves the previous result, never a partial one, and stops the steps after it.
- **An unchanged output keeps its time.** When a rerun step writes a file identical to the one it replaces, the new
  file gets the old one's times, so a build tool that compares times (Ninja, Make) recompiles only what changed: a
  relift that changes one chunk recompiles one chunk. The old file must still match its record; a file edited by
  hand keeps nothing, so no build trusts an object made from the edit. The run prints how many outputs were
  unchanged, and the record keeps the count (`unchanged`). This only helps when the tool writes stable files: a
  lift needs the lifter's `--chunks N`, whose cuts depend only on the function list.
- **The record, `WORK/ID/.derive.json`, holds:**
  - the version and argv;
  - the sha256 of each input (a folder hashes its sorted file list and contents) and of each tool file;
  - the sha256 of every output file, and how many came out unchanged;
  - the run time.

  `plan` compares against it. An output edited by hand also reruns the step.
- **`adopt --step ID --from DIR [--move]`** takes outputs that already exist, such as a lift made earlier by the
  same tool, as the step's result without running it. They are copied (or moved) into `WORK/ID` and recorded
  against the current inputs and tool files, with `"adopted": {"from": ...}`. That is your word that they match.
  `plan` then reports the step up to date until something changes. Use it to avoid redoing an expensive step whose
  result you already have.
- **`guard`** fails when a tree holds a folder marked `.port-derived`, or any file whose sha256 matches a recorded
  output, even renamed.
- **`leaks --work DIR [--path PATH ...] TREE ...`** fails when a file in a tree holds one of the player's own folder
  paths: the work folder, the home folder, or any `--path` (give the game folder). Run it on the built project and
  library, and on anything else before it is shared (a bundle, a crash report). Each folder is looked for as given and
  resolved, with either slash, in UTF-8 and UTF-16. The report names the file inside its tree and which folder it
  holds, never the path itself, so it can be shared. derive's own records, which name the folders on purpose, are
  skipped. Its first runs on Weft found two leaks, both fixed: a godot-cpp `__FILE__` string from the build folder
  (now mapped away by [`gdext`](../gdext)), and `nix develop`'s `-rpath $out/lib`, which put the player's checkout in
  the library's RUNPATH (the Loom shell now sets `NIX_NO_SELF_RPATH`).

## Test

```sh
python3 -W error::ResourceWarning -m unittest discover -s localbuild/derive    # also in nix flake check (tests)
```

The tests use synthetic files and a synthetic tool. They check:
- the plan runs nothing, then the run builds in dependency order;
- only what changed is rebuilt: an input folder, a tool file, a version, the main input;
- an edited output reruns its step;
- a rerun keeps the times of unchanged outputs and not of the changed one, and a hand-edited old output keeps nothing;
- a failing step keeps nothing and stops the steps after it;
- a missing output fails, and a missing input blocks every step;
- `--only` selects a step and what it needs;
- the hash cache reads nothing unchanged on a second plan, reads only the changed file after an edit, and `--rehash` reads everything;
- roles (a linked folder and a file, given separately or as a map) replace `--inputs`; a missing role blocks its step; malformed or repeated roles are refused;
- named tools: a missing tool blocks with a hint; the path and `PORT_TOOL_<NAME>` reach the step; `--tool-map` works; `.git` changes are ignored; a changed tool reruns the step;
- `adopt` records existing outputs without running the step (copied, not moved), and the step reruns once its input changes; a missing folder, missing outputs or an unknown step are refused;
- fourteen bad declarations are refused;
- `guard` catches a renamed derived file and a copied step folder.
- `leaks` passes a clean project and skips derive's records; it catches the work folder, a `--path` folder in UTF-16
  and the work folder with backslashes in a library, and the home folder in a crash note read in 7-byte blocks, and
  never prints the path.
