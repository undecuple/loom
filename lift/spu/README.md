# lift/spu: SPU images out of the player's executable, and the SPU lifter

`spu_carve.py` is the first route B step for SPU code. It takes the player's own decrypted PPU executable and
writes out every SPU image the title's layout names: SPURS task ELFs, WWS job modules (flat or ELF-wrapped) and
policy modules. It also writes an index and the constant blobs that native job bodies read. Later steps lift or
replace these images; nothing here runs them.

The tool is game-agnostic. The **layout file**, tracked in the title's repository, says what the title holds, and
the tool fails closed against it. Python standard library only.

```sh
python3 lift/spu/spu_carve.py propose --layout spu-layout.json --elf EBOOT.ELF      # the "images" list with ids
python3 lift/spu/spu_carve.py carve   --layout spu-layout.json --elf EBOOT.ELF --out DIR [--titles titles.json]
```

As a derive step (`localbuild/derive`) in the title's `steps.json`:

```json
{"id": "spu-carve", "version": "spu-carve 1", "tools": ["loom"],
 "cmd": ["python3", "{tool:loom}/lift/spu/spu_carve.py", "carve", "--layout", "{repo}/spu-layout.json",
         "--elf", "{in:eboot}", "--out", "{out}/carve"],
 "tool_files": ["spu-layout.json"],
 "inputs": {"eboot": "input:game/USRDIR/EBOOT.ELF"}, "outputs": ["carve"]}
```

## What it finds

| Kind | Rule |
|---|---|
| `spu_elf` | A 32-bit big-endian ELF header with e_machine 23 (SPU). Size = the furthest of the program header table, the section header table and every segment's bytes, so section-less ELFs work too. Every PT_LOAD is listed, with its LS address and whether it is executable |
| `job_wrapped` | An SPU ELF whose only executable PT_LOAD starts at file offset `wrapper.payload_off` (0x80) and LS `wrapper.ls_base` (0x4000) and holds a job module header. The payload is an image of its own; the index links it to its wrapper both ways |
| `job` | The 0xC0DEC0DE marker at header + `job_marker.marker_off` (0x20), outside any SPU ELF, with the header's load base (+0x28) in `job_marker.accept_bases`. Size = the smallest of the footprint (+0x14), the distance to the next accepted header and the end of the containing segment. A base of 0 loads at 0x4000 unless the layout says otherwise. Entry = base + the entry offset (+0x10) |
| `pm` | A policy module, located by the layout: `fixed` (`va`, `size`) or `ea_size_pair` (a big-endian EA and size word pair at `pair_va`), with its LS base, entry and code-buffer slot |

Virtual addresses map to file offsets through the executable's PT_LOAD segments, never by a fixed delta.

## The layout file

```json
{"schema": "loom.spu-carve/1", "title": "demo", "executable": "EBOOT.ELF",
 "scan": {"spu_elf": true, "job_marker": {"marker_off": 32, "accept_bases": [16384, 0]},
          "wrapper": {"payload_off": 128, "ls_base": 16384}},
 "expect": {"spu_elf": 3, "job_wrapped": 1, "job": 3, "pm": 1},
 "pm": [{"key": 2, "locate": {"by": "ea_size_pair", "pair_va": "0x81f00"},
         "ls_base": "0xA00", "entry": "0xA00", "code_buffer_slot": "0x1F00", "frozen_id": 2}],
 "images": [{"key": 201, "frozen_id": 201, "kind": "job", "va": "0x80100", "name": "Job.A",
             "size": null, "ls_base": null, "extra_bases": ["0x8000"], "code_end": null, "xref": null}],
 "ignore": [{"va": "0x80500", "why": "an unreferenced program"}],
 "links": [{"key": 201, "ptr_va": "0x81f08", "size_va": "0x81f0c", "what": "the job's slot"}],
 "consts": [{"name": "demo.a.table", "key": 201, "pieces": [{"ls": "0x4030", "size": 16}]}]}
```

- **`images`** pins each image's local id (`key`, up to 24 bits), kind and name by its virtual address. Optional
  overrides are `size`, `ls_base`, `extra_bases` (other LS addresses the image is also loaded at) and `code_end`.
  `xref` holds a cross-reference to an older numbering and is only recorded.
- **Ids are frozen.** `propose` assigns ids once: rows already in the layout keep theirs, and each new hit takes the
  next free id of its class (`id_rule`: SPU ELFs from `elf_base` 30, jobs from `job_base` 200, in file order). Write
  the result into the layout with `frozen_id` equal to `key` on every image and policy module. From then on the
  layout, not file order, is the source of truth: reordering or adding images never renumbers them. `carve` refuses
  a row without `frozen_id`, a `frozen_id` that differs from its key, and an id given twice.
- **`expect`** gives the count of each kind.
- **`links`** are PPU-side references the title knows about: a big-endian pointer at `ptr_va` that must equal the
  image's address, and optionally a size word at `size_va` (the image's size, or `size`). The tool checks them and
  records them. It never searches PPU code for references itself, because those patterns are title code.
- **`consts`** cut blobs out of an image by LS address (`ls − ls_base` into the image), in the order given, for a
  native body's `pk_job_args.consts`.
- **The title's tag is not in the layout.** It comes from the one shared table (below).

## Job keys and the titles table

This follows kz3-godot's interface decision 17, which owns the job ABI. Ids are assigned in address order for every
title: 2 = the policy module, 30 + n = SPU ELF n, 200 + n = job module n. A job key is 32 bits: `tag << 24 | local id`, where the tag is the title's byte and the local id is its frozen id
(24 bits). It is printed as `tt:llllll` hex everywhere: by this tool, by the job registry's reports, by the devjobs
gate and by the stopgap trace. The tags live in one table, [`titles.json`](titles.json), never in a title's own
files:

| Tag | Title |
|---|---|
| 0x00 | invalid |
| 0x01 | kz2 |
| 0x02 | kz3 |
| 0x03 | reserved for a port in development |
| 0x10 | rc1 |
| 0x11-0x1F | reserved for later Ratchet & Clank titles |
| 0x20 and up | free |

A new port adds its title here in a Loom pull request. A tag is never reused or renumbered. `carve` refuses a title
that has no tag, tag 0, a reserved tag and a tag given twice. `--titles` points at another table, for tests only.

**Where layouts live.** Each port keeps its own layout file, in its repository or in private storage, as that
project's rules allow. Loom holds only the format, the tool, the titles table and the synthetic test layout.

**Fail closed.** `carve` exits 1 and lists every problem, writing nothing, when:
- a scan hit isn't named in the layout (or `ignore`d), or an id is missing, moved or given twice;
- a layout row isn't found;
- a count differs from `expect`;
- a link doesn't hold;
- an entry point lies outside its image;
- a const piece or a layout size runs past its image or segment;
- two carved images share bytes. Only a wrapped job inside its own wrapper ELF may, so a `size` override that runs
  over a neighbour, or a payload that runs past its wrapper, is refused with both keys and the overlap.

Exit 2 means bad usage: not a 64-bit big-endian PowerPC ELF, a bad layout or titles table, or an output folder that
isn't new or empty.

## The job status table

`job_status.py` lists every job key in the layout with what the port registered for it and the result of its
devjobs gate, and fails the build on anything unexpected. It reads three files the port writes into its ignored
`local/` folder, plus one tracked file:

| File | Schema | Written by |
|---|---|---|
| The registry | `loom.job-manifest/1` | `pk_jobs_write_manifest(path)` after `pk_jobs_freeze`, or `devjobs manifest FILE` |
| Gate results, one per unit and control | `loom.gate-result/1` | `devjobs gate <unit> ... --result-dir DIR` |
| The status report (optional) | `loom.job-status/1` | `job_status.py --json FILE` |
| The allow file, tracked in the title's repo | `loom.jobs-allow/1` | the title's developers |

```sh
python3 lift/spu/job_status.py --layout spu-layout.json --manifest local/jobs/manifest.json \
    --results local/devjobs/results --allow jobs-allow.json [--milestone M3] [--require-all]
```

Each registered body's flags give its kind: `native`, `stopgap`, `null_zero` or `null`. A body with none of these, or
with `native` and a placeholder flag together, is a problem. The run fails (`JOBS FAIL`, exit 1) when:
- a registered key isn't in the layout (a wrong title tag, or a job the layout doesn't know);
- a placeholder is registered without an allow entry of the same kind: an **unexpected stopgap**;
- an allow entry is stale: its key isn't in the layout, or the job isn't registered as that kind any more;
- with `--milestone M<n>`, an allow entry's `until` is that milestone or earlier, so after M3 the allow file is empty;
- the manifest was written with another job ABI (its `abi` is not `PK_JOB_ABI_VERSION` in
  `addons/port_kit/native/spurs/pk_job.h`), or before `pk_jobs_freeze` (`frozen` is not true). No native job then
  counts as gated (`native_gated=0`);
- with `--results`, a native body has no passing gate. A gate passes when its plain run and both must-fail controls
  (`flip` and `noop`) of **one run** passed (see below);
- with `--require-all`, a layout key has nothing registered (a missing native job).

**One run per gate.** Each gate result names what it ran: `build`, the SHA-256 of the devjobs executable (which holds
the compiled body), and `records_digest`, the record set's identity (the SHA-256 of its files' sorted SHA-256 lines,
so file names, folders and order don't matter). Per key, the newest result (by `utc`) names the run, and only results
with both of its identities count; the newest of each control among them is used. So old controls in a reused folder
never certify a rebuilt body, a new record set or a partial rerun. The gate column, and the reason on the problem line:

| Gate | Meaning |
|---|---|
| `pass` | the plain run, `flip` and `noop` of one run all passed |
| `fail` | a result of that run failed |
| `partial` | a control of that run was never run |
| `stale` | a control (or the plain run) exists only from another build of the body or another record set: run it again |
| `unbound` | the newest result has no identities (written by an older devjobs, or one that couldn't read its executable) |
| `ambiguous` | the newest results, at the same second, come from more than one run |
| `none` | no result for the key |

For example: `PROBLEM 02:0000c8 Job.200: native body without a passing gate (gate stale: flip, noop from another
record set)`. The `JOBS` count line is unchanged; `--json` rows also carry `gate_reason`. Result files from before
these identities read as `unbound`: run the gate and both controls again.

Two kinds of layout key are never jobs: the policy module (`pm` rows), and an SPU ELF that only wraps a job (its VA is
a `job_wrapped` row's VA less `scan.wrapper.payload_off`; the payload is the job). They are known keys, so registering
one is not an error. But they are listed only when something is registered, `--require-all` doesn't ask for them, and
the counts give them as `not_jobs`. A plain SPU ELF is a job: a SPURS task can have a native body.

Bad input files exit 2. The allow file lists the placeholders a title still allows:

```json
{"schema": "loom.jobs-allow/1", "title": "demo",
 "allow": [{"key": "02:0000c8", "kind": "stopgap", "reason": "native body in review", "until": "M3"}]}
```

The manifest, results and report hold key numbers, job names and counts only, never game data, but they stay in
`local/` like every other build output.

## Job profiles

`job_profile.py` reads the job profiler's dump (`loom.job-profile/1`, written by `pk_jobprof_write`; see the
[native README](../../addons/port_kit/native/README.md#the-job-profiler)) and prints the top jobs:

```sh
python3 lift/spu/job_profile.py local/jobs/profile.json [--by time|calls|bytes|wait|max|errors] [--top 20] \
    [--frames FIRST-LAST] [--json local/jobs/profile-totals.json]
```

It sums each key's rows over the kept frames, or the frames numbered FIRST to LAST. Then it ranks the keys, by
time unless `--by` says otherwise. Each row gives:
- the key, name and kind (from the registered flags);
- calls and calls per frame;
- the total time and its share of all job time;
- the mean and longest call;
- KiB in and out;
- the queue wait and errors.

```text
PROFILE frames=3 (frames 8-10 kept, 7 dropped) jobs=3 ran=4 time=8.010 ms by=time
rank key       name                     kind         calls per frame    time ms  share   mean us    max us ...
   1 02:0000c8 Snd.Mixer                stopgap          3      1.00      5.000  62.4%    1666.7    3000.0 ...
```

`--json` writes every key's totals, ranked (`loom.job-profile-totals/1`). Other tools read profiles through its
`load()` and `totals()`. A file that isn't a valid profile exits 2, naming the first problem: the schema, a key
that isn't `tt:llllll`, a negative or fractional counter, frames out of order, a key twice in one frame, or a
longest call above the total.

## Rewrite triage

`rewrite_triage.py` says which placeholder jobs to rewrite as native bodies first. It reads the job status report and
a job profile from the same build:

```sh
python3 lift/spu/job_status.py ... --json local/jobs/status.json
python3 lift/spu/rewrite_triage.py --status local/jobs/status.json --profile local/jobs/profile.json \
    [--kinds stopgap,null_zero] [--frames FIRST-LAST] [--top N] [--json local/jobs/triage.json]
```

Every job whose kind is in `--kinds` (stopgap and NULL_ZERO unless told otherwise; `null` on request; native jobs
never) gets a score:

```text
score = share x calls per frame
```

- **share** is the job's part of all job time in the profile, from 0 to 1;
- **calls per frame** is its calls over the frames read.

The highest score comes first. A tie goes to the longer total time, then the key. A placeholder that never ran in
the profile scores 0 and is listed last as `not run`: the run didn't exercise it, so the profile says nothing about
it.

**Output.** One line per job with its rank, key, name, kind, score, share, calls per frame, calls, time and allow
milestone, then `TRIAGE <title> PASS placeholders=N ran=N not_run=N frames=N first=<key>`. `--json` writes the
ranking as `loom.rewrite-triage/1`.

**Exit codes:**
- 1 (`TRIAGE ... FAIL`): the two files disagree on a key's kind, so they come from different builds;
- 2: a file that isn't a valid report or profile, or bad usage.

## Job families

`job_families.py` finds carved job images that do the same work. A native body written for one member may then
serve the whole family, or at least start from the same rewrite.

```sh
python3 lift/spu/job_families.py local/derive/carve [--threshold 0.8] [--shingle 4] [--min-words 16] \
    [--json local/jobs/families.json] [--quiet]
```

**Which images.** It reads `carve`'s output and checks every image file against the index's size and sha256. It
matches every job image:
- flat and wrapped job modules;
- plain SPU ELFs (SPURS tasks).

Policy modules are left out, and so are SPU ELFs that only wrap a job: their payload is matched instead.

**What is compared** is the code, read as 32-bit SPU instructions:
- for a job module, the bytes after its 0x30-byte header, up to `code_end` when the layout gives one;
- for an SPU ELF, its executable segments.

Each word is classified by the SPU instruction formats (RRR, RI18, RI16, RI10, otherwise RR or RI7). Two images are
then related in one of three ways:

| Relation | Meaning |
|---|---|
| identical bytes | the code is the same |
| same code, other immediates | the same instructions and registers, with only the RI10, RI16 and RI18 immediate fields differing: the same code relocated, or built with other constants |
| similar *s* | the opcode sequences, cut into overlapping runs of `--shingle` opcodes, have a Jaccard index of *s*. Registers and immediates are ignored, which catches a recompiled or slightly changed body |

**How families form.** Two images are linked when they are the same code or similar at `--threshold` or more. A
family is a connected group of links. Each member is shown against the family's lowest key with its closest
relation. Images shorter than `--min-words` are only linked by the first two relations, since a few instructions
match by chance.

**Output.** The tool prints each family, then `FAMILIES <title> images=N families=F grouped=G alone=A`. `--json`
writes `loom.job-families/1`, which holds keys, names, kinds, word counts and similarities only. It still stays in
`local/` with the rest of the carve output. Exit 0 for a report. Exit 2 for bad input: a missing or wrong index, an
image that doesn't match the index, or bad options.

**Speed:** 400 synthetic images (790,000 words) load in about 1 s and match in about 5 s.

## Outputs

All outputs are derived from the player's game. They're never committed, shipped or uploaded, and the derive runner
marks the folder.
- `images/<title>-<key>.bin`: the raw image. That's the LS image for jobs and policy modules, and the whole file for
  SPU ELFs.
- `consts/<name>.bin`: one file per const blob.
- `index.json` (`loom.spu-carve.index/1`), with one entry per image:
  - local id, 32-bit key, `tt:llllll`, kind, name, frozen id and xref;
  - file offset, virtual address, size and the rule that set it;
  - LS base, entry, extra bases, code-buffer slot and `code_end`;
  - the job header words (+0x10 to +0x2C);
  - the SPU ELF's segments and section count;
  - wrapper and payload links, and the checked PPU links;
  - the sha256 of the image and of its first 16 bytes.

  It also holds the executable's sha256 and the const blobs.

A layout holds only addresses, sizes and names, never bytes or hashes of game data.

## Test

`test_job_profile.py` checks the profile reader on synthetic profiles: the totals over frames, every ranking, frame
ranges, the table and `--json`, an empty profile, and each refusal. The native job profiler's check (`jobprof`) also
runs the reader over a real dump. `test_rewrite_triage.py` checks the triage on a synthetic report and profile:
- the ranking and each score;
- native jobs never ranked, and `null` only on request;
- ties, and jobs that didn't run;
- frame ranges, the text and `--json`;
- a kind mismatch (exit 1), and each bad input (exit 2);
- a report written by `job_status.py` itself from a synthetic layout, manifest and allow file.

```sh
python3 -W error -m unittest discover -s lift/spu        # also in nix flake check (tests)
```

`synth.py` builds a synthetic PPC64 executable with two segments at different address deltas. It holds:
- an SPU ELF with sections, and a section-less one with two executable segments;
- a wrapper and its job;
- a policy module behind an (EA, size) pair;
- three flat jobs, one per size rule, with base 0x4000 or 0;
- a marker with a base that isn't accepted, which must be skipped.

`test_job_families.py` (8 tests) builds made-up SPU instruction streams of every format into `synth.py`'s job
headers and SPU ELFs. It covers:
- the format tables, which never overlap, and the immediate masks;
- a family made of a task, the same bytes under another header, a relocated copy and a three-instruction edit;
- a register-renumbered wrapped job (similar 1.00);
- tiny images: same code still links them, but renumbered registers don't;
- `code_end` and an ELF's data segment being left out;
- the threshold, the JSON report, and each bad input;
- a run on `carve`'s real output of `synth.build()`.

The tests check what `propose` lists and how it keeps frozen ids, every carved byte, the index fields and keys, that
a rerun writes the same index, the titles table, and each refusal and usage error, including a size override that runs
over four images (a policy module among them) and a payload past its wrapper. Two faults planted in the size rule and the ELF-overlap rule each failed 7 tests.

**Origin:** written for Loom. The rules restate, as facts, how the Killzone 3 and Ratchet & Clank ports found
their SPU images (their job module, wrapper and policy module notes). No code was taken from them.

## The SPU lifter

The SPU lifter turns the SPU code a port carved (`spu_carve.py`) into C that the port compiles: each SPU function
becomes a C function on an `spu_context`, with the instruction semantics in the helpers of
`runtime/spu/spu_helpers.h`. It only translates, ahead of time; nothing here runs guest code.

It is [ps3recomp](https://github.com/sp00nznet/ps3recomp) (MIT) v0.19.0, commit
`ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5` (the PPU lifter's pin, [`lift/ppu`](../ppu)), cut to the ten files the SPU
lift needs, with a series of 37 patches: 36 from the KZ3 port and one of Loom's (9000, comment wording). The carried
tree is byte for byte the frozen KZ3 port's current one apart from the two comments 9000 rewords.

| Path | What it is |
|---|---|
| `ps3recomp/` | The carried files: the result of the pin plus the series, and ps3recomp's `LICENSE` |
| `files.txt` | The ten carried paths: `tools/spu_lifter.py`, `find_spu_functions.py`, `spu_disasm.py`, `lift_jobmods.py`, `wrap_spu_elf.py`, and the headers the lifted code includes, `runtime/spu/spu_context.h`, `spu_helpers.h`, `include/ps3emu/ps3types.h`, `endian.h`, `log_first.h` |
| `series.txt`, `patches/` | The patch series, in order. Each patch holds only its hunks in the carried files; the runtime parts of the original patches are left out |
| `PINNED.txt`, `pinned.py` | The pin record and its check (`lift/ppu/pinned.py` on this folder); `--write` rewrites it; `--print-pin` prints the lifter pin id, by the same definition as [lift/ppu's](../ppu/README.md#the-lifter-pin-id), which a typed override reviewed against this lifter records as `spu-pin=` |
| `exec_spu_lift.py` | The flake's `spu_lifter` check: a synthetic SPU program (hand-encoded, no game code) lifted, built with clang and a small harness, and run |
| `exec_spu_fesd.py`, `fesd_daz.c`, `test_exec_spu_fesd.py` | The flake's `spu_fesd_daz` check: the carried `spu_fesd` on edge-case singles with x86 DAZ mode off and on, against a recorded table ([fesd and x86 DAZ mode](#fesd-and-x86-daz-mode)); the runner's own tests |
| `test_spu_lifter.py` | The pin record, the series against the carried files, and the synthetic lift twice with identical output |
| `NOTICE` | The credits for outside work in the series, with the MIT notice |

The flake's `estimates_oracle` check also builds the carried `spu_helpers.h` and compares its frsqest, frest and fi
with port_kit's `pk_spu_float.h` on every input
([SPU estimates](../../addons/port_kit/native/README.md#spu-estimates-frsqest-frest-and-fi)).

### Use

    python3 lift/spu/ps3recomp/tools/wrap_spu_elf.py JOB.bin -o JOB.elf --base LS_BASE     # a flat job module
    python3 lift/spu/ps3recomp/tools/spu_lifter.py --auto-functions JOB.elf JOB.elf -o OUT --symbol-prefix NAME_

The lifter's own `--help` lists every option; `lift_jobmods.py` finds a job module's link and switch-table targets
for extra seeds. A port wraps these calls in its build; the carved images and the lift stay on the player's machine.

The lifted code calls into an SPU runtime: function registration, the drain for pending transfers
(`spu_drain_call_full`, `spu_indirect_branch`), channels and DMA, and the runtime's gate variables. That runtime is
not carried here; the port provides it (the stopgap adapter in `addons/port_kit/native/spurs` is the start of
Loom's). `exec_spu_lift.py` has the smallest one a channel-free program needs.

### Checks

    python3 lift/spu/pinned.py                     # the carried files and patches are the recorded ones
    python3 -m unittest discover -s lift/spu       # pin record, series, a lift of the synthetic program, determinism
    python3 lift/spu/exec_spu_lift.py              # clang (or $CC): the lifted program built and run
    python3 lift/spu/exec_spu_fesd.py [--table]    # clang (or $CC): spu_fesd with x86 DAZ off and on
    python3 lift/ppu/pin_series.py --toolkit PS3RECOMP_CHECKOUT --commit ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5 \
        --files lift/spu/files.txt --series lift/spu/series.txt --dir loom=lift/spu/patches --compare lift/spu/ps3recomp

The last one needs a ps3recomp checkout and prints `PIN-SERIES OK 37 patches` with every file `same`.
`exec_spu_lift.py` runs the program twice, with direct hops and with every hop through the drain, and compares a
counted loop, a call and return, word adds, fa and fm, a byte shuffle, frsqest refined by fi (bit for bit with
port_kit's `pk_spu_frsqest` and `pk_spu_fi`), and `0 * fi(0, frsqest(0))`, which is 0 on the SPU but NaN in host
floats (patch 1071; with its exact lanes off the check fails). A planted wrong expectation and a planted helper fault
must be caught.

How the move was checked (2026-12-21): `pin_series.py --compare` of the pin plus the 36 KZ3 patches against the frozen
KZ3 port's patched tree gave all ten files `same`; patch 9000 then changes two comments.

### fesd and x86 DAZ mode

The carried `spu_fesd` reads SPU words 0 and 2 (the high word of each doubleword, `_f32[0]` and `_f32[2]` of the
`u128`), widens each with a plain C `(double)` cast and writes the two doubles high word first. Nothing in the helper
flushes or tests for subnormals, so a subnormal single goes through the host's conversion (scalar `cvtss2sd` at
`-O2 -msse4.1` with clang 21), and on x86 that reads it as a signed zero when the thread's MXCSR has DAZ (bit 6,
`0x0040`) set. FTZ (bit 15, `0x8000`) does not touch this conversion: a widened single is never subnormal.

`exec_spu_fesd.py` builds `fesd_daz.c` and runs the helper on 15 edge-case singles with DAZ clear and with DAZ set (FTZ
clear both times), and asserts its recorded table. The table is for the flake's clang 21 on x86-64 (the first output
line, `SPUFESD CC ...`, names the compiler that ran; `$CC` may carry a launcher, such as `ccache clang`). It records
what the helper does today on the host; it is not a claim about what SPU hardware returns.

| Input | DAZ off | DAZ on |
|---|---|---|
| `00000000`, `80000000` (+0, -0) | `0000000000000000`, `8000000000000000` | the same |
| `00000001`, `80000001` (smallest subnormals) | `36a0000000000000`, `b6a0000000000000` | `0000000000000000`, `8000000000000000` |
| `007fffff`, `807fffff` (largest subnormals) | `380fffffc0000000`, `b80fffffc0000000` | `0000000000000000`, `8000000000000000` |
| `00800000`, `80800000` (smallest normals) | `3810000000000000`, `b810000000000000` | the same |
| `3f800000`, `c0200000` (1.0, -2.5) | `3ff0000000000000`, `c004000000000000` | the same |
| `7f800000`, `ff800000` (infinities) | `7ff0000000000000`, `fff0000000000000` | the same |
| `7fc00000`, `7f800001`, `ffc00001` (NaNs) | `7ff8000000000000`, `7ff8000020000000`, `fff8000020000000` | the same |

Each sample puts a row's input in word 0 and the next row's input in word 2, so each result doubleword is checked
against the input of its own word. The operands pass through volatile memory and a function that is not inlined, so
nothing is folded at build time and the conversion stays between the MXCSR write and the read-back. Also checked: DAZ
and FTZ are clear at start (no fast-math start-up code), the control bits read back after each conversion are the ones
set, and every input that is not subnormal gives the same result in both modes.

Three planted faults, each a build of its own, run with every check: a DAZ-on run that leaves DAZ clear must fail
exactly the four subnormal inputs, and copies of the helper that read word 0 for both doublewords or swap them must
fail the table. (A golden value with one bit flipped is no longer a plant: it tested only the comparison in Python,
which the helper faults now cover by changing the code under test.) The program's output is parsed strictly: an empty,
unknown or malformed line, a missing start line or row, a SKIP on an x86 machine or a SKIP from only some builds is a
`SPUFESD FAIL`, as are a `$CC` that does not split (an unbalanced quote) and a compiler or program that runs past
its time limit; on a timeout the command's whole process group is stopped, so a launcher's compiler child goes too
(on Windows only the launcher itself is killed). The group is stopped the same way on a SIGINT, SIGTERM or SIGHUP to
the script (which on the last two prints `SPUFESD FAIL` and exits 1), since a command in its own session no longer gets
the terminal's signals. From before the command starts until its group has ended these signals are only noted, and the
first is raised then: one that comes as the command starts cannot leave it running, and a second one cannot spare a
process that ignores TERM the KILL. Every wait is bounded, and a process that outlives SIGKILL is reported as
`SPUFESD FAIL child <pid> did not exit after SIGKILL`, also when a signal was noted, rather than waited for, and no
further build starts. Only on a machine that is not x86, with every build skipping,
does it print `SPUFESD SKIP`. `test_exec_spu_fesd.py` covers the runner without a compiler: synthetic output from
the table, malformed output of each kind, the SKIP rules, `$CC` with a launcher or an unbalanced quote, and a fake
launcher whose compile starts a child and hangs: the check fails within its limit and neither process is left running,
also when the wait is interrupted, when the runner gets SIGTERM or SIGHUP, when a signal comes the moment the command
exists, or when a second SIGTERM comes while a launcher that ignores SIGTERM is being stopped; a stand-in for a process
that outlives SIGKILL is reported without an unbounded wait, also with two SIGTERMs during the stop, and ends the run.

### Changing the lifter

As for the PPU lifter: a change is a new patch at the end of `series.txt`, cut to the carried files, never an edit to
`ps3recomp/` alone. Build the tree into an empty folder with `pin_series.py --out FOLDER` (it refuses one that isn't
empty), copy the changed files over `ps3recomp/`, run `pinned.py --write`, and show the change's effect on each title's
SPU lift with [`lift/diff`](../diff). Whether a newer ps3recomp commit takes the series (both lifters at once) is what
[`lift/upstream/check.py`](../upstream) reports.

### Origin audit

Classes: **a** upstream ps3recomp, unchanged; **b** written in the KZ3 port (its frozen recomp port), with its own
tests; **c** carries an upstream pull request or was written after outside MIT work, credited in `NOTICE` and
[CREDITS.md](../../CREDITS.md); **L** written here.

Every added line of every patch was checked (whitespace normalised) against: every version of every `runtime/`,
`tools/` and `include/` file in upstream ps3recomp's full history (all refs); the diffs of pull requests #287, #434,
#445 and #481; Project Vekta's tree; and RPCS3's `rpcs3/` sources (GPL-2.0, as a contamination check). The patches
with pull-request code were also compared with their pull requests line by line, by similarity. The code of each
patch was also checked as 10-token runs against RPCS3, and every whole carried file line by line against RPCS3.

- No added line is found in RPCS3 and nowhere else. The 15 shared 10-token runs (in 1035, 1071, 1079, 1088, 1089,
  1131, 1132) are common idioms: a `for` loop head, `defined(__GNUC__) || defined(__clang__)`, `_mm_set_epi32`
  constants, and the ISA's `base - step * y`.
- The whole carried files share 17 lines with RPCS3: includes, `template <typename T>` lines, and four rows of the
  frsqest table. Those are the values of `spu_frsqest_fraction_lut` in RPCS3's `rpcs3/Emu/Cell/SPUThread.cpp`, in
  upstream ps3recomp since its 2026-07 estimates commit, credited in `NOTICE` (values only).
- Nothing SDK-derived or proprietary was found; no patch names another source than those above. The one RPCS3
  reference a patch named (1110: pull request #5435, read for the order of a check, no code) is credited in its row
  and in `NOTICE`.
- Upstream's own comments in the carried files name RPCS3 too. Two in `tools/spu_disasm.py` (about lines 110 and
  229) say its opcode tables were "Rebuilt from the authoritative SPU ISA opcode table (rpcs3 SPUOpcodes.h)", and 25
  other comment lines (in `spu_helpers.h`, `spu_disasm.py`, `spu_lifter.py`, `spu_context.h` and `wrap_spu_elf.py`)
  name it as a behaviour or cross-check reference. That is upstream ps3recomp's own text, carried unchanged (the two
  in patch 1000's hunks are upstream text from before PR #287). The line-by-line audit found no RPCS3 code in the
  carried files beyond instruction facts (opcode values and names, as the SPU ISA gives them) and the measured table
  values credited in `NOTICE`.

Added lines per patch: **upstream** (already in upstream history, or the pull request's own lines) / **own**
(written in the KZ3 port, or a trivial line such as a brace).

| Patch | Hunks | Files | Added lines: upstream / own | Class | Origin |
|---|---|---|---|---|---|
| 1000 restores the KZ3 helper set over upstream PR #287 (reverts its helpers, `find_spu_functions.py` and lifter lines) | 30 | helpers, find, lifter | 224 / 0 | a | Every added line is upstream text from before PR #287's merge (MIT) |
| 1017 dispatch state in the context, no emulated TLS | 2 | context | 0 / 17 | b | Written in the KZ3 port |
| 1035 hot helpers inline | 7 | context, helpers | 11 / 35 | b | Written in the KZ3 port |
| 1038 fast byte permute and FMA4 paths | 4 | helpers | 14 / 62 | b | Written in the KZ3 port |
| 1039 inline dispatch hooks | 4 | context | 17 / 34 | b | Written in the KZ3 port |
| 1040 fused multiply-add flushes subnormal results to zero | 3 | helpers | 4 / 38 | b | Written in the KZ3 port |
| 1041 shufb in host byte order | 1 | helpers | 5 / 15 | b | Written in the KZ3 port |
| 1052 atomic event status raise and acknowledge | 2 | context | 9 / 24 | b | Written in the KZ3 port |
| 1068 a 256-step post-mortem ring (diagnostic) | 3 | context | 0 / 9 | b | Written in the KZ3 port |
| 1071 exact single precision on exponent-255 lanes | 9 | helpers | 118 / 59 | c | The exact lane code is PR #287's by NoahBPeterson (MIT), upstream text since that PR merged; the lane gating is the KZ3 port's. One added line also appears in Project Vekta (MIT): the saturation guard `if (sh >= 9) return 0xFFFFFFFFu;` |
| 1079 float helpers inline; main-thread profile | 6 | helpers | 28 / 99 | b | Written in the KZ3 port |
| 1082 helper fast paths, bit-identical | 9 | context, helpers, lifter | 29 / 78 | b | Written in the KZ3 port |
| 1088 exponent-255 lane counts (diagnostic, opt-in) | 5 | helpers | 2 / 16 | b | Not named in the KZ3 pin list; 1097 needs it |
| 1089 common exponent-255 lanes resolved inline | 3 | helpers | 7 / 45 | b | Not named in the KZ3 pin list; 1097 needs it |
| 1096 direct hops between lifted functions | 9 | context, lifter | 25 / 68 | b | Written in the KZ3 port |
| 1097 cheaper job code and hop returns | 8 | context, helpers | 13 / 135 | b | Written in the KZ3 port |
| 1098 lift-time guesses for computed hops | 9 | context, lifter | 32 / 120 | b | Written in the KZ3 port |
| 1099 System V calling convention for lifted functions on Win64 | 16 | context, lifter | 7 / 43 | b | Written in the KZ3 port |
| 1100 LS range probes behind the per-function gates | 6 | context | 0 / 18 | b | Written in the KZ3 port |
| 1102 read-mostly dispatch gates in their own cache lines | 1 | context | 2 / 17 | b | Written in the KZ3 port |
| 1105 fa/fs/fm test only the result for exponent 255 | 2 | helpers | 3 / 13 | b | Written in the KZ3 port |
| 1106 a shorter odd-lane test in the fused fast path | 1 | helpers | 3 / 7 | b | Written in the KZ3 port |
| 1107 gated LS accessors out of line | 2 | context | 7 / 16 | b | Written in the KZ3 port |
| 1108 shufb with a loop-invariant control decoded once | 3 | helpers, lifter | 9 / 64 | b | Written in the KZ3 port |
| 1110 last reservation-lost check, opt-in stall snapshot | 1 | context | 0 / 8 | b | Written in the KZ3 port. RPCS3 pull request #5435 was read as a reference only (no code): it orders its GETLLAR the same way, with a last check for the event before the old reservation is replaced (`NOTICE`) |
| 1118 LS diagnostics gate | 2 | context | 0 / 12 | c | Upstream PR #445 by tekulvw (MIT), restated with the KZ3 port's names and comments |
| 1120 POSIX `_setjmp`/`_longjmp` for the runtime's jumps | 1 | context | 5 / 6 | c | The part of upstream PR #434 by tekulvw (MIT) the series lacked; 9 of its 11 lines are close to the PR's |
| 1124 dispatch cache in the context | 3 | context | 1 / 14 | c | Adapted from upstream PR #481 by tekulvw (MIT): the cache moved from a per-thread array into the context |
| 1131 SSE4.1 fi, frest, frsqest and per-lane shifts | 7 | helpers | 22 / 86 | b | Standard intrinsics; fi's `base - step * y` is the ISA's equation |
| 1132 vector multiplies, clz and logic ops | 9 | helpers | 87 / 57 | b | Standard intrinsics |
| 1133 byte-permute slow loop out of line | 2 | helpers | 3 / 9 | b | Written in the KZ3 port |
| 1134 fi's exponent-255 lanes in vector form | 3 | helpers | 1 / 19 | c | PR #287's integer fi (MIT) in vector form, written in the KZ3 port |
| 1162 SSE absdb and avgb | 1 | helpers | 2 / 5 | c | Written after Project Vekta patch 1002 (MIT): the same two SSE2 identities |
| 1166 frameless longjmp on MinGW x64 without the C runtime | 1 | context | 0 / 7 | b | The same change as patch 7066 of a sibling port by the same maintainer (as in `lift/ppu`) |
| 1167 diagnostic gates defined once, strong | 3 | context | 1 / 12 | b | Written in the KZ3 port |
| 1180 a channel sink for shadow contexts (native job verify runs) | 2 | context | 0 / 21 | b | Fields appended at the end of `spu_context` |
| 9000 "policy module" spelled out in two upstream comments | 2 | context, find | 0 / 2 | L | Written here, so the tree passes the public wording scrub; comments only |

182 hunks in all: 6 patches of class c, 1 of class a, one of class L, the rest b. Of 1979 non-blank added
lines, 691 are upstream text and 1288 the KZ3 port's.

### Not carried

- The runtime (`runtime/spu/*.c`: channels, DMA, the drain, interpreter fallbacks) and every runtime hunk of the 36
  KZ3 patches. Route B ports run no SPU emulation; the runtime parts a native port needs come with Loom's SPU layer.
- The frozen port's SPU lift driver and its RPCS3 coverage seeds (captured data stays out of player builds).

### Known gaps

- The kz3-godot pin record for the SPU lifter (m1/spu-lift-step) named 34 patches, but its file hashes are of an older
  tree (without 1180's `spu_context.h` hunk), and the series needs 1088 and 1089 before 1097 applies. This folder
  carries the frozen port's current tree, pin plus all 36 (and Loom's comment patch); ports re-pin to `PINNED.txt`
  here.
- Some comments inside the hunks (and so in the carried files) name environment variables (`KZ3_*`), probes and
  files of the KZ3 port (`tools/spu/...`, `spu_drain.c`) that are not here. They are history, kept as written because
  changing them changes the patches and the lifted output; they will be reworded at a later relift. Each patch's
  description (the text above its first hunk) is a neutral summary of what it changes and why; its origin and credit
  are in the table above and in `NOTICE`.
