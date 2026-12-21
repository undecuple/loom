# localbuild/doctor: the setup doctor

One command that checks a player's setup before (or after) a failed build, and prints a short report they can paste
when asking for help. The report never holds their folder paths, user or machine names, or hashes of their files.

    python3 localbuild/doctor/doctor.py --config PORT-doctor.json --input game=FOLDER [--input update=FOLDER ...] \
        [--work DIR] [--toolchain-root DIR] [--json FILE]

## What it checks

| Section | What |
|---|---|
| inputs | Each folder the player supplies (the disc dump, updates, DLC) against the port's manifest, through [`pack/inputs`](../../pack/inputs): the disc's identity, then names, sizes and SHA-256. A failure names the title's own file path from the manifest and what was wrong: missing, size or hash differs, or still encrypted and what to supply instead |
| toolchain | Godot, clang, CMake and Ninja against the pins, through [`localbuild/toolchain`](../toolchain); a missing one points at `toolchain.py fetch --missing` |
| graphics | The Vulkan devices `vulkaninfo --summary` lists; a CPU-only device (llvmpipe) is a warning. Without vulkaninfo: the driver manifests found (Linux), the Vulkan loader (Windows), or Metal (macOS), as a note |
| pins | Only when the config names `loom` or `overrides`. Each carried lifter (`lift/ppu`, `lift/spu`) against its `PINNED.txt`, through that tree's own [`pinned.py`](../../lift/ppu/pinned.py): a file that differs is a FAIL that names it, so a locally edited lifter is caught before a relift. Then each typed-override row's pin against its lifter's pin id, read and compared with [`override_check.py`](../../lift/ppu/override_check.py)'s own functions, the ones the build's check uses: a row at an older pin, a newer one or one Loom doesn't know is a FAIL ("the build will refuse this; re-review the row at ..."); a row with no pin is a WARN, or a FAIL when the table requires pins; the rows at the pin are one `ok` line |
| disk | Free space where the build writes (`--work`) against the port's `disk_gib` |
| machine | System, architecture, CPUs, RAM and compile jobs |

Each line is `ok`, `note`, `WARN` or `FAIL`; the last line is `DOCTOR OK` or `DOCTOR FAIL <n> problems` (exit 0 or
1; a WARN doesn't fail; 2 on bad usage). `--json` writes the same report (`loom.doctor-report/1`).

## Privacy

Every line is redacted before it is printed or written: the input and work folders become `<input:NAME>` and
`<work>`, the home folder `<home>`, the user and host names `<user>` and `<host>`, and any 64-hex-digit string
`<hash>`; the port's copy of Loom and the config's folder become `<loom>` and `<port>`. File paths in the report are the
title's own, from the port's manifest, the same for every player. Pins appear as 12 hex digits at most, and the pins
section prints no file hashes.

## The port's config

The port ships one `loom.doctor/1` file next to its manifests (manifest paths are relative to it). Inputs are
required unless `"required": false`:

    {"schema": "loom.doctor/1", "title": "Weft", "disk_gib": 20,
     "inputs": [{"name": "game", "manifest": "manifests/game.json", "about": "the disc dump"},
                {"name": "update", "manifest": "manifests/update.json", "about": "the 1.01 update"},
                {"name": "dlc1", "manifest": "manifests/dlc1.json", "required": false, "about": "DLC pack 1"}]}

### Lifter pins

Two optional keys name the port's lifter pin records, with paths relative to the config like the manifests. Without
either, the pins section prints one `note` and passes.

| Key | What |
|---|---|
| `loom` | The port's copy of Loom (a submodule or a bootstrapped archive, see [`localbuild/use`](../use)). Default: the Loom the doctor runs from |
| `overrides` | The port's typed-override tables (the lifter's `--overrides` files): a list of `{"table": PATH, "lifter": "ppu"}` (`"lifter"` is `ppu` or `spu`, default `ppu`), or one path for a single PPU table |

    {"schema": "loom.doctor/1", "title": "Weft", "disk_gib": 20,
     "inputs": [{"name": "game", "manifest": "manifests/game.json", "about": "the disc dump"}],
     "loom": "../third_party/loom",
     "overrides": [{"table": "../lift/overrides.txt", "lifter": "ppu"}]}

Each row records the lifter pin it was reviewed against as the first word of its comment: `ppu-pin=` (or `spu-pin=`
in a `lift/spu` table) and the 12-hex-digit lifter pin id that `python3 lift/ppu/pinned.py --print-pin` prints (the
id is defined in [`lift/ppu`](../../lift/ppu/README.md#the-lifter-pin-id)). A `# require-pinned` line makes a row
without a pin an error, in the doctor and in the build's check alike:

    # require-pinned
    0001A2B0  # ppu-pin=0c6400d3c3bf the frame limiter, a typed override
    setjmp 0001C000 status=8  # ppu-pin=0c6400d3c3bf

Older and newer come from the git history of `lift/<lifter>/PINNED.txt`, in the doctor's own Loom and the port's
copy. Without git (an archive) only the current pin is known, so any other pin reads as unknown; all three are a FAIL.
An excerpt, with one row planted at a pin Loom doesn't know, one without a pin, and one carried file edited:

    pins:
      ok   lift/ppu: the carried lifter matches its record, lifter pin 0c6400d3c3bf (25 patches and files)
      FAIL the carried lifter differs from its pin: lift/spu/ps3recomp/tools/spu_lifter.py
      ok   overrides ../lift/overrides.txt: 1 of 3 rows reviewed at lift/ppu's pin 0c6400d3c3bf
      FAIL overrides ../lift/overrides.txt: 0x0001A400: reviewed against lifter pin 0123456789ab, a pin this Loom
           doesn't know (lift/ppu is at 0c6400d3c3bf): the build will refuse this; re-review the row at
           0c6400d3c3bf and set ppu-pin=0c6400d3c3bf
      WARN overrides ../lift/overrides.txt: setjmp 0x0001C000: no ppu-pin= (the lifter pin it was reviewed
           against); review it at 0c6400d3c3bf and set ppu-pin=0c6400d3c3bf

## Tests

`python3 -m unittest discover -s localbuild/doctor`: synthetic input folders, with the toolchain probe, the graphics
probe and the disk usage replaced; planted wrong, encrypted and missing files, a wrong identity, a missing tool, low
disk, a CPU-only device, and a redaction check over every private value. The pins cases use a copy of `lift/ppu` and
`lift/spu` in a temporary folder (a git repository for the older and newer cases) with the real pin ids computed from
their `PINNED.txt`: rows at the pin, at an older, newer or unknown pin, with none or the pin not first, a
require-pinned table, an edited carried file in each tree, a
missing table and a missing tree; each planted case fails, then passes once fixed, and the report holds no 64-hex
string, no full commit and no temporary path.
