# pack/inputs

A generic supplied-input checker. It checks a folder the user points it at against a manifest of expected file
names, sizes and SHA-256 hashes, before a local build reads anything from that folder. The checker knows nothing
about any title: the manifest is the per-title part, and each port supplies its own. Python standard library only.

## Use

```sh
python3 pack/inputs/check.py check MANIFEST.json FOLDER [--json report.json] [--ignore-case] [--strict]
python3 pack/inputs/check.py make FOLDER [--out MANIFEST.json] [--title NAME] [--allow-encrypted]
```

The manifest is JSON:

```json
{
  "title": "shown in the report",
  "files": [
    {"path": "DATA/archive.bin", "size": 1048576, "sha256": "<64 lowercase hex digits>"},
    {"path": "extras/readme.txt", "size": 120, "sha256": "<...>", "optional": true}
  ]
}
```

- **Identity (optional):** `"identity": {"path": "PS3_GAME/PARAM.SFO", "TITLE_ID": "...", "APP_VER": "..."}` is checked before anything is hashed. The wrong game or version fails at once, and the report says what was found (`APP_VER 01.00, expected 01.29`). `sfo.py` reads the file; PARAM.SFO is never encrypted.
- **Paths** are relative to FOLDER, use forward slashes, and may not contain `.` or `..` parts. They must differ even when case is ignored.
- **`check` exit codes:**
  - 0: every required file is present and matches;
  - 1: a required file is missing, a file is the wrong size or has the wrong hash, or (with `--strict`) the folder holds files the manifest doesn't list;
  - 2: a bad manifest or folder.
- **Optional files:** a missing optional file is only a note, but one that's present must match.
- **`--ignore-case`** matches each path part case-insensitively, for copies made on case-folding file systems. The report says which name it found.
- **Order of checks:** sizes are compared before hashing, so a wrong file fails without reading it whole.
- **Links** are followed, and the report marks files reached through one.
- **`make`** lists every regular file under FOLDER with its size and hash. A maintainer uses it to start a title's manifest from their own copy, then trims it and marks the optional files.
- **Encrypted containers:** route B builds take the player's already-decrypted files.
  - In `check`, a file that doesn't match its entry is sniffed. If it starts with an encrypted SELF/SPRX (`SCE`), EDAT/SDAT (`NPD`) or `PKG` header, its status is `encrypted`, and the report says what to supply instead.
  - A file that matches its entry passes, whatever its header.
  - `make` refuses a folder holding such containers, unless you pass `--allow-encrypted` for a file the port really reads as it is.

## sfo.py: a title's identity

```sh
python3 pack/inputs/sfo.py PS3_GAME/PARAM.SFO            # KEY=value lines
python3 pack/inputs/sfo.py PS3_GAME/PARAM.SFO --key APP_VER
python3 pack/inputs/sfo.py PS3_GAME/PARAM.SFO --json
```

Reads every entry: text (formats 0x0004 and 0x0204) and integers (0x0404). Each offset is bounds-checked, a malformed
or repeated entry is an error, and files over 1 MiB are refused. `sfo.build({...})` writes a synthetic table for
tests. **Origin:** the parsing half of rc-godot's `media.py` (5832fca), under MIT; its title-specific digest half
stays in rc-godot, since `check.py` already covers it.

## Limits

- **Integrity only.** It checks that the files are the expected ones. It reads only the first four bytes to recognise a container header. It doesn't decrypt or change anything, and it holds no keys.
- **Manifests aren't in this repo.** They describe a player's own files, so keep real ones with the port that uses them. The tests use generated files only.

## Tests

```sh
python3 -m unittest discover -s pack/inputs
```
