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
| `inputs` | `input:PATH`: one of the player's files or folders. If PATH's first part is a role given with `--input ROLE=DIR`, the rest is under DIR (`input:disc` alone is DIR itself); otherwise PATH is under `--inputs`. `step:ID/PATH`: an earlier step's output, one it declares or a path inside a declared folder (a name it never declares is refused). A cycle, a forward reference, `..` or an absolute path is refused. An input may be a link (the player's choice); a link inside an input folder, to a file or a folder, is refused, never skipped, so nothing reached through it can change unseen (link the folder itself as a top-level input instead). A tool's folder is held to the same rule (copy the files into the tool folder, or declare the linked folder as an input of the step instead) |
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
  - a blocked step stops everything before anything runs. Every input, tool file and tool of every selected step
    is checked first, so a missing one stops a clean build just as it stops a repeated one, even when the tool
    would ignore it. The only input allowed to be missing then is one an earlier step in the same run makes; it
    is checked again after that step and before the step that uses it, which then stops with
    `step ID not run: missing input NAME (step:...)`;
  - `--only ID` runs a step and what it needs;
  - `--force` reruns everything selected.
- **A link inside a step's own folder** (an earlier derive skipped linked folders, so an old `WORK/ID` may hold one)
  blocks that step in `plan` and `run`, and the steps that use it, with the advice to `run --force`. A forced run
  replaces the step's outputs: the old folder is removed without following links (the link itself goes, never what
  it points to). A step that writes a link among its new files fails and keeps nothing.
- **A step writes into a fresh folder,** which replaces `WORK/ID` only when the tool exited 0 and left every output.
  A failed or interrupted run leaves the previous result, never a partial one, and stops the steps after it. The
  staging folder is new for every run (`WORK/.ID.running-*`, `WORK/.ID.adopting-*`): an earlier run's leftovers,
  or anything else of that name, are never cleared or reused.
- **Publishing keeps the last good result.** The previous `WORK/ID` is renamed to `WORK/.ID.previous`, the staged
  folder to `WORK/ID`, and only then is the previous one removed. If a rename fails, the previous folder goes back
  at once. If the process dies between the two renames, the next `plan`, `run` or `adopt` first restores
  `WORK/.ID.previous` (or removes it, when the new result was already in place) and says so. A `.ID.previous`
  that is not the runner's own stops the command. `adopt --move` links the files into its staging folder (copies
  them across filesystems) and removes the originals only after the result is published, so a failure keeps them.
- **Only the runner's own folders are replaced.** `run` and `adopt` replace `WORK/ID` only when it is absent, empty,
  or a step folder this runner wrote for `ID`: its `.port-derived` marker and a `.derive.json` naming the step. A
  folder without them (your notes, another tool's output, a broken record) stops the command before any tool runs
  or any file is copied or moved, and nothing in it is touched. The work folder may not overlap `--inputs` or an
  input role (either inside the other), the repository may not sit inside it, and `adopt --from` may not overlap the
  step's folder.
- **An unchanged output keeps its time.** When a rerun step writes a file identical to the one it replaces, the new
  file gets the old one's times, so a build tool that compares times (Ninja, Make) recompiles only what changed: a
  relift that changes one chunk recompiles one chunk. The old file must still match its record; a file edited by
  hand keeps nothing, so no build trusts an object made from the edit. The run prints how many outputs were
  unchanged, and the record keeps the count (`unchanged`). This only helps when the tool writes stable files: a
  lift needs the lifter's `--chunks N`, whose cuts depend only on the function list.
- **The record, `WORK/ID/.derive.json`, holds:**
  - the version and argv;
  - the sha256 of each input (a folder hashes its sorted file list and contents) and of each tool file;
  - each input's reference and, for a file, the name the tool is given. A converter may name its result after its
    source (a scene called after its file), so a renamed copy with the same bytes reruns the step. A folder's own name
    is left out, so a role folder can move or be reached through a link without a rebuild; the names inside it are
    in its hash. A record written before these names were kept reruns its step once, unless `adopt` made it: then,
    while its inputs, tools and outputs still match, `plan` says so and the next `run` writes the names into the
    record without rerunning the step, so an adopted output is kept;
  - the sha256 of every output file, and how many came out unchanged;
  - the run time.

  `plan` compares against it. An output edited by hand also reruns the step.
- **`adopt --step ID --from DIR [--move]`** takes outputs that already exist, such as a lift made earlier by the
  same tool, as the step's result without running it. They are copied (or moved) into `WORK/ID` and recorded
  against the current inputs and tool files, with `"adopted": {"from": ...}`. That is your word that they match.
  `plan` then reports the step up to date until something changes. Use it to avoid redoing an expensive step whose
  result you already have.
- **`guard`** fails when a tree holds a folder marked `.port-derived`, or any file whose sha256 matches a recorded
  output, even renamed. `--work` must hold at least one step record with outputs, or there is nothing to compare
  against; `guard --marker-only` checks for marked folders alone, and its result line says so.
- **Both scans read what they are given, or refuse** (exit 2). A tree may be a folder or a single file. A tree,
  `--work` or `--path` that does not exist, a folder that cannot be read and a scan that finds no files are refused,
  never passed. The result line counts what was read: `derive guard: PASS (0 derived files; 12 files checked against
  5 outputs from 3 step records)`, `derive leaks: PASS (0 of 12 files hold a private path)`.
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
- an unmarked `WORK/ID` (no marker, a marker alone, another step's record, a broken record, a file) stops `run`,
  `adopt` and `adopt --move` before any tool runs, and its sentinel file survives; a matching record is replaced;
- staging folders are new for every run: planted `.ID.running`, `.ID.adopting` and look-alike folders survive a
  run, an adoption and a failed run, and a failed run leaves no staging folder of its own;
- an `OSError` injected before and after each of the two publishing renames, as a plain failure and as a crash
  that stops every later rename and removal: the old or the new result always survives, a plain failure puts it
  back at once, and a restart recovers it and then rebuilds; a foreign `.ID.previous` is refused and kept;
- `adopt --move` with the same faults, with and without an earlier result: until the result is published the
  original files stay where they were, and they are removed once it is;
- a work folder inside the inputs, inputs or a role inside the work folder, a repository inside it, and
  `adopt --from` the step's folder, its parent or a folder inside it are refused, and the step's result survives;
- a missing output fails, and a missing input blocks every step;
- an engineering review's preflight cases: a missing input the tool ignores stops a cold and a warm build alike
  (nothing runs, nothing is recorded), a missing tool file or an unbound tool behind a step that runs first stops
  the build before that step (no `KeyError`), an upstream name a step never declares is refused, and a path inside
  a declared folder that the producer did not write stops the consumer after the producer runs, then blocks the
  next plan;
- `--only` selects a step and what it needs;
- the hash cache reads nothing unchanged on a second plan, reads only the changed file after an edit, and `--rehash` reads everything;
- roles (a linked folder and a file, given separately or as a map) replace `--inputs`; a missing role blocks its step; malformed or repeated roles are refused;
- links: a linked folder or file inside an input folder or a tool's folder is refused, each with its own advice; an input that is itself a link is followed; a linked folder left in a step's own folder blocks the step and the steps that use it until `run --force` replaces it, and a sentinel behind the link survives; a step that writes a link keeps nothing and leaves no staging folder;
- named tools: a missing tool blocks with a hint; the path and `PORT_TOOL_<NAME>` reach the step; `--tool-map` works; `.git` changes are ignored; a changed tool reruns the step;
- `adopt` records existing outputs without running the step (copied, not moved), and the step reruns once its input changes; a missing folder, missing outputs or an unknown step are refused;
- a record without input names (as 0.2.0 wrote it) reruns its step once; one that `adopt` made keeps its output, and `run` only writes the names into it (`plan` writes nothing);
- fourteen bad declarations are refused;
- `guard` catches a renamed derived file and a copied step folder.
- both scans, on a release folder holding a derived copy and a log with the work folder: the folder fails, each
  offending file given alone fails, and a misspelled folder is refused; a missing or record-less `--work` is refused
  unless `--marker-only` is asked for (which still catches a marked folder); an empty tree, a missing `--work` or
  `--path` for `leaks`, and an unreadable subfolder are refused.
- `leaks` passes a clean project and skips derive's records; it catches the work folder, a `--path` folder in UTF-16
  and the work folder with backslashes in a library, and the home folder in a crash note read in 7-byte blocks, and
  never prints the path.
