# pack/psarc: PlayStation archive reader

Lists, reads and extracts the entries of a `.psarc` (version 1.x, zlib or LZMA blocks) from the player's own files,
without Blender. It uses the Python standard library only, and streams one block at a time, so memory stays small
whatever the archive's size.

```sh
python3 pack/psarc/psarc.py info    data_ps3.psarc [--json]     # version, compression, counts, name-hash check
python3 pack/psarc/psarc.py list    data_ps3.psarc [--json]
python3 pack/psarc/psarc.py cat     data_ps3.psarc levels/a.core > a.core
python3 pack/psarc/psarc.py extract data_ps3.psarc OUT [--only 'levels/*'] [--sha256 sums.json]
```

From Python: `with psarc.Archive(path) as a: a.read(name)`, `a.chunks(entry)` for streaming, `a.entries`,
`a.duplicates`.

- **Large archives:** offsets are 40-bit, so archives past 4 GB work; 2-, 3- and 4-byte block tables are read.
- **Repeated names:** real archives can list a name more than once. `find`, `cat` and `extract` use the first
  entry, `list` shows them all, and `info` counts them.
- **Name flags:** case-insensitive lookup when the archive's flag 1 is set; a leading `/` (flag 2) is optional.
- **Damage:** every offset and size is checked against the file. A short, malformed or inconsistent archive, or a
  block that doesn't decode to its exact size, is an error, never a read outside the file.
- **Encrypted inputs are refused** with what to supply instead: an encrypted table of contents (flag 4), or an
  EDAT/SDAT (`NPD`) or SELF (`SCE`) container given in place of an archive. Nothing here decrypts or holds keys.
- **Extraction** writes only inside OUT. It refuses names with `..` or empty parts, never writes through a link,
  and writes each file under a temporary name first.
- **Not covered:** patch formats that are not PSARC (for example an update's `.pspatch` folders) need their own
  reader.

**Checked against real data:** run read-only on a retail archive over 4 GB on the development host. The table of
contents was read, every name's MD5 matched its entry, a 303-entry sample decoded to its exact sizes, and every
repeated name held identical bytes. An encrypted EDAT was refused. Nothing from the archive is in this repository.

**Test:** `python3 -m unittest discover -s pack/psarc`: 9 tests on synthetic archives (`psarc.build()`). They
cover both compressions, every block-table width, a sparse archive with an entry past 4 GiB, every truncation, nine
kinds of damage, encrypted inputs, extraction refusals, repeated names and the CLI.

**Origin:** written for Loom (MIT). It follows the approach of rc-godot's `psarc_toc.py` and
`synthetic.py` (tooling 5832fca), moved under MIT, rewritten with bounds checks, streaming and
extraction. Spindle's GPL reader was not used.
