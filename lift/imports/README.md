# lift/imports: the system-call list

Which firmware library functions the player's executable imports, and which syscalls the lifted code makes, set
against the port's own handler rows. Every import or syscall is native, reviewed-stub or missing, and the table shows
the first fatal report of the latest boot run. It runs at build time and runs no game code.

A missing import or syscall stays fatal in the game. The port refuses to start, or it stops with a report the first
time the guest calls it. There is no log-and-continue mode, here or in the game. This table shows the same gaps
before any run.

## The tools

```sh
python3 lift/imports/elf_imports.py EBOOT.ELF --out local/imports/elf.json
python3 lift/imports/import_status.py --registry local/imports/registry.json --imports local/imports/elf.json \
    [--syscalls local/imports/syscalls.json] [--fatal RUN/fatal.txt] [--json local/imports/status.json]
```

`import_status.py --elf EBOOT.ELF` reads the executable directly instead of `--imports`.

**`elf_imports.py`** reads the import table: PT_PROC_PRX_PARAM (0x60000002) gives `libstub_start..libstub_end`, and
each module entry there names a library and points at its NID table. Every pointer must land in a PT_LOAD segment's
file bytes; anything else refuses the file and says why. An encrypted SELF is refused: the build takes the player's
already-decrypted executable only. The output lists modules, counts and NIDs, but no addresses. It is game-derived
all the same, so it stays in the port's ignored `local/` folder.

**`import_status.py`** fails (`IMPORTS FAIL`, exit 1) when:
- an imported function or a used syscall has no handler row;
- the executable has variable or TLS-variable imports, which the port can't bind;
- the registry gives an NID or a syscall number twice, or a status other than `native` and `reviewed-stub`.

Bad input files exit 2. Rows the port has but the executable doesn't import are counted as `unused_rows`.

**`--fatal`** reads a boot run's fatal report file. Its first line naming `import-unresolved` or
`syscall-unimplemented` is shown, and the import or syscall it names is marked in the table. Only the line's typed
field is read, because the same line carries addresses (registers, return addresses) that look like NIDs:
- `import-unresolved`: `NID 0x12345678` after the kind (the port runtime's wording), or else the field right after the
  kind, `import-unresolved: cellFs 0x12345678` (an optional module name, then eight hex digits);
- `syscall-unimplemented`: `syscall 988` after the kind, or else `syscall-unimplemented: 988`. The syscall's row is
  marked when the lifted code uses it (`--syscalls`).

A line whose typed field holds more than one different value (a load-time report listing every missing NID, for
example), or none, prints `FIRST FATAL unparsed: <why>` and marks nothing; the JSON's `fatal.unparsed` says why.

## Functions that promise more than their return value

Some functions answer at once and do the rest later: they call a callback, send an event queue message or finish a
request. Others call back during the call itself, as the save dialogs do. A fixed answer of 0 says "started" or
"done", and the callback never comes, so the game may wait for good. The status table can't see that on its own: such
a stub is a reviewed stub like any other.

    python3 lift/imports/import_status.py ... --promises lift/imports/promises.json [--promises MINE.json] \
        --reviewed TITLE-promises.txt

- **A reviewed stub on the list fails** unless the port's `--reviewed` file has a row for it: what it answers, and why
  nothing waits for the rest. That covers a stub that answers an error the game handles:

      0x22222222 answers 0x80410703: the caller gives up on any error

  The value is a number (0x or decimal). A row that no stub needs any more fails too.
- **A native row on the list doesn't fail.** It is printed as `LOOK AT` and counted (`promises_native`), because no
  table can tell whether the handler keeps the promise, or is a `return 0` without the stub flag.

**[`promises.json`](promises.json) is incomplete.** It lists the functions that PSL1GHT's public headers and export
tables show at one commit, `ac6fce12` (2020-07-01): a callback or handler in the prototype, a callback structure
(`vdecOpen`), or a name that says so (`...Async`, `Set...NotifyEventQueue`, `Attach...EventQueue`). Each row names the file and line. Functions PSL1GHT doesn't have are missing: the audio
decoder, the microphone, the `Ex` forms of the video decoder calls and most of the online library among them. A clean
result therefore says nothing about a function that isn't on the list.

**A port's own list** goes in a second `--promises` file (`loom.import-promises/1`), with its own source for each row:

    {"schema": "loom.import-promises/1", "promises": [
      {"nid": "0x22222222", "name": "demoOpen", "promises": "callback", "source": "our notes, 2.1"}]}

- `nid`: `0x` and up to 8 hex digits, once per file. When two files list one NID, the later file's row counts and a
  `NOTE` line names both files, so a function that Loom adds later doesn't break a port that already lists it.
- `name`: for the report only.
- `promises`: `callback`, `event queue` or `later result`.
- `source`: where the claim comes from.

The names are PSL1GHT's, not the firmware's; the status table shows the port's own names. Functions that only remove,
unset or create a queue or handler are left out, and so are handlers that run only on a fault or when something is
destroyed. `sysUtilCheckCallback` promises nothing itself, but it delivers the callbacks of the others, so a fixed
answer there silences them all.

## Formats

| File | Schema | Written by |
|---|---|---|
| The executable's imports | `loom.elf-imports/1` | `elf_imports.py` |
| The port's handler rows | `loom.import-registry/1` | the port, from its handler tables |
| The syscalls the lifted code makes (optional) | `loom.syscalls-used/1` | the port's lift |
| Functions that promise more (optional) | `loom.import-promises/1` | Loom's `promises.json`; a port's own |
| The report (optional) | `loom.import-status/1` | `import_status.py --json` |

```json
{"schema": "loom.import-registry/1", "title": "demo",
 "imports": [{"nid": "0x11111111", "module": "sysPrxForUser", "name": "sys_example", "status": "native"}],
 "syscalls": [{"number": 402, "name": "sys_example_read", "status": "reviewed-stub"}]}
```

`reviewed-stub` is a fixed answer that someone reviewed, with a note in the port saying why it is right.

## Test

```sh
python3 -m unittest discover -s lift/imports   # 28 tests on synthetic executables and registries
```

The tests build small executables with import tables. They check the modules and NIDs in table order, and every
refusal (an encrypted SELF, a wrong machine, a bad magic, an NID table outside the file, a bad entry size). They
also check each failure of the status table, the first fatal and the JSON report, and the fatal parser: an address
on the line that equals another import's NID, the fatal's order against the table's, an unimplemented syscall, an
ambiguous line and a load-time list (both refused), and the older one-field forms. On the same synthetic executable,
the lifter's own import reader gave the same modules and NIDs in the same order.

## Origin

The table walk follows the import table reader of kz3-godot's `port_kit/ps3_elf.cpp` (872b457), which reads it the
way the lifter's `ppu_loader.py` does. Rewritten here in Python, from that description.
