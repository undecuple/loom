# ci/titles: lift tools on the titles' real inputs, counts only

The lift tools' own tests use synthetic inputs. `check_titles.py` also runs the tools on each title's real inputs,
which only a machine holding the player's game files has, and compares the counts between two Loom checkouts. Use
it to show that a change to carve, job status, the lift report or the import list keeps every title's results, or
changes them as intended.

```sh
python3 -I ci/titles/check_titles.py run --config CONFIG --out OUT_MAIN --loom MAIN_CHECKOUT
python3 -I ci/titles/check_titles.py run --config CONFIG --out OUT_BRANCH --loom BRANCH_CHECKOUT
python3 -I ci/titles/check_titles.py compare OUT_MAIN/results.json OUT_BRANCH/results.json
```

`compare` prints one line per title and step (`same`, or what changed: exit codes, counts, "carved bytes changed"),
then `TITLES SAME` (exit 0) or `TITLES DIFFER in N steps` (exit 1). Those lines are safe to post on a pull request.

## Config (`loom.title-check/1`)
Each title names its inputs; every section is optional, and a step without its inputs is skipped.

```json
{"schema": "loom.title-check/1", "titles": {"demo": {
  "elf": "/data/demo/EBOOT.ELF",
  "spu": {"layout": "/data/demo/spu-layout.json", "manifest": "/data/demo/jobs-manifest.json",
          "allow": "/data/demo/jobs-allow.json"},
  "lift": {"functions": "...", "recomp_dir": "...", "code_end": "0x...", "toc": "0x...", "baseline": "..."},
  "imports": {"registry": "/data/demo/import-registry.json"}}}}
```

| Step | Runs | Counts kept |
|---|---|---|
| carve | `lift/spu/spu_carve.py carve` | images per kind, constant blobs; a digest of the carved bytes |
| jobs | `lift/spu/job_status.py --require-all`, with an empty manifest when none is given, and `--allow` with `spu.allow` (the title's allowed stopgaps) | its counts |
| lift | `lift/ppu/lift_coverage.py --json`, gated when a baseline is given | its counts and gate failures |
| imports | `lift/imports/elf_imports.py`, then `import_status.py` when a registry is given | modules, imports and its counts |

## Rules
- **The output is derived from the game.** The config and the output folder must not be paths git would commit (a
  tracked or unignored path is refused). Keep both, and everything the steps write, on the storage that already holds
  the game files.
- **Only counts leave.** The printed lines and `results.json` hold exit codes, counts and the digest. The digest is
  only compared, never printed. Post only `compare`'s lines.

## Test
`python3 -m unittest discover -s ci/titles` (also in the flake's `tests`) runs every step on synthetic titles:
- the SPU executable from `lift/spu/synth.py`, and the import table ELF from `lift/imports`' tests;
- a stand-in lift report, through `--loom`.

Planted faults: one changed byte inside a job image, and one function fewer in the lift. The refusals are covered
too: an output inside a git tree, a folder that isn't empty, an unknown title, and a config passed to `compare`.
