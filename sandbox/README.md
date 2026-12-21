# sandbox: run port tools without network or write access to the checkout

`private.sh` runs a command in a bubblewrap namespace. Use it for anything that reads the player's game files or
writes converted output: readers, bakes, headless Godot checks and captures.

```sh
sandbox/private.sh [--project DIR] [--mount /viewer] [--section NAME] [--ref SRC:/reference/DEST]...
                   [--ref-try SRC:/reference/DEST]... [--env NAME]... [--pythonpath PATHS] -- COMMAND [ARGS...]
```

**Inside the namespace:**
- **Network:** none (loopback only).
- **Environment:** cleared, with `HOME=/tmp` and the synthetic user `player`. Only `PATH`, `PORT_MESA`,
  `PORT_VULKAN_ICD`, `LP_NUM_THREADS` and each `--env NAME` pass through.
- **The checkout** (`--project`, default the current folder) is read-only at `--mount` (default `/viewer`), and
  the command starts there.
- **`.git` is masked:** an empty tmpfs over a `.git` folder, or an empty file over the `.git` file of a linked
  worktree. The command can't read the repository or reach the main checkout through it.
- **Writable output:** `local/` is the only writable folder. With `--section NAME`, only `local/NAME` is writable,
  seen as `local/`.
- **References:** `--ref` binds the player's game files or a reference checkout read-only under `/reference/`.
  `--ref-try` skips a missing source.

**local/ and an external store.** Game-derived files may live on a NAS share instead of the local disk:
- `local/` itself must be a real folder, never a link.
- Its items may be top-level links into one store folder, each named after its target.
- `PORT_LOCAL_STORE` names the store. Without it, the store is the single folder the absolute links point into, and
  links into two folders are refused.
- The store must be mounted. It's seen at its real path: writable when all of `local/` is the output, read-only when
  a section is.
- A section that is a link must point at the same name directly inside the store.

**A port wraps it** with its own reference binds, for example:

```sh
exec path/to/loom/sandbox/private.sh --pythonpath /viewer/tools \
  --ref "$GAME/PS3_GAME/USRDIR/EBOOT.ELF:/reference/title.elf" "$@"
```

**Exit 2** when a rule is broken. Otherwise the command's own status is returned.

**Test:** `sandbox/test/run_test.sh` (the flake's `sandbox` check, which also runs inside the Nix builder), 30
checks:
- isolation, the options, and both `.git` masks;
- a linked `local/`, writing through the store, two stores, `PORT_LOCAL_STORE`, an unmounted store;
- sections and section links;
- reference binds and their refusals.

**Origin:** kz2-godot `private.sh` (a9a053e) with kz2-godot's external-store rule, and
rc-godot's linked-worktree `.git` mask (tooling 015750d), moved under MIT. KZ2's section names and reference files
became options.
