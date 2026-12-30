# Changelog

All notable changes to Loom. Each public release is one commit holding a reviewed tree; from 0.2.0 that commit sits
on top of the previous release. Both are checked with [`ci/export`](ci/export).

Rows that fix a finding of the engineering review of 0.1.0 (public commit `6239108`, 16 findings reproduced with
synthetic data) carry its stable ID, `loom-6239108/F1` to `loom-6239108/F16`. [`docs/changes.json`](docs/changes.json)
lists each ID with the paths it touched, the test that covers it, its must-fail control, its status and what remains.

The short commit IDs and PR numbers in brackets are from Loom's development history. The public repository holds one
commit per release, so they don't resolve there; they are kept to trace each change.

## 0.3.0 - 2026-12-30

New options for the PPU lifter, a check for calls that a lift drops, and tools for paired timing inside one run.

**Who should update:** ports that lift PPU code or measure frame times. **The lifter pin moves**, so relift and
re-review each override row at the new pin. A port in the middle of a release can stay on 0.2.2.

### What a port will notice

- **HLE dispatch:** `pk_hle_call_ex` called before `pk_hle_freeze` now fills its miss record too, with status
  `PK_HLE_NOT_FROZEN`, the call's NID, no row and count 0, and `pk_hle_miss_text` says "NID 0x... was called before
  the table was frozen (pk_hle_freeze)". Before, the record was left as the caller had it, so a port that printed it
  read unset memory. It is no boot miss: the first-miss record and the count don't change. **port.guest's `call`**
  contract now names the callee's registers: r2 is the descriptor's TOC; r1 and r13 are those of a guest thread
  context, the calling thread's own on a guest thread, the provider's own (its own stack and thread-local block) on a
  host thread such as gcm.display's present or vblank thread. Each port tests that on its own provider.
- **lift/ppu:** an import stub lifted with `--hle-stubs` now stores r2 at r1 + 0x28 before the call by NID, as the
  original stub does (patch 3006). Before, a caller got its TOC back from an unwritten stack slot: in every caller of
  a program with more than one TOC, and with one TOC in a function that reloads it through r31. **The lifter pin
  moves** to `3d4ff96e2d9b` (from `0c6400d3c3bf`), so a port that updates relifts, and re-reviews each override row at
  the new pin. The lift changes by one line per import stub.
- **lift/ppu:** a new option of `ppu_lifter.py`, `--keep-nan-bits all|FILE` (patch 3007): a word that is no float, moved
  with `lfs` and `stfs`, keeps every bit, in every function or in those FILE names. Off by default, and then the lift is
  the same as without the patch (`lift/ppu/README.md`). The header it writes stops a `-ffast-math` build.
- **lift/ppu:** a new option of `ppu_lifter.py`, `--site-hooks FILE` (patch 3009): a native function called at a guest
  address inside a lifted function, before an instruction or in place of a straight-line range, with the context
  current at the call and read again after it. Each entry pins the input's bytes and the lifter pin id, is placed in
  every lifted body that holds its address (the lift prints how many), and is refused with its name when it cannot be
  placed as written. A body that holds a hook keeps its real CR writes and register reloads. Off by default, and then the lift is the same as without the patch (`lift/ppu/README.md`).
  **The lifter pin moves** to `273fbfcbcc0a` (from `3d4ff96e2d9b`), so a port that updates relifts and re-reviews each
  override row at the new pin.
- **lift/ppu:** a new option of `ppu_lifter.py`, `--trap-dropped` (patch 3008): a branch the lifter drops because its
  target is outside the code window calls the port's `ps3_dropped_branch(ctx, site, target, kind)` when it is reached,
  so a port can stop with a report instead of going on quietly. Off by default, and then the lift is the same as without
  the patch; the `non-code` markers are the same either way (`lift/ppu/README.md`).
- **psarc.py** holds an archive's block table in a tenth of the memory it took, and needs a sixth of it while opening.
- **lift/ppu tests:** `test_lifter_jobs.py` now checks, on every run, that a lift with every option off equals, byte
  for byte, that of the lifter with patches 3007 to 3009 taken back out. It also lifts the lifter's other inputs
  (`--overrides`, `--setjmp`, `--longjmp`, `--insn-patches`, `--names`, `--weak`, `--symbol-prefix`) at one and two
  jobs. Without a C++ compiler, `test_dropped_trap.py` still checks the lift's text.
- **capture/run.sh** waits for Xvfb's display while Xvfb is running, up to `--xvfb-wait` seconds (default 120, was a
  fixed 10 s), prints how long the wait took, and names the failure: an Xvfb that exited, or one still running without
  a display. **import_scene.py**'s Godot check waits up to 900 s (was 120 s, `timeout=`), and a Godot still running
  after that fails as `import check: Godot did not finish checking the scene ...` instead of a bare timeout traceback.
- **changes.py** fails, naming the line numbers, when CHANGELOG.md has a release heading twice (two merged pull
  requests that each add `## Unreleased` leave that) or when `## Unreleased` is not the first release heading.
- **changes.py** reads release headings and code fences as CommonMark does: a tab or several spaces after `##`, up
  to three spaces before it, and a bracketed name (`## [Unreleased]`, `## [0.2.0] - date`) no longer escape the
  duplicate and first-heading checks, and a heading-like line inside a `~~~` fence, or inside a longer backtick fence
  that a shorter run does not close, is no longer counted.
- **derive** records each input's reference and the file name its tool is given, so a renamed input file reruns
  the step even when its bytes are the same.
- **derive:** old step records (written by 0.2.0 or earlier) have no input names. A step whose old record was made
  by `adopt` keeps its adopted output: while its inputs, tools and outputs still match, the next `run` writes the
  names into its record without rerunning it and prints `named ... input names recorded for the adopted step; not
  rerun`. Every other step with an old record reruns once after the upgrade.
- **derive** refuses a linked folder inside an input or tool folder; link the folder itself as a top-level input
  instead (for a tool folder: copy the files into it, or declare the linked folder as an input of the step). Before,
  such a folder was left out of the hash. A linked folder that an earlier derive left in a step's own folder blocks
  that step and the steps that use it; `run --force` replaces the step's outputs, removing the link without
  following it.
- **devjobs bench** times each registered job body over its recorded inputs: calls, min, median and p95 per job,
  the ratio to a named baseline run, and the port's own bars (`--max-ratio`, or a `loom.job-bench-bars/1` file).
  Only exact bodies are timed. A run with no records or an empty selection fails, and a missing baseline is
  refused. A title's devjobs tool routes `bench` to `pkdev::bench_main` and adds `devjobs/pk_bench.cpp` to its
  sources. The timed calls run over flat, preallocated memory laid out from each record, so the timed span holds the
  body rather than the harness; each job's records digest is kept, and a baseline timed on another record set for a
  job is refused. A bars file's entry for a job without records fails it, and unknown bars fields are refused.
  `pk_bench.cpp` uses standard headers and `std::chrono` only.
- **port_kit's viewer**: `read_scene(path, bake_hz)` bakes glTF animations at a given rate up to 120 Hz (untrimmed,
  constant tracks removed); 0 keeps the engine's 30 Hz call, which loses keys between grid points. A regression in
  `fidelity/scene/test_anim_bake.py` shows the pose lost at 1/60 s and kept at 60 Hz, also through a saved `.scn`.
- **pack/gltf** plans one animation bake rate per GLB (`anim_plan.py`, `loom.animation-plan/1`) from its own key times
  (float32 times held to two float32 steps on long clips), and import_scene, scene_check, launch_scene and the viewer
  (`plan_rate`, `--plan`) load an animated scene at that rate. A 25 or 50 fps clip plans only with its `spindle_fps`
  hint. What the planner cannot settle (unsupported tracks, no fitting rate, malformed animation data) loads as before
  at the engine's rate, with policy `engine-default` and the reasons in the plan and scene receipts, so the default
  refuses nothing that imported before; `--anim-plan strict` refuses it. Plans name the GLB's SHA-256 and, for a planned
  rate, the version the Godot that loads it reports (`GODOT --version`, read after planning in a process group stopped
  on a timeout, SIGINT, SIGTERM or SIGHUP; compared as numbers, 4.8 = 4.8.0), so any Godot plans for itself; an
  unreadable version falls back by default. The viewer takes an `engine-default` plan on any version, and a planned rate
  only from the plan's candidates and with the planner's key-time tolerance. Loom writes no `.scn`: a port that bakes
  one rebuilds it when the GLB, the plan's policy or rate, or the engine changes.
- **Stopgap and NULL_ZERO range lists** may be as long as 65536 ranges (`PK_SG_RANGES_LIMIT`); 32 was the limit. A
  callback with more than `max` ranges writes the first `max` and returns the full number, and is called once more with
  enough room. Callbacks that never have more, or that return -1 when they do, need no change.
  - **A copy may now cross ranges that touch.** If a job may read bytes 0 to 99 and bytes 100 to 199, one read of all
    200 bytes now runs. Before, it was refused, because no single range held the whole copy. Overlapping ranges work
    the same way. A copy with even one byte outside every range is still refused.
  - `pk_stopgap` no longer has `ranges` and `nranges`. Code that calls `pk_sg_begin` itself, instead of `pk_sg_run` or
    `pk_sg_run_lifted`, now also calls `pk_sg_release`.
- **capture/ride_blocks.py** (new) compares alternating settings inside one timed run. It takes a control that the
  setting must leave alone, compares the scene load, and gives no verdict when either moves. A failed start, a late
  first sample or a run cut short is `INCOMPLETE`, never a result (`capture/README.md`).
- **localbuild/switches** (new): a register of a port's switches, stand-ins and test aids, each with an owner, a review
  date and a condition for removing it. It fails on an overdue row and prints which ones a player's build must refuse.
- **ci/guards/endcodes.py** (new) reads shell test scripts and names those that can report success after a failed test,
  or that wait for a launcher instead of the test. With `--result-file` it refuses a report without its `END` line.

### Changes

- **lift_coverage** reads every function header the lifter writes. With `--weak`, `--symbol-prefix` or the restrict
  qualifier it saw no function at all and still passed without a baseline; with `--longjmp` it missed the labels of that
  function's body. A lift without any function it can read is now an error (exit 2).
- **lift/ppu dropped_calls.py** (new): lists every branch the lifter left out of the lifted C and every import without
  a dispatch, and fails on any without an explanation. An import missing from `--hle-stubs` used to lose its calls, or
  get its stub's own code lifted, with no message.
- CI's result line names the tree it tested and, on a pull request, the head and whether that tree is the head's.
  `ci/check/sandbox_at_commit.sh` runs the sandbox check on a clean checkout and prints its commit and tree to compare.
- `ci/runner/check.sh` builds in memory, three checks at once, when the runner's container has a tmpfs at `/build`; a
  build folder that runs full fails the run by name. Without the tmpfs nothing changes.
- `nix flake check` no longer fails where the sandbox check cannot run (no user namespaces): the check's output says
  `NOT RUN` with the reason, and CI's result line names it. A skip in any other check still fails.
- **lift/upstream** (new): `check.py` reports, offline and read-only, whether a newer ps3recomp commit takes both
  carried lifters' series: it verifies the base pins, classes every listed path, replays each whole series on the
  candidate and names the first failing patch, in a stable JSON report (`loom.upstream-check/1`). No pin changed.
- **lift/imports import_status.py**: with `--promises`, a reviewed stub fails when its function promises a callback, an
  event queue message or a later result and the port's `--reviewed` file doesn't say why nothing waits for it. Loom's
  own list, `promises.json`, has 60 functions with their sources and is incomplete. Without the option nothing changes.
- `fidelity/placement`: a placement identity check. Keyed node extras (profile, container, object, part,
  occurrence) are compared with an intent frozen before export: keys, logical parents, full world matrices with the
  determinant's sign, and mesh sharing, from the raw GLB and after port_kit's viewer loads it. A collapsed keyed
  parent fails `identity_lost` unless a verified map reconstructs it. Synthetic fixtures; four planted copies.
- `pk_spu_float.h`: the hardware-exact conversions (`pk_spu_cflts_exact`, `cfltu`, `csflt`, `cuflt`), compares
  (`pk_spu_fceq_exact`, `fcgt`, `fcmeq`, `fcmgt`, denormals as zero) and quad forms (`pk_q_*_exact`, `pk_q_fma_exact`)
  are public. No default changed: the default csflt and cuflt still round to nearest, as the reference runtime does.
- `loom-6239108/F9` derive: a renamed input file reruns the step (PR #72)
- `loom-6239108/F10` derive: a linked folder inside an input folder is refused, not skipped (PR #73)
- `addons/port_kit/native/hle`: the native HLE ABI (`PK_HLE_ABI_VERSION`), a NID dispatch table and a service
  registry. Duplicates and other ABI versions are refused by name, an unresolved call returns a typed status and
  is handed to the call (`pk_hle_call_ex`) for the boot report, whose text `import_status.py` parses. The listing is
  `import_status.py`'s registry input. The flake's `hle` check runs it with sanitizers and ten planted faults.
- localbuild/repin: a read-only report of a port's gates at its current and a candidate Loom pin, with only the
  changed verdicts and counts. Nothing a gate starts outlives it, also when repin is interrupted, even twice (a
  process group and, on Linux, a subreaper; a Job Object on Windows); gates get SIGTERM and can stop their own
  helpers; an old result is set aside, so it can't stand in for a run; lists are compared entry by entry, and passed,
  skipped and failed counts in a result's strings, or in the output of a gate without a result, count as a change also
  when the gate exits 0; a gate skipping on both sides is never "no changes"; and both runs get the Loom under test in
  `LOOM_ROOT` and `PORT_KIT` (PR #69)
- **spu_fesd under x86 DAZ mode** is recorded: a new flake check, `spu_fesd_daz`, runs the carried SPU helper on
  15 edge-case singles with MXCSR's DAZ bit clear and set and asserts the measured table, so a change in how
  subnormal singles widen fails loudly. No arithmetic changed.
- `trace/service`: `service_trace.py` compares a native service trace (`loom.service/1`) with a reference recording
  of the same synthetic contract and reports the first divergence, then sorts the run as pass, static gap, observed
  blocker, contract divergence, stall or inconclusive, joined with an `import_status.py` report of the same build.
  Synthetic fixtures only; capture hooks come later.
- Weft replay (`samples/weft/test`, the flake's `replay` check): a fixed 120-tick pad fixture whose hand-written
  packets the C pad player and `port_pad.gd` must each match byte for byte, and a test-only extension variant whose
  `WeftReplayProbe.replay_step` must match the model, while the player's build is shown and audited not to hold it;
  planted faults on each side. Weft's extension registers its classes through one shared `weft_register_classes()`.
- Behaviour check, step 1: the gate core and an independent reference runner, on synthetic functions.
- `addons/port_kit/native/hle`: module needs (`pk_service_need`, `PK_SERVICE_NEED`) take another service's table at
  the freeze, and a missing, unimplemented or mismatched one makes the module's rows miss as unimplemented, naming
  it; `pk_guest.h` is the guest access service (`port.guest`: arguments, results, bounded guest memory that never
  writes part of a refused range, calls through a descriptor with at most eight arguments) with header-only
  `pk::hle::GuestCaller`, `pk::hle::GuestMem` (with `refuse` for a range already found bad) and `pk::hle::Guest`;
  `pk_gcm_display.h` is the display interface (`gcm.display` v1, no provider), whose `queue_flip` answers queued or
  queue full, any other answer reported as a fatal. The `hle` check adds a fake port, a sample module and twelve
  planted faults.
  `pk_hle_miss.service` now names the service the miss is about (a row's own service, or a module need that
  failed), no longer only the service the row names; a new miss kind, `PK_HLE_MISS_SERVICE_VERSION`, reports a
  version or table-size mismatch.
- `pk_guest.h`: `port.guest` is version 2. `gpr` also answers r1, and `pk::hle::Guest::arg(n)` / `arg32(n)` read argument
  n wherever the 64-bit PowerPC ELF ABI puts it: r3..r10 for the first eight, then the 8-byte big-endian slot in the
  caller's parameter save area at r1 + 0x30 + 8·n (the ninth at r1 + 0x70), through `mem_read`. A slot outside the
  window or past 4 GiB is a `mem` fatal naming the argument, and 0. The table's layout is unchanged; a version 1
  provider refuses r1, so a module's need for version 2 refuses it at the freeze. The `hle` check adds stack-argument
  tests, a must-fail control and seven planted faults.
- `pk_guest.h`: a `pk::hle::Guest` view takes r1 once, when it is made at the handler's entry, and `arg(n)` for n >= 8
  reads from that entry r1, so a service that calls back into lifted code (which may move the live r1) still reads
  its stack arguments from the import's caller's frame; `r(1)` stays the live register. Making a view reads r1, so
  the helper needs a version 2 provider. Both directions of a `port.guest` version mismatch are refused at the freeze
  with `PK_HLE_MISS_SERVICE_VERSION` (the registry's exact-version rule); a module names `PK_GUEST_VERSION` in its
  need, not the lowest version it uses, which a version 2 provider would refuse. The header and README say how float
  arguments count: n is a parameter save area slot, one per argument, floats included; floats in FPRs are read with
  `f(k)` (f1..f4), not `arg(n)`. The `hle` check adds tests for the entry r1, both version directions and float
  slots, and three planted faults.
- `hle`: `pk_guest.h` and `pk_gcm_display.h` include `<cstdint>` for their C++ part, so each compiles on its own
  (they failed when included first); the `hle` check compiles every hle header first in an empty file, as C++ and as
  C. `pk_guest_window_ok` refuses a range that ends past 4 GiB, even on a window larger than that, and
  `pk::hle::GuestMem`'s read, write and fill refuse it themselves before the provider sees it. Zero bytes follow one rule
  in the provider and the view: true at a valid address, a `mem` fatal at a null address or outside the window (the
  view used to answer true anywhere). A need whose slot an earlier need writes for another service, version or table
  size is refused at registration (`PK_HLE_DUP`, naming both): the later failing one used to write NULL over a slot
  whose other module's rows still ran. A provider table bigger than the need's is refused, as before, now tested.
  `pk_nid_entry` gains `miss_service`, the service a lookup's miss is about, so a failed need is named there too
  (callers rebuild on the new header). The headers say every function pointer in a service table must be set, that
  a fake provider answers `gpr(1)`, that `__builtin_trap` assumes clang, and that `flip_status` is passed on
  unchecked; `gcm.display`'s fault text now reads "a provider answers a checked request with 0 or 4". The `hle`
  check adds a TSan run of the guest units with calls racing the freeze, tests for the 4 GiB end, zero bytes, shared
  slots and the bigger table, and six planted faults.
- `hle`: a need whose module has no name (NULL or empty) is refused at registration (`PK_HLE_BAD`); one whose slot
  also clashed with an earlier need's crashed while its message was built, at static initialisation when declared with
  `PK_SERVICE_NEED`. The README says a module skips zero-length moves itself, since one at a NULL or out-of-window
  address is now a `mem` fatal. The `hle` check adds a test and a planted fault.
- `hle`: the C++ part of `pk_guest.h` and `pk_gcm_display.h` is in namespace `pk::hle` (`pk::hle::Guest`,
  `GuestMem`, `GuestCaller`, `GcmDisplay`, the `be_*` helpers), not `pk`: a port's own classes of the same names in
  namespace `pk` would share their inline members' mangled names, and the linker could keep the port's unbounded copy
  for a module's bounded call. The namespace move leaves the C ABI, `PK_GUEST_VERSION` and `PK_HLE_ABI_VERSION`
  unchanged; only C++ callers name the namespace. `pk_nid_entry` did grow in this change (`miss_service`, above), so
  callers rebuild against the new header; `PK_HLE_ABI_VERSION` versions the module and need descriptors only. A
  `pk::hle::Guest` view now also keeps r3..r10 and f1..f4 from its entry: `arg(0..7)`,
  `arg32` and `f(1..4)` answer the entry values after a call back into lifted code, which may leave others in them;
  `r(n)` and `r32(n)` stay live. The freeze refuses a need whose module descriptor has no registered rows
  (`PK_HLE_BAD`, naming the need and the module, and saying when a module of that name came from another
  descriptor; checked at each freeze and not kept, so a freeze after the rows arrive starts, while a module with no
  rows plus a need stops start-up), and registration refuses a need with table size 0. `put_str` checks its field before it makes it on
  the host. The contracts now say that `call` may change the caller's registers, that a provider may refuse the whole
  null page (`PK_GUEST_NULL_PAGE`, `pk_guest_in_null_page`), that a move is not an atomic access, which threads call
  `gcm.display`, and that the value of the flip and vblank handlers' argument is an ASSUMPTION (1 or 0). The `hle`
  check adds the namespace pair (another library's `pk::GuestMem` linked first, at -O0), tests for the entry
  registers, needs without rows (and rows that arrive late), table size 0, `put_str` and the null page, and nine planted faults, one of them
  "frozen" published before the slots, caught by TSan.

## 0.2.2 - 2026-12-28

Corrected credits for the SPU estimate tables, and a stricter public scrub. The lifters, the build kit and the native
code are those of 0.2.1, apart from comments and credits.

**Who should update:** ports that copy `pk_spu_float.h` or repeat its credit, and anyone who runs
`ci/guards/scrub.py --public`.

### What a port will notice

- **ci/guards/scrub.py `--public`** reads its private words from a file outside the tree (`--words FILE`,
  `LOOM_PRIVATE_WORDS`, else `~/.config/loom/private-words.txt`), and exits 2 without a usable one. A port that vendors
  the guard and passes `--public` writes its own list (`ci/guards/README.md`). The rule now checks file and folder names
  as well as contents.
- The flake's `tests` check no longer passes `--public`, as its sandbox has no list. Run the rule by hand before a
  release (`ci/export/README.md`, step 4).

### Changes

- **Credits:** the values of the frsqest and frest tables are those of two tables in RPCS3's
  `rpcs3/Emu/Cell/SPUThread.cpp`, which ps3recomp reproduced. `CREDITS.md`, `lift/spu/NOTICE` and the comments of
  `addons/port_kit/native/spu_rt/pk_spu_float.h` now say so. No value and no code in that header changed.
- **port_kit's viewer:** two comments about its default labels are reworded.

## 0.2.1 - 2026-12-23

A security fix for the PSARC reader, `pack/psarc/psarc.py`. Nothing else changed since 0.2.0.

**Who should update:** everyone who extracts archives with `psarc.py extract` or calls `extract()` from Python, above
all on Windows, with archives from someone else, or into a folder others can write to. Ports that only list or read
archives gain the limits on memory and time. 0.1.0 and 0.2.0 have the faults.

### Security

- **Extraction could write a file outside the chosen folder**, with the rights of the user who ran it. On Windows an
  entry name in the archive was enough. On any system a link already in the folder could lead there. `extract` now
  refuses names that Windows reads as something other than a plain file name, and writes each file first as a new one
  with a random name, never through a link that is already there.
- **A damaged or crafted archive could take far more memory or time than its size suggests**, or end in a traceback.
  What an archive claims is now checked before it is read, a block is unpacked no further than its place in the entry
  holds, an LZMA block gets at most 128 MiB, and opening takes time in proportion to the archive's size. Running out of
  memory ends with exit 2.

### What a port will notice

- **psarc.py extract** no longer loses an entry without a word: a temporary file can't take another entry's place, and
  an archive with two different names for one file is refused (exit 2). The later one replaced the earlier, with exit 0.
  On a disk that ignores case, two names that differ only in case count as one file.
- **psarc.py extract** removes the half-written file when an entry is damaged, the disk is full or the run is
  interrupted, and keeps an older file of that name.
- **psarc.py extract** refuses an entry name with a NUL byte, exit 2.
- **New limits**, each an error with exit 2: 128 MiB of memory for an LZMA block, 16 MiB for the manifest, 4,096 bytes
  for a name, and twice the block size plus 1 KiB for a stored block.
- **An archive that 0.2.0 read correctly should read the same.** 0.2.0's reader and this one were compared on the main
  data archive of one retail game (about 7 GB, 3,950 entries): `info` and `list` gave the same output, and four
  extracted files were the same. No limit was reached.

### Changes

- **psarc.py:** its tests now refuse each kind of damage for its own reason, and cover the manifest's forms, longer
  entry rows, extracted names and every command-line option.

### Known limits

- `extract` and `cat` have no limit on the total they write, and an archive can hold far more data than its own size.
  Check `list` first when you don't know where an archive comes from.
- The Windows name rules are tested as rules, under Linux, not on Windows. Python before 3.12 can't tell a Windows
  junction from a folder, so a junction already in the destination is not refused there.
- `extract` does not guard against another program that changes the destination while it runs.

## 0.2.0 - 2026-12-21

Fixes for 14 of the review's 16 findings, edge-by-edge lift coverage, exact fatal-line reading in import_status, a
pk_lzma truncation fix, the online-play guide, and checks for one-commit exports.

### What a port will notice

- **derive** refuses a step folder it did not write (a non-empty `WORK/ID` without its own marker and record) and a
  work folder that overlaps the inputs, and checks every input, tool file and tool before the first step runs: a
  missing file stops a cold build as well as a warm one.
- **derive guard and leaks** refuse a missing root, a missing `--work` and a scan that reads no files (exit 2), and
  guard needs step records unless `--marker-only` is given.
- **lift_coverage**: the exit code, the last line and the JSON's `gate.failures` always agree, and `--audit-log` needs
  all three totals; an empty or cut-off audit log fails.
- **job_status**: gate results record the build and the record set they came from. Results written by an older
  devjobs are `unbound` and must be rerun before a job counts as gated.
- **repro** fails an empty selection or a missing required output, and more than one `--include` needs `--require`
  (or `--allow-empty`).
- **The toolchain probe** exits 1 unless it verified godot-cpp's revision (a git checkout's HEAD, or the install
  stamp with the pinned archive hash).
- **pack/gltf** embeds Spindle's per-instance colours in the GLB and refuses an export whose colour file is missing
  or short.
- **lift_coverage edges**: each direct branch is classified by the functions that emitted its label. New counts
  (`unresolved`, `mid intra unverified`, `labels shared`, the jump-table counts, and `gap label cross:missing`,
  `gap label unresolved`, `gap label intra unverified`) appear in the JSON and the console line. A baseline that
  bounds `mid cross:missing` now also bounds `unresolved` and `jump-table cases unlabelled` at 0 unless it names
  them, so rerun the port's lift gate on its real lift after re-pinning.
- **import_status --fatal** reads only the fatal line's typed field (`NID 0x...` or `syscall N`, or the older
  one-field forms) and now marks syscall rows. A line with several values or none prints `FIRST FATAL unparsed` and
  marks nothing; the JSON's `fatal` object gains `syscalls` and `unparsed`.
- **pk_lzma** decodes known-size streams that stop at their compressed length without an end marker, which it
  refused as truncated before.

### Changes

- `loom-6239108/F1` derive: replace only the runner's own step folders; unique staging per run (1a74ed8)
- `loom-6239108/F2` derive: publishing keeps the last good result; restart recovers an interrupted publish (157e3dd)
- `loom-6239108/F3` derive: check every input, tool file and tool before any step runs (c973530)
- `loom-6239108/F4` derive: guard and leaks read what they are given, or refuse (7272127)
- `loom-6239108/F5` pack/gltf: embed Spindle's per-instance colours; the launcher refuses incomplete ones (e64b402)
- `loom-6239108/F6` jobprof: forward the test decrementer source through the counting io (5e5bfec)
- `loom-6239108/F7` lift_coverage: a failed audit never shows green (670275a)
- `loom-6239108/F8` job_status: count a gate only when its plain run and controls are one run (e74eb80)
- `loom-6239108/F11` fidelity: compare the exact changed fraction and mean against the limits (81880b3)
- `loom-6239108/F12` repro: an empty selection or a missing required output fails (218c845)
- `loom-6239108/F13` capture/bench_report: --require-focus needs a valid focus count (065778b)
- `loom-6239108/F14` pack/store: a rebuild repairs a damaged generation (e07367d)
- `loom-6239108/F15` localbuild/toolchain: the probe reports godot-cpp's revision only when it verified it
  (7ff0eb5)
- `loom-6239108/F16` port_kit lzma test: a driver without its status line fails with its exit code and stderr
  (cf8b14f)
- docs: online play goes through open-net's Godot add-on (0a855c3)
- ci/export: the export tree check, this changelog and the change index
- lift_coverage: classify each edge by the functions that emitted its label, so a label shared by overlapping
  functions no longer counts as a missing entry (PR #63)
- import_status: mark only the import or syscall a fatal line names in its typed field (PR #65)
- pk_lzma: a known-size stream without an end marker is not truncated (PR #66)
- ci/export: `verify_export --parent` checks an export whose one parent is the previous public release (PR #67)

## 0.1.0 - 2026-12-21

The first public release: one commit, exported from the development history. Tools for native Godot ports of
console games built on the player's machine from the player's own files: the pinned PPU and SPU lifters with their
reports and count gates, the derive build planner, the reproducible-build check, the generation store, the glTF
packer, the headless capture and fidelity tools, the toolchain without Nix, port_kit (the Godot add-on and its
native layer), and the Weft sample port.
