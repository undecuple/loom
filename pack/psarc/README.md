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
- **Memory:** a block is unpacked to one byte more than its place in the entry holds, and no further: the block size
  in the header (64 MiB at most), or what is left of the entry if that is less. A longer one is refused ("a block
  decodes to more than N bytes"). An LZMA block names its own dictionary size, up to 4 GiB; the decoder gets 128 MiB,
  room for a dictionary as large as the largest block ("an LZMA block needs more than 128 MiB to unpack").
  A manifest over 16 MiB, a table of contents that reaches into the data, and a stored block over twice the block size
  (and 1 KiB) are refused before they are read, and so is a name over 4,096 bytes. The table of contents and the names
  are held in memory. Where memory still runs out, the command exits with 2.
- **Encrypted inputs are refused** with what to supply instead: an encrypted table of contents (flag 4), or an
  EDAT/SDAT (`NPD`) or SELF (`SCE`) container given in place of an archive. Nothing here decrypts or holds keys.
- **Extraction** writes only inside OUT, and never through a link inside it (OUT itself may be one). Python before 3.12
  can't tell a Windows junction from a folder.
  - It refuses names with `..`, empty parts or a NUL byte. Slashes at the start are dropped.
  - It refuses two different names for one file: `a` and `/a` anywhere, and `a` and `A` on a disk that ignores case, as
    macOS and Windows usually have. The run stops there; `--only` picks one of the two, since its patterns heed case.
    One case isn't caught: `a` and `A` on a disk that ignores case and gives files no lasting number either (some
    network shares). There the later one replaces the earlier.
  - On Windows it also refuses names that Windows would read as something else: a drive or a stream (`C:x`, `a:b`), a
    device (`NUL`, `con.txt`), wildcards, or a dot or space at the end.
  - Each file is written first as a new one with a random name (`.<32 hex digits>.part`), then renamed. If the entry is
    damaged or the run is interrupted, the new file is removed and an older one of that name stays. Files already
    extracted stay too, and the `--sha256` list is not written.
  - Links are looked for just before each file is written. A program that swaps a folder for a link at that moment could
    still send a file elsewhere, so extract into a folder that only you can write to.
- **Not covered:** patch formats that are not PSARC (for example an update's `.pspatch` folders) need their own
  reader.

**Checked against real data:** run read-only on a retail archive over 4 GB on the development host. The table of
contents was read, every name's MD5 matched its entry, a 303-entry sample decoded to its exact sizes, and every
repeated name held identical bytes. An encrypted EDAT was refused.
The checks added in 0.2.1 were compared with 0.2.0's reader on the main data archive of one retail game (about 7 GB,
3,950 entries): `info` and `list` gave the same output, four extracted files were the same, and no limit was reached.
Nothing from either archive is in this repository.

**Test:** `python3 -m unittest discover -s pack/psarc`: 29 tests on synthetic archives. They cover both compressions,
every block-table width, a sparse archive with an entry past 4 GiB, every truncation, fifteen kinds of damage, limits on
memory and time, encrypted inputs, repeated names, the CLI, and extraction: names, links, a failed or interrupted run.
The Windows name rules are tested as a rule, not on Windows.

**Origin:** written for Loom (MIT). It follows the approach of rc-godot's `psarc_toc.py` and
`synthetic.py` (tooling 5832fca), moved under MIT, rewritten with bounds checks, streaming and
extraction. Spindle's GPL reader was not used.
