# pack/store: verified generations of build outputs

A local build keeps what it converts from the player's files in **generations**. Each one lives in an immutable
folder named by the SHA-256 of its manifest. `selected.json` names the current generation and the one before it, so a
bad build can be rolled back and a crash never leaves the game without a usable set.

- **`store.py`:**
  - `digest` (hex SHA-256);
  - `canonical` (sorted compact JSON with NaN refused, so equal values give equal bytes);
  - `key` (checks a 64-digit identity);
  - `atomic` (a synced temporary file renamed into place).
- **`generation.py`:**
  - **`publish(store, stage, provenance, required, engine, check)`** inventories `stage/runtime`, writes the
    manifest and verifies it, runs the port's own `check(runtime)` (for example a Godot smoke load), verifies again,
    then moves the stage in and selects it. A generation with the same identity that is already there is reused
    untouched when it verifies. When it doesn't (a damaged output or manifest), it moves to
    `store/quarantine/<identity>.<n>` and the verified stage takes its place, so rebuilding repairs a damaged
    generation even when it is the only one. A crash between those two moves leaves the stage in place and the
    identity without a folder; the next publish of the same outputs completes the repair.
  - **`select`** verifies a generation and makes it current, keeping the old one as previous.
  - **`selected(store, required, engine, slot="current")`** returns the runtime folder and manifest.
  - **`verify`** checks:
    - the manifest's checksum, schema 1, completeness, engine, revision, settings and inputs;
    - the dependency lock;
    - every output's size and SHA-256 (links and empty files are refused).
- **Provenance** must hold `revision` (the 40-digit commit), `inputs` (name → SHA-256), non-empty `settings` and
  `lock` (`dependency_lock()`).
- **Lock file:** a port sets `generation.LOCK_FILE` to its own `nix/flake.lock`, or sets `PORT_LOCK_FILE`. The
  default is this repository's. A generation built under another lock is refused until it is rebuilt.

**Test:** `python3 -m unittest discover -s pack/store` (in the `tests` flake check). It covers:
- repeat and restore;
- an interruption before the selection and a process exit on either side of the pointer rename;
- damaged outputs and manifests;
- a lock change and the lock setting;
- a failed runtime check;
- a damaged rollback;
- the repair of a damaged first generation (output or manifest), an interruption during the repair, and the reuse
  of a healthy generation without touching it.

**Origin:** kz2-godot `tools/generation.py` and the generic helpers of `tools/fixture_store.py` (a9a053e), moved
under MIT. The lock file became a setting, and the KZ2 campaign and fixture parts stayed behind.
