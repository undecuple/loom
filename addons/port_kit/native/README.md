# addons/port_kit/native: native job and platform-service code for route B ports

Plain C and C++ that a port compiles into its GDExtension or its developer tools. Nothing here models an SPU: no
SPU interpreter, channel model, MFC queue, tag groups in flight or SPURS kernel. A former SPU job becomes a function.
The one exception in shape is the stopgap adapter (below), which gives a translated job body a local-store buffer
and turns each of its DMA commands into one synchronous, allow-listed copy, until the job's native body passes its
gate.

| Folder | What | In player builds |
|---|---|---|
| `spurs/` | `pk_job.h`, the native job ABI: `pk_job_args` (key, parameter block, constant blob, scratch), `pk_job_io` (get and put as copies, big-endian CAS, event flags, successor submit, log), descriptors, the flags NATIVE, STOPGAP, NULL and TASK, and the status codes. `pk_job_registry` registers bodies once, freezes, then finds them lock-free and runs them with size checks, and holds the job profiler (off by default). Shared completion helpers: the work-counter decrement and the event-flag set | yes |
| `spurs/pk_stopgap.*` | The stopgap adapter: runs a translated SPU job body as a `PK_JOB_F_STOPGAP` body. Hand-wrapped bodies use `pk_sg_get/put/getl/putl` on an LS buffer; lifted bodies (ps3recomp SPU lifts) run through `pk_stopgap_lifted.hpp`, with the title's own `spu_rdch/spu_wrch/spu_rchcnt` forwarding to it. Every copy is checked against the job's allow-list; anything not translated is a fatal report | yes, while a job is a stopgap |
| `spurs/pk_null_zero.*` | NULL_ZERO placeholder bodies (`PK_JOB_F_NULL_ZERO`): zero the outputs the title declares for each call (a `pk_sg_ranges_fn`, every range WRITE), then run the title's completion (work counter, event flag). For jobs whose consumers need the outputs to exist before the native body is written | yes, while a job is a placeholder |
| `spu_rt/` | `pk_be.h` (big-endian loads and stores) and `pk_spu_float.h` (SPU single-precision arithmetic as native functions, bit-exact with the recomp ports' helpers, plus frsqest, frest and fi, and the hardware's own semantics as separate `*_exact` functions; build with `-ffp-contract=off`, no fast-math) | yes |
| `lzma/` | `pk_lzma`, a native LZMA decoder for .lzma "alone" streams and raw LZMA data: streaming (any input and output chunk sizes, bytes in and out reported), a dictionary limit, and failing closed with a message on anything malformed. It replaces a title's SPU decompression task outright | yes |
| `hle/` | `pk_hle.h`, the native HLE ABI: firmware import rows by NID and platform service descriptors, both versioned with `PK_HLE_ABI_VERSION`, and one typed status. `pk_hle_registry` registers them (refusing duplicates and other ABI versions), freezes, then dispatches by NID lock-free. A call without a working handler runs nothing and is kept as the first miss for the boot report. A listing feeds `lift/imports/import_status.py`. A module's needs (`pk_service_need`) take other services' tables at the freeze. `pk_guest.h` is the port's guest access service (`port.guest`: arguments, results, bounded guest memory, calls into lifted code) with header-only C++ helpers; `pk_gcm_display.h` is the display interface (`gcm.display`: flip and vblank handlers, flip status, queued flips), with no provider in Loom | yes |
| `devjobs/` | The bit-exact gate harness: `pk_jrec` (PKJREC01 job I/O records; `pkjr.py` writes them from Python), `pk_memio` (a recorded guest memory behind `pk_job_io`; a read outside it is a miss), `pk_gate` (the `devjobs` command line), `pk_bench` (`devjobs bench`: job bodies timed over their records against a baseline run), `pk_capture` (records captured from a replay run) and `capture.py` (collect, gate and shrink them) | **never** |
| `bcheck/` | The behaviour check for native rewrites of lifted PPU functions (below): the record reader and the context layout (`pk_bc.h`, `pk_bc_record.*`, `pk_bc_layout.*`), `pkbc_records.py` (writes records from Python) and `bcheck_table.py` (validates `loom.behaviour-checks/1` and compiles it for the gate). The gate's programs (sparse arena, runtime the lifted code links against, compare, table reader, command line) are in `test/bcheck/gate/`, outside the sources an extension may compile; a port builds them only into its developer tool | **never** |

## The gate

```sh
devjobs list
devjobs manifest <file.json>
devjobs gate <unit> <file.pkjr | folder>... [--control flip|noop] [--quiet] [--result-dir DIR]
```

`--result-dir` also writes each run's result as `DIR/<unit>[.<control>].json`, and `manifest` writes the registry
(`pk_jobs_write_manifest`). A result carries the counts, `pass`, `utc` and two identities that bind a plain run and
its controls into one run: `build`, the SHA-256 of the devjobs executable (read from `/proc/self/exe`, so `null`
off Linux), and `records_digest`, the SHA-256 of the record files' sorted SHA-256 lines (all files given, including
ones the noop control skips as trivial). `lift/spu/job_status.py` reads both to build the
[job status table](../../../lift/spu/README.md#the-job-status-table).

**What a gate checks:**
- It runs a native body on every record of a unit and compares every reference output byte for byte:
  - `out.mem`: every expected byte written with its value, and nothing else written;
  - `out.status` and `out.events`;
  - any other `out.*`.
- `job:<key>` runs a registered whole body over the record's `in.mem`. Other units are adapters that a title
  registers.
- One difference fails the gate, and so does an empty record set.

**Must-fail controls**, to run next to every gate:
- **`--control flip`** flips a bit of each reference, and every record must then differ.
- **`--control noop`** runs a do-nothing body, and every record not marked `meta.trivial` must differ.
- **A planted fault:** each body also has a planted fault under `-DPK_JOB_NEGCTL`, and that build must fail the gate.

**Records made from game data** (captures, or the frozen port's lifted code run off-line as an oracle) stay in the
port's ignored `local/` (or its external store). They're never committed.

**A title's devjobs tool** registers its bodies and adapters, then calls `pkdev::gate_main`. See
`test/devjobs/devjobs_demo.cpp`.

## The job bench

```sh
devjobs bench <file.pkjr | folder>... [--job KEY]... [--warmup N] [--iterations N] [--name NAME]
              [--baseline FILE.json] [--max-ratio R | --bars FILE.json] [--out FILE.json] [--quiet]
```

The bench times registered whole bodies (`job:<key>` records) off-line over their recorded inputs, so a port can show
that a native body is faster than the body it replaces. Bench the old build (a stopgap, or an earlier native body)
with `--out` into a baseline, then bench the new build with `--baseline` and the port's bar.

**What a run does, per selected job:**
- Every record runs once and is compared as the gate compares it. A job with any record that isn't EXACT is refused
  and not timed.
- Every record then runs `--warmup` untimed calls (default 3) and `--iterations` timed calls (default 20) over flat
  memory: the record's `in.mem` and `out.mem` ranges laid out once as one contiguous buffer, the recorded bytes copied
  back and the scratch cleared before each call, outside the timed span, which holds the `pk_jobs_run` call only.
  Get, put and the CAS forms are a bounds check and a copy, so the span holds the body, not the harness (the gate's
  recorded memory, a map entry per byte, would cost far more than most bodies). A timed call that leaves the
  laid-out memory or returns another status than the record's makes the job fail, not timed.
- Over all the job's samples: calls, min, median (the lower median) and p95 (nearest rank), in nanoseconds of the
  clock the output names (`std::chrono::steady_clock` by default).
- With `--baseline` (an earlier run's JSON, timed with the same clock): the ratio of the job's median to the
  baseline's median for the same key. Each job in the JSON carries `records_digest`, the digest of its own records,
  and a baseline whose digest for a job differs from this run's (another record set) is refused, naming the job.

**Bars belong to the port, not to Loom.** `--max-ratio R` holds every job to `ratio <= R`. `--bars FILE` reads the
port's file:

```json
{"schema": "loom.job-bench-bars/1", "default": 0.65, "jobs": {"00:000002": 0.5}}
```

A job with no entry takes `default`; with neither, it has no bar and its ratio is only reported. A bar needs a
baseline, and a job with a bar but no timed baseline entry fails. A job the file names that has no records fails too,
unless `--job` left it out. Fields other than `schema`, `default` and `jobs` are refused.

**Selection:** `--job KEY` (a number or `tt:llllll`, repeatable) picks jobs; without it every `job:<key>` record
found is benched. Records of other units or keys are skipped and counted.

**Output:** an `R` line per record (only DIFF and ERROR with `--quiet`), one `B tt:llllll <name> records= calls=
min_ns= median_ns= p95_ns= [baseline_ns= ratio= bar=] PASS|FAIL [why]` line per job, and last the verdict,
`BENCH PASS jobs=J calls=C clock=X` or `BENCH FAIL jobs=J failed=F calls=C clock=X (<first reason>)`. `--out` writes
`loom.job-bench/1` JSON with the run's settings (clock, warm-up, iterations), `build` and `records_digest` (as the
gate's results), each job's counts, records digest, statistics, ratio and bar, and the verdict line itself.

**Exit codes:** 0 PASS. 1 FAIL: a job refused or over its bar, no records, an empty selection, an unreadable record
file, or a result that can't be written. 2 usage: bad arguments, a bar without a baseline, both kinds of bar, a
missing or malformed baseline or bars file, a bars file with an unknown field, or a baseline timed with another
clock or on another record set for a job.

The tool routes the subcommand before calling the gate: `if (argc >= 2 && !std::strcmp(argv[1], "bench")) return
pkdev::bench_main(argc, argv);`, with `devjobs/pk_bench.cpp` in its sources. Timing on a loaded machine is noisy: give
`--iterations` enough calls, and bench the baseline and the candidate on the same machine and load. `pk_bench.cpp`
uses standard headers and `std::chrono` only (no POSIX timers or headers); the test checks its includes, but doesn't
build it with clang-cl.

## The behaviour check (gate)

The behaviour check proves a native rewrite of one lifted PPU function (a **twin**) against the lifted body. A
**record** holds one call of the function: its start state, its host calls, and the lifted body's outcome. The gate
rebuilds that start state for the twin, runs it, and compares the end state with the record. Step 1 is built: the
gate core and an independent reference runner, proven on synthetic functions only. Records from a running port, the
run level and `live` exits come in later steps (below).

```sh
bc_harness gate fn:0x%08X REC... --table ROWS --body twin|lifted|noop
           [--control flip|noop|lifted|poison|repeat] [--poison 00|ff|seed:N] [--deadline S] [--result-dir DIR]
```

`bc_harness` is a developer tool a port links from the gate sources (`bcheck/` and `test/bcheck/gate/`), its lift,
its native bodies, the native object's hash and the function table that `bcheck_table.py harness` writes (address,
symbol, lifted, host or opaque, twin). REC is a record file or a folder of `*.pkjr`. The gate runs the records in worker processes it starts with an
empty environment and replaces after a fault. It prints one line per record, then one result line:

```
R <record> EXACT
R <record> TOLERANT bcheck.float f1 ulps=1
R <record> DIFF bcheck.mem 0x00020010 lifted=00000064 native=00000063 run=4 bytes
CHECK fn:0x00010040 PASS records=6 exact=6 diff=0 error=0 tolerant=0 trivial=0
```

The check name is always the word after the verdict, and a record's path is one word (bytes up to space, DEL and `%`
as `%XX`). Exit 0 only on `PASS` or `PASS-TOLERANT`.

**Workers.** A worker reports over a channel of its own (fd 3), never its stdout: `S i` when record i of its list
starts, then exactly one verdict line for it, keyed by i. Its stdout and stderr go to the gate's stderr, so a body's
own output can't pass for a verdict. Every record file gets exactly one verdict, or the run fails
(`bcheck.gate N verdicts for M record files`). A worker that ends inside a record, by a signal or by an exit (even
`exit 0`), or that closes its channel inside a record (it is then killed), gives that record `ERROR bcheck.worker`;
one that spends more than `--deadline` seconds (default 10, at most 3600) on a record is killed and the record is
`ERROR bcheck.deadline`; a SIGSEGV sent by a process is `bcheck.worker`, not a fault. A worker that doesn't exit
within the deadline after its channel closes is killed. The next worker starts at the first record without a
verdict. A worker dies with the gate (`PR_SET_PDEATHSIG`), writes no core file, and runs under a CPU limit of the
deadline times its batch's records plus 60 s (so the limit never ends a batch the deadline allows) and, except under
ASan, a 4 GiB address-space limit. (A Windows build would use a job object with kill-on-close and the same
limits; unverified.)

`--result-dir` writes `loom.behaviour-check/1` as `<unit>[.<control>].json`, as a new file (never through a link or
over a leftover temporary file): `body` (twin, lifted or noop), the counts, `build` (the SHA-256 of the executable),
`records_digest` (as the devjobs gate), `table_digest`, the row, `lifter_pin`, `native_sha256`, `switches` (`check`
or `production`), `fpmode`, `platform` and the first differences. `refused`, `refused_by_cause` and
`label_coverage` stay empty until later steps. A result is a twin's or a control's: `--body lifted` or `noop`
with `--result-dir` and no control is refused (`FAIL bcheck.usage`). **Windows is unverified:** the gate is Linux x86-64 only, and a build
for any other platform names itself unverified in `platform`.

**The record** is a PKJREC01 file (`devjobs/pk_jrec.h`) of unit `fn:0x%08X`:

| Blob | Payload |
|---|---|
| `meta.ctx_layout` | `loom.ppu-ctx/1`: the lifter's 1,104-byte `ppu_context`, named field by field in `pk_bc_layout.cpp` |
| `meta.capture` | `key=value` lines: `source`, `case`, `lifter_pin`, `switches`, and `fpmode` (`nearest`, the default, or `zero`), which must match the entry MXCSR's rounding control |
| `meta.fpenv`, `meta.stack` | MXCSR at entry and end; the entry r1, the lowest r1 and the lowest stack address touched |
| `in.ctx`, `out.ctx` | the raw context at entry and after the drain |
| `in.mem`, `in.mem.tag` | the start value of every byte the unit or its host calls read or wrote first, with its class and `k` |
| `in.tb` | the timebase values in read order |
| `in.host.<n>` (`.ctx`, `.ret`, `.in`, `.out`) | the n-th host call: kind (syscall, import, native-bound, opaque) and target, the context at the call and after it, the bytes it read and the bytes it wrote |
| `out.mem`, `out.pending` | the final value of every byte written outside the stack window; the continuation left pending, if any |
| `meta.trivial` | 1 when a do-nothing body matches too |

`in.dev.<n>` (special addresses) is reserved: a record with one is `ERROR bcheck.record unsupported in.dev`.

The reader refuses (`ERROR bcheck.record`) a record that doesn't hold together:
- any address outside the window (step 1's limit: the low 256 MiB of the guest space), tested without wrapping;
- an entry r1 that isn't `in.ctx`'s r1 or leaves no frame header in the window; a lowest r1 above the entry or end
  r1; a lowest stack address more than 288 bytes (the ABI's protected zone) below the lowest r1, or more than 1 MiB
  below the entry r1;
- an `fpmode` the entry MXCSR doesn't round by (`nearest` is RC 00, `zero` RC 11);
- an `out.mem` byte inside the stack window the compare skips.

Step 1's limit: the lowest r1 and the lowest stack address are taken from the record as given, inside the bounds
above. The record holds no stack writes to check them against, so a record that states them too low widens the
stack window the compare skips, and a native body's stray write there goes unseen.

**Provenance.** A byte's first touch gives its class: `U` (read by the unit), `W` (written by the unit), `H`
(written by a host call first; carried in that call's `.out`), `R` (read only by host calls). `k` is the number of
host calls that had returned before the first read, or 0 when all of them were exhaustive. A `U` or `R` byte with
`k` above 0 is **held**: poison until host call `k` returns in the playback, so a read before that is `bcheck.early`,
and so is a read of an `H` byte before its call. Through a raw pointer a held byte is poison, which the poison
control catches.

**The run.** The arena reserves the 256 MiB guest window with no access and commits only the pages that hold record
bytes and the stack window (the lowest stack address minus the row's slack, up to the caller's frame header),
filling every other committed byte with the run's poison. A fault on any other page of the window is `bcheck.arena`
(the access went around the accessors); a fault elsewhere is reported as a host fault and ends that worker. The
accessors check every byte (`bcheck.miss` for one the record lacks). The twin runs, then the drain: a lifted target
runs, and a host or opaque target ends the unit with that target **pending**. Each host call is **played back**
against `in.host.<n>`: its kind and target, the argument registers its signature names, and the bytes of its
declared `in` ranges and those it was seen to read (`bcheck.host`); then its results, the volatile registers and its
`.out` bytes are applied, and held bytes with `k` = n+1 are released. FPSCR's control fields and VSCR NJ at the
call must equal the lifted body's (`bcheck.host fpscr`, `vscr.nj`): they are no result, and the copy of the volatile
registers from `.ret` would otherwise hide a change made before the call. An argument register that points into the
window without a declared range is an ERROR. Timebase reads come from `in.tb` (`bcheck.time`).

**The compare**, in order, the first difference giving the record's verdict:
1. host calls and early reads, during the run;
2. memory: every byte's final value against `out.mem` (and the start state for bytes not in it), outside the stack
   below the entry r1 and the frame-header scratch (`bcheck.mem`); under `write_set: strict` a byte written with its
   old value too (`bcheck.mem.writeset`);
3. the pending target (`bcheck.pending`);
4. the context under the row's exit policy (`bcheck.regs <field>`): `abi` compares the preserved set (r1, r2,
   r13-r31, f14-f31, v20-v31, CR2-4, LR, VRSAVE) and the row's `returns` (from r3, r4, f1-f4, v2); `strict` every
   field but CIA and the reservation; `custom` the listed fields. A pending target forces `strict`, with the stack
   between the end r1 and the entry r1. FPSCR's control fields (RN, NI, enables) and VSCR NJ always; FPSCR status and
   VSCR SAT only when the row says something reads them. CR by field, XER as SO, OV, CA and the byte count;
5. the frame header (`bcheck.frame`): the CR save at 8(r1), the LR save at 16(r1) and the parameter save area are
   scratch under `abi` and `custom`, compared under `strict`; the TOC slot at 40(r1) always;
6. MXCSR at the end (`bcheck.fpenv`).

Floats compare by exact bits. A `presentation` row may carry ULP tolerances; a record that passes only by one is
`TOLERANT` and the result `PASS-TOLERANT`, never `PASS`. A NaN payload is always `bcheck.float`. The row's
`native_sha256` must equal the linked native object's (`bcheck.drift`).

**The check table** (`loom.behaviour-checks/1`, JSON, tracked by a port) lists the rows (address, name, class,
exit, `returns`, `custom`, `stack_slack`, `write_set`, `tolerance`, `native_sha256`, `fpscr_status_observable`,
`vscr_sat_observable`) and the host-call signatures (`sys:<n>`, `nid:0x%08X`, `fn:0x%08X`: args, results, `in` and
`out` ranges, `exhaustive`; `fn:` callees are `host` or `opaque`). The row keys of later steps (`capture`,
`quality`, `opaque`, `may_write`) are refused until they are built. A row is `gameplay` unless it is `presentation`
with a non-empty `presentation_reason` saying why no gameplay code reads its result; only presentation rows take
tolerances. `bcheck_table.py check|compile|harness` refuses anything else as `TABLE FAIL bcheck.table <what>`; the
gate reads only the compiled `loom.bcheck-rows/1`.

**Controls**, each its own run and result:
- `flip` flips one bit of every location the row's policy compares, one at a time, and each must be detected
  there as a difference (`bcheck.control.flip`); a toleranced float is flipped at the lowest bit outside its
  tolerance, and a TOLERANT line doesn't count as detected;
- `noop` runs a do-nothing body; every non-trivial record must differ, and every record marked `meta.trivial` must
  match (`bcheck.control.noop`);
- `lifted` runs the lifted body as the native one; every record must be EXACT (`bcheck.control.lifted`), in both the
  check-switch and the production-switch build;
- `poison` runs the twin under `00`, `ff` and `seed:1`; the outcomes must agree (`bcheck.poison`);
- `repeat` runs the twin twice in one worker; the outcomes must agree (`bcheck.repeat`).

The native object must not read the environment or open files, nor write to a descriptor or copy one, with which it
could forge verdicts on the worker's channel, fd 3 (`nm -u`; `bcheck.contract`). The list in `bcheck_suite.py`
(`CONTRACT`) covers the C library's calls for these: `getenv` and `secure_getenv`; the `fopen`, `freopen`, `fdopen`
and `open` families; `write`, `writev`, the `pwrite` and `pwritev` families, `dprintf` and `vdprintf`; `splice`,
`vmsplice`, `tee`, `sendfile` and `copy_file_range`; `dup`, `dup2`, `dup3`, `fcntl` and `syscall`, each with its
64-bit and fortified (`__*_chk`, `__*_2`) forms. Step 1's limit: the list is open-ended, and the check reads the
object's undefined symbols, so a call through another library or a system call made in inline assembly is not seen.

**The reference runner** (`test/bcheck/bcheck_ref.py`) is the independent side of the test. It lifts the synthetic
program with the carried lifter and builds its own harness (`bcheck_ref_harness.cpp.in`): its own memory, big-endian
accessors, drain, scripted host stubs and an access log from which it derives the provenance. It includes nothing of
the gate (checked by name), checks every case against a hand-written PowerISA model, and only then writes the records
with `pkbc_records.py` (Python) for the gate's C++ reader. A bug shared by the gate and its own test would otherwise
pass unseen.

**Not built yet:** `live` exits and the liveness pass, the per-row compile-unit check, label coverage (step 2); the
capture recorder in a running port, refusal causes, walkers, `in.dev` (step 3); the raw-access lifter hook (step 4);
the run level (step 5); comparing in both float modes; guest addresses above 256 MiB; Windows.

**Deviations from the step 1 plan** (on record):
1. The C++ gate was not written strictly test-first. It was checked instead by running the whole suite with
   `compare()` stubbed out (60 of 215 checks failed, 19 plants missed) and the table tests against a stub validator
   (17 errors), then with the real code. The first round of fixes after that (record refusals, the float
   environment at host calls, the worker channel and limits, the result files) went in as two commits; their plants
   were written and run against a snapshot of the code from before those fixes, outside the repository (so not in
   its history), and committed after the fixes. Two of those fixes are covered by suite tests rather than plants: the
   result's `body` field with the `--result-dir` refusal for another body without a control, and the refusal of an
   `fpmode` the entry MXCSR doesn't round by. Later fixes have their plant or test committed with or before the fix.
2. The reference runner derives the provenance (`in.mem.tag` classes and `k`) in Python from its harness's access
   log, not in the harness.
3. `out.mem` includes the frame-header bytes the unit writes (the CR and LR save slots), which the compare then
   treats by the row's policy.
4. `layout_check` is a runtime check (a program that prints its result), not a set of static assertions.
5. `run_test.sh` wraps `bcheck_suite.py`, which keeps its object cache in its work folder and leaves that folder
   behind.
6. The sanitizer build adds `-fno-sanitize=function`: the lifter's trampoline slot calls bodies through
   `void(*)(void*)` by design.
7. The twin that passes only against check-switch callees is approximated with `vm_inline_ok`.
8. `twins.o` is compiled once, with the check switches, and linked into both builds (one native hash).
9. `bcheck_table.py check` accepts `native_sha256: "auto"` (a test that hashes its own object); only `compile` needs
   `--native`.
10. MXCSR is compared whole at the end, its exception flags included.

## Record capture and shrinking

Records can come from a run of the port itself. A developer build captures job calls during a **replay run**, with
the body it runs today (a stopgap, or the frozen port's code as an off-line oracle) as the reference. Then the
native bodies are gated on every captured call, and each record that fails is cut down to what the failure needs.

Loom has no replay runner. A port drives its own developer build through a scene or a recorded input, and calls
`pkdev::capture_job` in place of `pk_jobs_run` for the jobs it captures:

```cpp
std::string path, err;
int status = pkdev::capture_job(key, &args, &io, "local/capture/run1", &path, &err);  /* the body's status, as before */
```

**What a captured record holds** (`devjobs/pk_capture.h`), as unit `job:<key>`:
- `in.params` and `in.consts`;
- `in.mem`: every byte the call touched, as it was before the call. That covers bytes it read, and the old value of
  every byte it wrote or swapped, so a body that writes and then reads back sees its own write on replay;
- `out.mem`: every byte it wrote (puts and stored CASes), with its final value;
- `out.status` and `out.events`.

The call runs through a recording copy of the io table (NULL members stay NULL), and the record goes into the
folder as `job_<tt>_<llllll>-<hash>.pkjr`, so identical calls give one file. A capture never changes what the run
does: the status is the body's, even when the file can't be written.

**Then, off-line:**

```sh
python3 addons/port_kit/native/devjobs/capture.py run local/capture/out local/capture/run1 local/capture/run2 \
    --devjobs build/devjobs [--unit job:200] [--no-shrink] [--max-tries 4000]
```

- **collect** copies every `*.pkjr` under the run folders to `OUT/records/<unit>/`, keeping identical records once.
  A file that isn't a record stops it (exit 2) before anything is copied.
- **gate** runs `devjobs gate` per unit (with `--result-dir OUT/results`, for the job status table) and reads each
  record's verdict.
- **shrink:** each failing record is shrunk into `OUT/shrunk/<unit>/`. The failure must stay exactly as it was: the
  same verdict, and the same first difference or error.
  - First whole blobs go (notes, `in.consts`, whole memory segments), then `in.mem` bytes, by halving ranges down
    to single bytes.
  - A body that reads a removed byte gets a miss, which is a different failure, so every byte it reads stays.
  - Input values are never changed, because the reference outputs were made from them.

  The result is the smallest record on which the native body still fails the same way, marked
  `meta.shrunk_from`. The tool re-checks it before writing it.

`OUT/capture.json` (`loom.capture-gate/1`) lists every record's verdict and each shrink: bytes and blobs before and
after, and the gate runs used. The last line is `CAPTURE PASS records=N units=U` or `CAPTURE FAIL records=N exact=E
failing=F shrunk=S`. Exit codes: 0 all exact, 1 any failing, 2 bad usage or a bad record. Captured records hold game
bytes, so `OUT` stays in the port's ignored `local/` folder.

## The stopgap adapter

A translated SPU job body may run as a plain function until its native rewrite passes its bit-exact gate. The
adapter (`spurs/pk_stopgap.h`, whose header comment lists every channel and command) is the only thing such a body
reaches. It is a narrow form, widened by interface decision 18 and its lock-line follow-up, and everything in it is
synchronous:

- **DMA:** an MFC GET or PUT (fenced and barriered forms alike) is one copy through `pk_job_io`, done at once. List
  commands copy element by element (CBEA list layout and LS stepping); each element is checked on its own. BARRIER,
  EIEIO and SYNC do nothing.
- **Tag and list-stall status** reads answer the constant "complete" (`0xFFFFFFFF`). Tag mask and tag update writes
  are accepted and ignored. No channel state is kept beyond the operands of the next command.
- **Allow-list:** the descriptor's static ranges, intersected with the ranges an optional callback derives from the
  parameter block, each with read and write rights. A copy outside it fails the job with `PK_JOB_EIO` and the log line
  `stopgap <name>: get 0x... size ... outside allow-list (read)`. The job manager treats any non-OK status as fatal.
  `PK_STOPGAP_TRACE=1` logs the effective list once per job key.
  - **Every byte of a copy must be allowed.** Ranges that overlap or touch count as one, so a copy may cross from one
    into the next. Read and write are looked up on their own.
  - **A list may be long** (a job over an array names one or two ranges per object). The callback is first offered
    room for 32 (`PK_SG_MAX_RANGES`). If it has more, it writes the first 32 and returns the full number, and is
    called once more with enough room. A callback that returns -1 instead is refused, as before.
  - **The limit** is 65536 ranges (`PK_SG_RANGES_LIMIT`), the words of a local store. A longer list, or a second
    answer larger than the first, is refused by name before the body runs.
- **Decrementer:** `SPU_RdDec` reads a host count at the SPU timebase (79.8 MHz), from a steady clock started
  for each call. It counts down from `0xFFFFFFFF` and wraps, like the hardware decrementer, so SPU code's
  "start - now" gives the elapsed ticks. `SPU_WrDec` and channel 69 (the bookmark channel) are accepted and ignored.
  `SPU_RdMachStat` reads 0.
- **Test decrementer source (test builds only).** A replay can serve the decrementer values a capture read, so wait
  loops that time out on the decrementer take the same turns as in the capture.
  - **The io:** `pk_job_io` has two optional callbacks, `dec_read` (the value of one `SPU_RdDec` read) and
    `dec_write` (each `SPU_WrDec` value).
  - **Test builds only:** the stopgap honours them only when `pk_stopgap.cpp` is built with `-DPK_SG_TEST_DECREMENTER`.
    In any other build, an io with either one set fails at the start with a named fatal (`a test decrementer source is
    set on the io, but this build is not a test build (PK_SG_TEST_DECREMENTER)`).
  - **What a record holds:**
    - `in.dec`: the values the reads returned, u32 little-endian, in read order;
    - `meta.dec_writes`: pairs of u32 little-endian (the number of reads made before the write, the value written).
  - **Replay:** the gate serves `in.dec` through MemIo (`set_decrementer`). A record without `in.dec` runs on the host
    clock, as before.
  - **Named differences** (each one is a gate error):
    - a read past the captured ones;
    - a write whose value or position differs, or which the capture doesn't have;
    - captured reads or writes the call left unused.
  - **Capture:** the capture wrapper (`pk_capture`) passes a source through and records its reads and writes.
- **Lock-line atomics:** GETLLAR copies the aligned 128-byte line into LS and keeps it as the reservation snapshot.
  Every PUTLLC runs under its line's **stripe** (below). It fails (atomic status bit `1`) without a reservation on
  that line, or when the guest line no longer equals the snapshot. Otherwise, by what changed against the snapshot:
  - **nothing:** success;
  - **one 32-bit word:** stored with `io->atomic_cas_be32`;
  - **words inside one aligned doubleword** (an 8-byte job header): stored with `io->atomic_cas_be64`, one 64-bit
    CAS, like a PPU `stdcx`;
  - **more than one doubleword** (a job list filling several slots, or a longer writer): each changed doubleword is
    stored with `io->atomic_cas_be64`, in address order.

  A CAS that sees another value before anything was stored is a lost reservation (status `1`), and nothing is stored.
  After a doubleword was stored it is a **fatal report** (`PK_JOB_EPROTO`, naming the key and the doubleword): some
  writer skipped the stripe, and the doublewords already stored can't be taken back safely. An io without
  `atomic_cas_be64` is fatal for anything beyond one word.

  `MFC_RdAtomicStat` returns the pending bits (`spu_mfcio.h`: PUTLLC failed `1`, PUTLLUC `2`, GETLLAR `4`) and clears
  them. A read with nothing pending is fatal, because the hardware would stall for ever. PUTLLUC and PUTQLLUC stay
  fatal. With `PK_STOPGAP_TRACE=1`, each call logs its stored PUTLLCs by class (none, word, doubleword, line) and its
  failed ones.
- **Line stripes** (`spurs/pk_lockline.h`): 256 host mutexes; a 128-byte line maps to one by a fixed hash of
  `EA >> 7`. All-or-nothing holds against everyone who takes the same stripe:
  - the stopgap takes it around each PUTLLC (the line compare and the stores);
  - **a port's PPU runtime takes it around the compare-and-swap of every `stwcx` and `stdcx`** (not across
    `lwarx`..`stwcx`);
  - **a reader that must see a multi-doubleword update whole** (a consumer reading or clearing several job slots of
    one line) takes it around its reads and writes.

  A reader that doesn't lock never sees a torn doubleword, because each one is stored by one 64-bit CAS. It may see a
  multi-doubleword update part done. Lock order: hold at most one stripe at a time, never nested, and do nothing but
  that line's memory accesses while holding it. A nested acquire, or a release of a stripe the thread doesn't hold, prints a named message and traps (`__builtin_trap`; no libc abort or exit reference).
- **The print port:** `SPU_WrOutMbox` (data1), then `SPU_WrOutIntrMbox` (port << 24 | data0), then `SPU_RdInMbox`,
  which answers 0. Each print is one log line with the job, its key as `tt:llllll`, the port, data0 and data1. Any
  other order, a mailbox read outside that exchange, or an exchange left unfinished at the end of the call is fatal.
- **Everything else is a fatal report** naming the job and the channel or command: signal notify, events and
  interrupts, PUTLLUC and PUTQLLUC, SNDSIG, stall acknowledgement, a list element with stall-and-notify set, and
  unknown channels or commands. If a job needs one of these, that is a reason to write its native body first, not
  to widen the adapter.

A lifted body is entered through `pk_sg_run_lifted<Ctx>`, templated on the lifter's context type, which needs an
`ls` array. A fatal report leaves the lifted code at once by `longjmp`. The title writes the three channel functions
once (see the header of `pk_stopgap_lifted.hpp`); this folder never links an SPU runtime.

**Every stopgap job is temporary.** It is registered with `PK_JOB_F_STOPGAP`, and its stopgap entry is deleted when
its native body passes the devjobs gate. `pk_jobs_list_flags(PK_JOB_F_STOPGAP, ...)` lists what is left, for boot
reports, and that list must be empty before a port's whole-campaign milestone closes. A
title's link guard should allow the adapter's symbols only in its listed stopgap units.

## The LZMA decoder

`lzma/pk_lzma.h` decodes LZMA as titles store it: an alone stream (1 properties byte, a u32 LE dictionary size, a
u64 LE uncompressed size with all ones meaning unknown, then the data), or raw LZMA whose properties come from a
container (`pk_lzma_new_raw`).

```c
pk_lzma* d = pk_lzma_new(0);                          /* the dictionary limit: 0 means 64 MiB */
size_t in_len = n_in, out_len = n_out;                 /* available on entry; read and written on return */
int r = pk_lzma_decode(d, in, &in_len, out, &out_len, /* finish = this is the last input */ 1);
/* PK_LZMA_MORE: call again; PK_LZMA_DONE: the stream ended; < 0: an error, see pk_lzma_message(d) */
pk_lzma_free(d);
```

`pk_lzma_decode_all` does a whole stream in memory in one call.

**Streaming:** feed any amount of input and output space per call. Bytes after the end of the stream are handed
back, not read, and `pk_lzma_total_in` is then the stream's exact length.

**It fails closed:** the result is an error with a message (what was wrong, at which output offset), never silent
output, when:
- the properties byte is above 0xE0;
- the dictionary is above the decoder's limit;
- the range coder doesn't start with a zero byte, or isn't clean at the end marker;
- a match reaches past the declared dictionary or before the start of the output;
- the data continues past the declared size, or ends before it;
- the input ends inside the stream.

With an unknown size, the end marker is required. With a known size, an end marker is allowed after the last byte,
and a stream may also simply stop at its declared size, with no end marker: its last symbols can decode from the bytes
the range coder already holds, so the input may run out a few output bytes before the size is reached. Truncation is
judged only by a real read past the end of the input, never by the input being used up early.

**Origin:** written for Loom from the format's public description, the LZMA specification in the LZMA SDK (public
domain). No decoder code is taken from the SDK or any other implementation.

## The job profiler

The registry can count, per job key and per frame, what each job costs. It is off by default, so a player build
pays one relaxed atomic load per job call.

```c
pk_jobprof_start(0);                     /* or pk_jobprof_start_from_env(): PK_JOB_PROFILE=1, or a frame count */
uint64_t queued = pk_jobprof_now_ns();   /* the manager, when it queues a job */
pk_jobs_run_queued(key, &args, &io, queued);   /* on a worker; pk_jobs_run counts the same, without a wait */
pk_jobprof_frame_end();                  /* at the frame's sync point, once its jobs are done */
pk_jobprof_write("local/jobs/profile.json");
```

**Per key and frame,** a profiled call adds:
- `calls`, and `errors` (calls that returned anything but `PK_JOB_OK`, refused parameter blocks included);
- `time_ns`, the time in the body, and `max_ns`, the longest call;
- `bytes_in` and `bytes_out`, what the body read with `io->get` and wrote with `io->put` (failed copies not counted);
- `atomics`, the body's CASes and event-flag sets;
- `wait_ns`, the time from `queued_ns` to the body's start: the job's wait in the thread pool.

The native job manager (`spurs/pk_job_manager.h`) doesn't exist yet. Until it does, `wait_ns` is filled only by a
caller that passes the time it queued the job.

**How it counts.** The body runs through a counting copy of the io table. Every member is forwarded, and a NULL
member stays NULL, so bodies that test for `submit` or `atomic_cas_be64` see what they would without it. Each
forwarded call reaches the caller's own callback with the caller's own `user` pointer and returns its result
unchanged. This includes the test decrementer source (`dec_read`, `dec_write`), so a profiled replay serves the same
captured reads as an unprofiled one, and a player build still sees a supplied source and refuses it. Counters
are relaxed atomics, one slot per registry position, so only calls on a frozen registry are counted. Calls for an
unregistered key are never counted.

**Frames.** `pk_jobprof_frame_end` closes the open frame into a history of `max_frames` frames (default 3600),
dropping the oldest. A frame with no calls is kept, with no rows. `pk_jobprof_row_get` reads one kept row, for an
in-game overlay or a test.

**The dump** (`pk_jobprof_json`, `pk_jobprof_write`): JSON with the schema `loom.job-profile/1`:
- the registered jobs (key, name, image, flags);
- `max_frames`, `frames_kept` and `frames_dropped`;
- the frames, each `{"frame": N, "jobs": [{"key": "tt:llllll", "calls", "time_ns", "max_ns", "bytes_in",
  "bytes_out", "atomics", "wait_ns", "errors"}]}`.

It holds key numbers, job names and counts only. A port writes it into its ignored `local/` folder.

**The reader:** [`lift/spu/job_profile.py`](../../../lift/spu/README.md#job-profiles) sums the frames and prints
the top jobs by time, calls, bytes, wait, longest call or errors.

## NULL_ZERO placeholders

Some jobs' consumers only need the outputs to exist, as zeros, before the job's native body is written: audio
mixers at a first milestone, for example. Such a job is registered as a NULL_ZERO placeholder:

```c
static int outputs(const pk_job_args* a, pk_sg_range* out, size_t max);   /* from a's parameter block; -1 = refuse */
static int complete(const pk_job_args* a, const pk_job_io* io);          /* e.g. pk_job_counter_dec + pk_job_event_set */
PK_NULL_ZERO_JOB(k_mixer, KEY, "Snd.Mixer", "job_203", PARAMS_SIZE, outputs, complete);
pk_nz_register(&k_mixer, &k_mixer_nz);
```

Each call:
1. gets the output ranges from `outputs`;
2. refuses, with `PK_JOB_EINVAL` and before writing anything, a refused parameter block, more than 65536
   ranges (`outputs` is asked as the stopgap's callback is, with room for 33 first), a range without `PK_SG_WRITE`, or
   a range that wraps;
3. writes zeros with `io->put` in 4 KiB chunks, inside those ranges only;
4. returns `complete`'s status.

The body reads no guest memory itself. Registration refuses a missing `outputs` or `complete`, because a job that
never completes hangs the title, and a job without the flag. Every report names the job and its key as `tt:llllll`.

Like stopgap jobs, NULL_ZERO jobs are temporary. `pk_jobs_list_flags(PK_JOB_F_NULL_ZERO, ...)` lists them for boot
reports, each entry is deleted when the job's native body passes the devjobs gate, and
`pk_jobs_count_flags(PK_JOB_F_PLACEHOLDERS)` (stopgap and NULL_ZERO) must be 0 before a port's whole-campaign
milestone closes. `PK_JOB_F_NULL` (completion only, no outputs) is unchanged. The
[job status table](../../../lift/spu/README.md#the-job-status-table) checks all three kinds against the title's
allow file at build time.

## Hardware-exact SPU float functions

`pk_spu_float.h` has two families. The defaults (`pk_spu_fa`, `pk_spu_csflt`, `pk_spu_fcgt` ...) reproduce the
reference runtime the gates compare against, which uses the host's IEEE operations and recomputes only exponent-255
lanes by the SPU's rules. The `*_exact` functions follow the SPU's own rules on every lane, for a native body whose
reference is the hardware:
- every conversion truncates, and results saturate at the largest magnitude;
- exponent 255 is an ordinary binade, with no Inf or NaN;
- a denormal input is zero, and a result below exponent 1 is 0.

| Function | What it is |
|---|---|
| `pk_spu_fa_exact`, `pk_spu_fm_exact`, `pk_spu_fma_exact(x, y, z, negp, negc)` | add, multiply and fused multiply-add, truncated |
| `pk_spu_cflts_exact(a, i8)`, `pk_spu_cfltu_exact(a, i8)` | float to s32 or u32 of a * 2^(173-i8), toward zero, saturating |
| `pk_spu_csflt_exact(a, i8)`, `pk_spu_cuflt_exact(a, i8)` | s32 or u32 to float of a * 2^(i8-155), truncated to 24 significant bits |
| `pk_spu_fceq_exact`, `pk_spu_fcgt_exact`, `pk_spu_fcmeq_exact`, `pk_spu_fcmgt_exact` | compares (the last two of magnitudes), an all-ones or all-zero mask |
| `pk_spu_fi_exact` | fi's equation, computed exactly and truncated |
| `pk_q_*_exact` | each of the above on four lanes; `pk_q_fma_exact` takes `negp` and `negc` as words |

They are the internal exact lanes under public names, and the defaults use them only on exponent-255 lanes. Where
the two families differ:
- **csflt and cuflt:** the defaults round to nearest. On random words at scale 155 they differ from the exact ones on
  about half of all inputs;
- **cflts and cfltu:** the defaults scale a denormal input (2^-149 at i8 = 0 gives 2^24), where the exact ones read
  it as 0. On normal inputs below exponent 255 the two agree;
- **the compares:** the defaults order a denormal as nonzero. The exact ones compare it as zero, so +0, -0 and every
  denormal are equal. Without denormals the two agree;
- **fa, fm and fma:** the defaults round to nearest, as the reference runtime does.

Only the low 8 bits of `i8` count. The ISA defines cflts and cfltu for `i8` 46..173 and csflt and cuflt for
28..155; outside those ranges the functions extend the same formula. No default changed when the exact
functions were made public. Switching a job from one family to the other changes its reference, so it is a
decision for the port, not a fix.

## SPU estimates (frsqest, frest and fi)

`pk_spu_float.h` has the SPU's reciprocal square root estimate, its reciprocal estimate and their interpolation, for
native rewrites of job bodies that use them (such as an audio job's levels and parameter stages):

| Function | What it is |
|---|---|
| `pk_spu_frsqest(x)` | The base and step word. Its 64 fractions are RPCS3's values: the ISA doesn't give the table (see below) |
| `pk_spu_frest(x)` | The reciprocal estimate's base and step word. Its 32 fractions are RPCS3's values too |
| `pk_spu_fi(a, b)` | The interpolation as the reference runtime computes it, which is what the gates compare against |
| `pk_spu_fi_exact(a, b)` | The ISA's equation computed exactly and truncated. The reference uses it on exponent-255 lanes |
| `pk_q_frsqest`, `pk_q_frest`, `pk_q_fi`, `pk_q_fi_exact` | The same on four lanes |

**What the ISA gives.** The SPU ISA (v1.2, "Floating Reciprocal Absolute Square Root Estimate", "Floating Reciprocal
Estimate" and "Floating Interpolate") specifies:
- frsqest's and frest's result format: sign, biased exponent, a 13-bit base fraction and a 10-bit step fraction;
- fi's equation: `(1.Base - 0.000Step * Y) * 2^(E-127)`, with Y taken from the low 19 bits of the first operand.

It calls both table lookups, but doesn't give the tables.

**Where the tables come from.** frsqest's 64 entries and frest's 32 are the values of
`spu_frsqest_fraction_lut` and `spu_frest_fraction_lut` in RPCS3's `rpcs3/Emu/Cell/SPUThread.cpp` (GPL-2.0; credited in
[CREDITS.md](../../../CREDITS.md)), as ps3recomp carries them. They were read here by calling a runtime that carries
them and reading its results. No other part of RPCS3 was taken.

| | frsqest | frest |
|---|---|---|
| Entry *i* read from the input | `0x3F000000 \| i << 18` | `0x3F800000 \| i << 18` |
| Index | the input's lowest exponent bit and its top five fraction bits (bits 18-23) | the input's top five fraction bits (bits 18-22) |
| Result exponent | `(380 - e) >> 1` for input exponent e, or 255 when e is 0 | `253 - e`, clamped at 0 (e >= 253 gives exponent 0, the fraction kept) |
| Sign | always 0 | the input's |
| e = 0 (zero or denormal) | exponent 255, the table's fraction | the sign \| `0x7FFFFFFF` |

**How the reference's fi rounds.** Below exponent 255, it subtracts step × Y from the base in single precision,
rounding the product and the difference each to nearest. The step takes the base's sign only when the base compares
below zero, so a -0 base keeps a positive step. The exact form differs from it on about 1% of ordinary inputs, so
the gates need `pk_spu_fi`.

**Checks.** The unit tests check:
- the ISA's own accuracy statement for its frsqest, fi and Newton-Raphson sequence, within 1 ulp of 1/sqrt(x), on
  every input in [0.5, 2) and 64 from each other binade;
- its two statements about zero inputs;
- three hashes of the reference's own results over fixed sweeps (`estimate_sweeps.h`);
- plants: a flipped step or base bit in a table entry must change both hashes, a large error must break the
  accuracy statement, and `pk_spu_fi_exact` must not pass as the reference's fi.

For frest they check:
- known values: 1.0, -1.0 and 2.0, the index bits, exponents 1 and 252, the clamp at 0, the e = 0 results, the sign
  and the four-lane form;
- two hashes of the reference's results over fixed sweeps: frest itself, and fi(x, frest(x));
- accuracy on sampled inputs (every 16th input in [1, 2) and 64 from each other binade below 253): fi(x, frest(x))
  within 2^-12 of 1/x, and one Newton-Raphson step within 1 ulp of 1/x rounded to nearest;
- plants: a flipped step or base bit in entries 0, 15 and 31 must change both hashes, a large error in one entry must
  break the accuracy check, and four wrong rules (exponent 254 - e, no clamp, the sign dropped, e = 0 through the
  ordinary rule) must each change the frest hash.

`test/devjobs/estimates_oracle.sh TREE` compares Loom's functions with a reference runtime's, as black boxes. TREE is
a ps3recomp tree with a patch series applied. The flake's `estimates_oracle` check runs it on every change against
Loom's carried SPU lifter tree, [`lift/spu/ps3recomp`](../../../lift/spu/ps3recomp) (the pin and patch series), so
the carried helpers and `pk_spu_float.h` can't drift apart. A developer can still pass a port's own patched tree. It
checks:
- frsqest's 64 entries;
- frsqest on all 2^32 inputs;
- fi(|x|, frsqest(x)) on all 2^32 inputs;
- frest's 32 entries;
- frest on all 2^32 inputs;
- fi(x, frest(x)) on all 2^32 inputs;
- fi on 2^28 random pairs, and 2^26 each with exponent 0 and 255;
- the recorded hashes.

It prints counts and hashes only and takes one to three minutes on one core. A wrong table entry on either side
(planted in `pk_spu_float.h`, or in the carried `spu_helpers.h`) fails it.

## The HLE dispatch table and services

`hle/pk_hle.h` is the native HLE ABI: what a port gives Loom so that the lifted code's firmware imports reach native
handlers. The lifter turns each import stub into one call by NID, and the port's runtime passes it to `pk_hle_call`.
Nothing here runs guest code. A handler is a host function over the guest register block, which Loom never looks
inside (`pk_guest_ctx`, defined by the port). Every handler is defined with exactly the type `pk_nid_fn`, taking
`pk_guest_ctx*`, and converts the pointer to the port's own context inside. A function of another type cast to
`pk_nid_fn` would be called through a cast function pointer, which is undefined behaviour (UBSan's
`-fsanitize=function` reports it).

```cpp
static void demo_sum(pk_guest_ctx* c);                         /* reads its arguments, writes its result */
static const pk_nid_row k_rows[] = {
    {0x00000001, "demo.Sum", demo_sum, "demo.math", 0},         /* NID, name, handler, service, flags */
    {0x00000002, "demo.Todo", nullptr, nullptr, 0},             /* declared, not implemented yet */
};
PK_NID_MODULE(demo, "demo", k_rows);                             /* registered at static initialisation */
static const pk_service_desc k_math = {PK_HLE_ABI_VERSION, "demo.math", 1, PK_SERVICE_NATIVE, &k_ops, sizeof k_ops};
PK_HLE_SERVICE(math, k_math);

char err[256];
if (pk_hle_freeze(err, sizeof err) != PK_HLE_OK) { /* start fails; err names the refused row or service */ }
pk_hle_miss miss;
int r = pk_hle_call_ex(nid, ctx, &miss);                         /* from the import stub */
if (r != PK_HLE_OK) { /* fatal: pk_hle_fatal_kind(r), and pk_hle_miss_text(&miss, ...); a call before the freeze
                         is PK_HLE_NOT_FROZEN, and miss says so */ }
```

**Rows and services:**
- A module (`pk_nid_module`) is a named set of rows. A service (`pk_service_desc`) is one platform service, by name,
  with its own interface version, its state and its function table with that table's size. The states are
  `PK_SERVICE_NATIVE`, `PK_SERVICE_STUB` (reviewed fixed answers) and `PK_SERVICE_UNIMPLEMENTED`.
- A row may name its service.
- Both descriptors carry `abi = PK_HLE_ABI_VERSION`. It goes up when a descriptor's layout or meaning changes.
- `pk_service_ops(name, version, size, &ops)` hands out a service's table only when the version and the size are the
  caller's, exactly: a bigger table is refused as a smaller one is. The registry checks only the size, so every
  function pointer in a service's table must be set.

**Refusals,** each with a typed status and a message:
- a second row for one NID, in the same module or another, names both rows (`PK_HLE_DUP`), and so does a service
  name given twice. NIDs are unique over all modules;
- a need whose slot an earlier need already writes, but for another service, version or table size (`PK_HLE_DUP`,
  naming both needs). The two would get different answers at the freeze, and the later one's NULL would land on a
  slot whose other module's rows still run. Needs that share a slot with the same request are fine;
- a descriptor of another ABI version (`PK_HLE_ABI`);
- a missing name, a row count without rows, an unknown flag or state, or a table without its size (`PK_HLE_BAD`);
- registration after the freeze (`PK_HLE_FROZEN`).

A refused module registers none of its rows. The first refusal is also kept, and `pk_hle_freeze` returns it
whenever it is called:
- a registration made at static initialisation, where no one reads its result, still fails start;
- a registration refused after the freeze (a library loaded late, say) shows at the port's next `pk_hle_freeze`, as
  `PK_HLE_FROZEN` naming the module or service. The table stays frozen and in use.

**Calls.** After the freeze, lookups and `pk_hle_call` are a lock-free binary search. A call either runs its row's
handler and returns `PK_HLE_OK`, or runs nothing, leaves the register block untouched and returns:
- `PK_HLE_UNKNOWN_NID`: no row for the NID;
- `PK_HLE_UNIMPLEMENTED`: the row has no handler, or its service isn't registered or is registered as unimplemented.

There is no default answer. `pk_hle_call_ex` hands the call its own miss (`pk_hle_call` is the same without it), and
the boot report names that one. The port then stops with its fatal line,
`[<title>] FATAL import-unresolved on guest thread '<t>': <text>`. The kind comes from `pk_hle_fatal_kind` and the
text from `pk_hle_miss_text`. Every text starts with `NID 0x` and the NID's eight hex digits, the field
`import_status.py` reads from a fatal line:
- `NID 0x00000009 has no row`;
- `NID 0x00000004 demo.Todo (module demo): the row has no handler`;
- `NID 0x00000003 demo.Open (module demo): service demo.fs is not registered`;
- `NID 0x00000010 other.Read (module other): service other.io is unimplemented`.

`pk_hle_first_miss` is a process-wide convenience only: the first miss in time from any thread since the freeze or the
last `pk_hle_clear_first_miss`, with a count of all of them. With several threads, or a second run in one process,
it may be another call's miss, so a boot report doesn't use it. `pk_hle_clear_first_miss` starts a new run.

`pk_nid_lookup` says what a call would do without making it: `PK_HLE_OK` when the handler would run,
`PK_HLE_UNIMPLEMENTED` for a row that can't run (the entry's `why` says which kind, and `miss_service` the service
the miss is about: the row's own, or a needed one that failed), or `PK_HLE_UNKNOWN_NID`. `pk_nid_at` fills the same
fields. The listing still shows only a row's own service.

**The listing.** `pk_hle_registry_json(title, ...)` and `pk_hle_write_registry(title, path)` list every service by
name and every row by NID as `loom.import-registry/1`. That is the `--registry` input of
[`lift/imports/import_status.py`](../../../lift/imports/README.md). The output doesn't depend on the order of
registration. A row's status is one of:
- `native`;
- `reviewed-stub`: a `PK_NID_F_STUB` row, or a row of a stub service;
- `unimplemented`;
- `service-missing`.

import_status accepts only the first two, so a listing with gaps fails there before any run. The listing holds NIDs
and names only. `pk_hle_write_registry` writes `path`.tmp first; when that fails, an older listing stays as it was.

**Services a module needs.** A generic module can't see the guest: the register block is the port's. It reaches
the guest, or the port's display, through a service's table, which it declares as a need:

```cpp
static const void* g_guest;                                      /* filled at the freeze */
static const void* g_display;
PK_NID_MODULE(conv, "demo.conv", k_rows);
PK_SERVICE_NEED(conv_guest, conv, PK_GUEST_SERVICE, PK_GUEST_VERSION, sizeof(pk_guest_ops), g_guest);
PK_SERVICE_NEED(conv_display, conv, PK_GCM_DISPLAY_SERVICE, PK_GCM_DISPLAY_VERSION, sizeof(pk_gcm_display_ops),
                g_display);

static void set_src(pk_guest_ctx* c)
{
    pk::hle::Guest g(g_guest, c);                /* first: never NULL when a row runs; takes the entry registers */
    uint8_t b[16];
    if (!g.mem().read(g.arg32(0), b, sizeof b)) return g.ret_s32(ERR); /* refused: the port's fatal report */
    pk_flip_resc_source src{pk::hle::be_load32(b), pk::hle::be_load32(b + 4) /* ... */};
    const int q = pk::hle::GcmDisplay(g_display).queue_flip(pk::hle::GcmDisplay::resc_source(src), g);
    g.ret_s32(q == PK_DISPLAY_OK ? 0 : q == PK_DISPLAY_QUEUE_FULL ? ERR_QUEUE_FULL : ERR);
}
```

At the freeze each need is looked up as `pk_service_ops` does, with the version and table size the module was
written against, and its table goes to the slot. When the service is missing, unimplemented, or of another version or
size, the slot stays NULL and every row of the module dispatches as `PK_HLE_UNIMPLEMENTED`, with a miss naming that
service (`PK_HLE_MISS_SERVICE_MISSING`, `_UNIMPLEMENTED` or `_VERSION`):
`NID 0x... demo.SetSource (module demo.conv): service gcm.display is not registered`. The listing marks those rows
`service-missing` or `unimplemented`, so import_status fails them before any run. The row's handler and its own
service are checked first, then the needs in service-name order. A need is keyed by the module descriptor, so a module
whose rows need different services is registered as two descriptors. The need must name the very descriptor the rows
were registered from: the freeze refuses a need whose descriptor has no registered rows (`PK_HLE_BAD`, naming the need
and the module, and saying when a module of that name came from another descriptor), since it would hold nothing
back. It is checked at each freeze and not kept, so a freeze after the rows are registered starts; a module
registered with no rows plus a need of it stops start-up the same way. A `static const` descriptor in a header is one
per file that includes it: define it once, in one file. A need
with table size 0 is refused at registration (`PK_HLE_BAD`). There is no default table.

**`port.guest` v2** (`pk_guest.h`, `pk_guest_ops`), registered by the port over its own register block and memory:
- `call(ctx, opd, args, n)`: the lifted function whose descriptor is at guest address `opd`, with r3..r10 in and r3
  out. More than eight arguments, or no lifted function for the descriptor, is a fatal report and 0;
  `pk_guest_call` refuses more than eight before the provider sees the call. The caller's r1, r3..r10 and f1..f4 may
  come back changed: a provider may run the callee on the caller's own registers and restore nothing;
- `gpr(ctx, 3..10)` and `fpr(ctx, 1..4)` read the arguments, and `gpr(ctx, 1)` the stack pointer; `set_r3` and
  `set_f1` write the results. Another register is a `reg` fatal and 0;
- `mem_ok`, `mem_read` and `mem_write`: raw bytes. A null address, a range outside the window, or an end that
  overflows or passes 4 GiB, is a fatal report and 0 (`mem_ok` only answers), and nothing is written, not even part
  of the range. Zero bytes at a valid address are 1 and move nothing; at a null address or one outside the window
  they are refused like any other length. A provider may also refuse the whole null page, every address below
  `PK_GUEST_NULL_PAGE` (4 KiB, `pk_guest_in_null_page`), so that NULL plus a field offset is refused too, in all
  three alike; `pk_guest_window_*` refuse address 0 only. A move is a copy of bytes, not an atomic access;
- `fatal(ctx, kind, text)`: the port's fatal route, with a `pk_guest_fatal_kind` (`call`, `call-args`, `mem`, `reg`,
  and `service` for another service that broke its contract).

Every function pointer in the table must be set. A test's fake provider keeps the whole contract too, `gpr(ctx, 1)`
included: every `pk::hle::Guest` view reads r1 when it is made.

Version 2 adds r1 to `gpr`; the table's layout is version 1's. Calls into lifted code still take at most eight
arguments. The registry hands a need its table only when the provider's version is the need's, so both directions of
a version mismatch miss with `PK_HLE_MISS_SERVICE_VERSION` at the freeze, rather than failing in a call:
- a version 1 provider for a need of 2: it refuses r1, so a stack argument could not be read;
- a version 2 provider for a need of 1: version 2 only adds an answer, so this pair could work, but the registry has
  one rule for every service, an exact match (a `gcm.display` of another version is refused the same way), and
  accepting newer providers would be a change to that rule, not to `port.guest`.

So a module built on `pk_guest.h` names `PK_GUEST_VERSION`, and the port registers its provider from the same Loom
pin.

A provider with a flat window (host = base + ea) uses `pk_guest_window_ok`, `_read` and `_write` for the bounds, so
every port refuses the same ranges. A window may be larger than 4 GiB, but a guest range never ends past 2^32: it
would wrap to low addresses. The C++ helpers are header-only, and each header compiles first in a file of its own.
They live in namespace `pk::hle`, apart from a port's own classes in namespace `pk`: a port may have a `pk::GuestMem`
of its own, and inline members with the same names and parameters would share one mangled name, so the linker would
keep one copy for both with no message (where a call is not inlined, a module's bounded write could run the port's
unbounded one):
- `pk::hle::GuestCaller` (`call(opd, {args...})`);
- `pk::hle::GuestMem`, with `ok`, `read`, `write`, `fill` (the whole range checked before any piece is written), `str`,
  `put_str`, and big-endian `r8`..`r64`, `rf32`, `rf64`, `w8`..`w64`, `wf32` and `wf64`. `refuse(op, ea, n)` gives
  the provider's `mem` fatal for a range the module already found bad with `ok()`: a module that checks several
  out-parameters before writing any of them reports the bad one without a write. `read`, `write` and `fill` refuse a
  range that would end past 4 GiB themselves, before the provider sees it, and follow the provider's rule for zero
  bytes. So a zero-length move at a NULL or out-of-window address is a `mem` fatal: a module skips zero-length moves
  itself (an optional NULL buffer with length 0, say). `put_str` checks its field before it makes it on the host.
  Each move is one `mem_read` or `mem_write` call (`fill`: one per 256-byte piece), so `w32` and `w64` hand the
  provider their 4 or 8 bytes in one piece, but that is not an atomic store: there is no atomic word access yet, for
  a word other threads poll;
- `pk::hle::Guest`: one handler's arguments, results, memory, calls and fatal route. `arg(n)` is argument n (0-based)
  where the 64-bit PowerPC ELF ABI puts it: r3..r10 for the first eight, then the caller's parameter save area,
  whose 8-byte slot for argument n is at r1 + 0x30 + 8·n (the ninth at r1 + 0x70, the tenth at r1 + 0x78). A stack
  argument is the slot's full big-endian doubleword, read through `mem_read`; `arg32(n)` is its low word, as `r32`
  truncates a register, and the stack pointer is r1's low word. A slot outside the window is the provider's `mem`
  fatal naming the argument (`stack argument 8 at r1+0x70 of 8 bytes at guest 0x...: outside the guest window`), and
  one past 4 GiB is a `mem` fatal saying so; both answer 0. The view takes r1, r3..r10 and f1..f4 once, when it is
  made: a call back into lifted code may leave other values in any of them, so `arg(n)`, `arg32(n)` and `f(k)`
  always answer the entry values, and `arg(n)` for n >= 8 reads from the entry r1's frame, where the import's caller
  put it. `r(n)` and `r32(n)` stay the live registers. A handler makes its view first, before any call into lifted
  code, and passes it or copies of it on; a view made after a callback takes what the callback left;
- float arguments: in the 64-bit PowerPC ELF ABI a float or double argument goes in the next FPR (f1..f13) and also
  takes up its own parameter save area slot, whose GPR a prototyped call skips. `arg(n)`'s n counts those slots, one
  per argument, floats included, so later integer arguments are at the right n: for `f(int a, double d, int b)`, b is
  `arg(2)` in r5. `arg(n)` never returns a float passed in an FPR (`arg(1)` there is whatever r4 holds). A service
  reads float argument k, counting float arguments only from 1, with `f(k)` for the first four (f1..f4, the FPRs the
  table answers); a float argument past the fourth can't be read as a float through version 2;
- `pk::hle::be_load16`..`be_store64` on host bytes.

**`gcm.display` v1** (`pk_gcm_display.h`, `pk_gcm_display_ops`) is an interface only: a port registers its own
provider over the flip state its graphics layer keeps. It has `set_flip_handler(opd)` and `set_vblank_handler(opd)`
(the provider calls them with one argument through `port.guest` on its present or vblank thread; ASSUMPTION: the
argument's value is open, 1 or 0: one port's running code passes 0 and its older code 1, and no source outside a port
settles it yet), `flip_status()` (0 done, 1
waiting, read from the provider each time and passed on unchecked), `reset_flip_status()`, `last_flip_time()` and
`queue_flip(request)`. Every function pointer in the table must be set. A handler is set on a guest thread and called
on the present or vblank thread, so the provider makes the setting safe to read there; whether a handler cleared or
replaced may still run once more, for a call already started, is left open, so a module that frees what its handler
uses allows for it. The other functions may be called from any guest thread while the present thread completes
flips, and the provider makes them safe for that.
`last_flip_time` is in microseconds of the port's system time (ASSUMPTION: from the `system_time_t` type; not yet
checked at a call site). A request (`pk_flip_request`) is a tagged variant: `PK_FLIP_DISPLAY_BUFFER` (a buffer id) or
`PK_FLIP_RESC_SOURCE` (format, pitch, width, height, offset, output mode, horizontal and vertical aspect factors).
`pk_flip_request_check` refuses a NULL request, a size other than `sizeof(pk_flip_request)` and an unknown kind;
providers call it, and `pk::hle::GcmDisplay::queue_flip` calls it before the provider sees the request.

To a request that passes the check, a provider's `queue_flip` answers exactly one of two values: `PK_DISPLAY_OK` (0,
queued) or `PK_DISPLAY_QUEUE_FULL` (4, the queue is full and nothing was queued), which a module turns into its own
queue-full error. Called directly with a request that fails the check, a provider answers the check's status (1, 2 or
3); through `pk::hle::GcmDisplay` such a request never reaches it. So there any answer other than 0 or 4 breaks the contract:
`pk::hle::GcmDisplay::queue_flip(request, guest)` reports it through the handler's `port.guest` fatal route
(`PK_GUEST_FATAL_SERVICE`) and returns `PK_DISPLAY_PROVIDER_FAULT`, never the provider's value.

**Not here yet:** the syscall table (the listing's `syscalls` is empty), a title's explicit override of one row,
per-row call counts, refusing rows without a handler at the freeze, a load-time query of every row that can't run,
and the services themselves. They come as the ports' platform services move in
([moves](../../../docs/moves.md)).

## Test

`test/devjobs/run_test.sh` (the flake's `devjobs` check, clang) runs:
- **unit tests:** the registry, the completion helpers, the big-endian helpers, SPU float edge cases, the SPU
  estimates (above), MemIo, record files and the comparator, plus a planted failing check, which must fail;
- **the hardware-exact functions** (`test_spu_exact.cpp`), 23 checks:
  - hand-picked values from the ISA's rules: +-0, denormals, +-max, the exponent-255 patterns, the saturation edges
    of each conversion, the smallest and largest scales;
  - every scale 0..255 over a seeded sweep: each public conversion equals the internal lane and a model of the
    ISA's rule (truncation and saturation computed in double or in integers);
  - a seeded sweep of 2^20 operand pairs, rich in denormals and exponent 255: each public compare equals the
    internal key and a model reading each word as its SPU value;
  - the quad forms against the scalar ones;
  - the defaults unchanged: csflt and cuflt differ on 45-55% of random words, cflts and cfltu agree on normal
    inputs, the compares agree without denormals;
  - plain and under ASan and UBSan, and built against two planted faults in a copy of `pk_spu_float.h`, each of
    which must fail named tests: the public csflt calling the default, and fcgt not reading denormals as zero;
- **two synthetic bodies** (`demo_jobs.h`): Demo.Sum (copies, a work counter and an event flag) and Demo.Scale (SPU
  float multiply with a constant blob). They run on 60 records from `make_demo_records.py`, whose expected outputs
  are computed independently in Python. The gate must pass, the flip and noop controls must pass, and the
  planted-fault builds must fail;
- **two refusals:** an empty record set, and records of another unit;
- **the job status table** over the results and `devjobs manifest`: a pass, then a missing control, an unexpected
  stopgap and a manifest of another ABI must fail. The result identities are checked against Python's hashlib (the
  executable and the record set). Reruns into a copy of the results folder must fail with the stale controls named:
  a plain run on another record set, and one from a rebuilt executable (a byte appended). Both controls on the new
  record set make that job pass again.

`test/devjobs/bench_test.sh` (the flake's `devjobs_bench` check, clang) tests the job bench on the demo bodies. Under
`-DPK_DEMO_TICKS` each body adds a fixed cost to a tick counter that the bench reads as its clock, so no verdict
depends on the machine's load; a "slow" build charges three times as much. It checks:
- **statistics:** calls, min, median and p95 equal those `bench_expect.py` computes from the records, and two runs of
  one build agree but for `utc`. `build`, `records_digest` and each job's records digest match an independent
  SHA-256, and `utc` is now;
- **the bar:** fast against a slow baseline passes under 0.65 (ratio 1/3) and fails under 0.2; slow against a fast
  baseline fails. A bars file fails only the job whose bar it breaks, a job with no entry has no bar, and an entry
  for a job without records fails it unless `--job` leaves it out;
- **the timed span holds the body:** on the real clock, Demo.Scale built with 8 times its compute
  (`-DPK_DEMO_SPIN=8`, the same outputs) fails `--max-ratio 1.2` against its 1x build, and the 1x build passes it
  against the 8x one (a margin no machine load closes; timing the gate's recorded memory hid the 8x body);
- **refusals:** an empty record set, an empty selection, an unreadable record, the planted-fault build (refused, not
  timed), a job with a bar and no baseline entry, a baseline timed on another record set (exit 2, the job named), a
  baseline that differs from a good one in its schema alone, a bars file with an unknown field, and the usage errors (exit 2, nothing written, the reason named);
- **a result that can't be written:** exit 1, no `BENCH PASS` line, and an older result kept; a build that prints the
  verdict first (planted) must fail this;
- **agreement:** for every run, the verdict line, the exit code and the JSON say the same, and the JSON has the
  `loom.job-bench/1` fields in order;
- **a smoke run** on the real clock (passes and names the clock; no timing compared), and `pk_bench.cpp` includes
  standard headers only.

Every program run in this test and in the `hle` test has a time limit (300 s, or `TEST_LIMIT`). A run over it is
stopped and named in a failure of its own.

`test/stopgap/run_test.sh` (the flake's `stopgap` check, clang) runs:
- **37 unit checks** on synthetic bodies and guest memory: a hand-wrapped LS body (get, transform, put; a list round
  trip that checks the LS stepping), the allow-list (static, callback, both, rights ANDed), a lifted-style body on a
  fake lifter context that reaches the outside only through the three channel functions (single and list DMA, tag
  waits), every refused channel and command with its log text, proof that no lifted code runs after a fatal report,
  an unfinished print, registry listing and the trace;
- **31 allow-list checks** (`test_stopgap_ranges.cpp`):
  - 201 instances with 402 ranges named out of order, hand-wrapped and lifted-style, alone and under a static list;
  - must fail: one of the 402 ranges missing. A missing read range is named with its address and nothing is written; a
    missing write range is named, and only the 137 results before it are out;
  - overlapping, nested and touching ranges, a one-byte gap, rights that change where ranges touch, a range that
    wraps, a copy that wraps, and no ranges at all;
  - the limit: 65536 ranges run; 65537 from the callback, from the static list or from their overlaps are refused;
  - a callback that always wants more room is refused. One written for 32 ranges is asked once, as before;
  - built with each of six planted faults, each of which must fail: a list cut to 32, no limit, a list never asked,
    ranges not joined, a wrapping copy let through, and a leaked list (under ASan);
- **the test decrementer source** (`test_stopgap_dec.cpp`), built two ways:
  - as a test build, with 13 checks: served reads; each named difference; the host clock without a source; the
    gate end to end (a matching record passes, a short one fails, one without `in.dec` runs); the capture wrapper's
    record, which the gate passes;
  - as a player build, where a source on the io is refused by name, both directly and when the registry dispatches
    the job;
  - both again with `-DPK_SG_TEST_PROFILED`: the registry frozen and the job profiler on, so every registry run goes
    through the profiler's counting io. The test build must still pass all 13 checks (every captured read served),
    the player build must still refuse the source, and the profiler must have counted each run;
  - plus a planted build that must fail, and the test build under ASan and UBSan;
- **25 checks of decision 18** (`test_stopgap_atomics.cpp`), on a guest memory with real atomic word access:
  - the decrementer counts down at about 79.8 MHz; `SPU_WrDec` and channel 69 are ignored; RdMachStat reads 0;
  - GETLLAR status and counts; a one-word PUTLLC; a no-change PUTLLC; no reservation, and another line;
  - a planted concurrent writer between GETLLAR and PUTLLC, which must make the PUTLLC fail and keep the writer's
    value;
  - must fail: a two-doubleword PUTLLC through an io without `atomic_cas_be64` (the line unchanged), unaligned
    GETLLARs, PUTLLC to a read-only line, every out-of-order print, PUTLLUC, PUTQLLUC, a signal read, an event-mask
    write, and an atomic status read with nothing pending;
  - the print log line, and the trace's PUTLLC counts;
  - a fetch-and-decrement loop from 4 threads (2000 each) against a thread doing 3000 direct CAS increments on the
    same word: the final value must be exact;
- **19 lock-line checks** (`test_stopgap_lockline.cpp`), on a guest memory of atomic doublewords:
  - each class stored and traced: one doubleword, three headers in one line, six words in three doublewords;
  - a store into the reserved line after GETLLAR: the multi-doubleword PUTLLC fails and stores nothing;
  - a 32-bit store into the low half, and into the high half, of a doubleword just before its 64-bit CAS: the PUTLLC
    fails and neither half of its value is stored;
  - a writer that skips the stripe and changes a later doubleword part way through: fatal;
  - the stripe: a PUTLLC waits while another thread holds its line's stripe; every EA of a line maps to one stripe and
    256 neighbouring lines spread over at least 150; a nested acquire and a release not held each print their message and trap; no shipped native object references abort or exit (a planted `std::abort` must be caught);
  - a job array line under contention: two threads claiming one header per PUTLLC, two filling three headers per
    PUTLLC, a PPU thread claiming slots by 64-bit CAS under the stripe, a consumer taking headers under the stripe,
    and a reader that never locks. All 2100 headers are consumed exactly once, every fill is consumed whole, and no
    header is ever seen torn;
  - the two halves of one doubleword: two threads raising both halves per PUTLLC against two PPU threads raising one
    half each by 32-bit CAS without the stripe. Both halves end exact;
- the first two suites built with a planted wrong expectation, which must fail. The lock-line suite is also built
  with each planted adapter fault, and each build must fail: stores without the stripe, a doubleword stored as two
  word CASes, and no line compare;
- all three suites under AddressSanitizer and UBSan, and the atomics and lock-line suites under ThreadSanitizer;
- a symbol check: the adapter's object defines nothing interpreter-, queue- or kernel-shaped.

`test/lzma/run_test.sh` (the flake's `lzma` check, clang) builds the decoder with warnings as errors, then builds
its driver with AddressSanitizer and UBSan, and runs 17 tests against Python's `lzma` (liblzma), plus 3 of the
test helper itself:
- **bit-exact output:**
  - seven payloads, including empty, one byte, long zero runs, text, noise and mixed;
  - unknown and known sizes;
  - six lc/lp/pb combinations (liblzma's encoder caps lc + lp at 4), four dictionary sizes from 4 KiB to 16 MiB,
    and three presets;
  - raw data with outside properties;
  - streams that stop at their declared size with no end marker: 60 lengths (200 + 37k bytes of random text),
    raw at whole-buffer and 1-byte-in chunking and as alone streams, each giving its plaintext with the input
    count equal to the stream's length, and each still refused as truncated one byte short. liblzma can't write
    such streams, so `test/lzma/lzma_synth.py` does: a small encoder ported from another port's test kit (same
    author, MIT), every stream checked against liblzma before use;
  - chunkings down to 1 byte in and 1 byte out, `decode_all` at exact output capacity, and trailing input handed
    back;
- **must fail:**
  - properties 0xE1 and 0xFF, and three valid but wrong properties bytes;
  - a declared size one byte too small and one byte too large;
  - a dictionary one byte too small for a match;
  - a dictionary above the limit;
  - a non-zero first range byte;
  - every bit flip in the last three bytes;
  - every truncation, at 1-byte and whole-buffer chunking;
- **fuzz:** 300 garbled streams (bit flips, garbage tails, random data, random bytes). None may crash, trip a
  sanitizer or stall, and a clean end must still give the declared size.
- **the driver protocol:** every run must print the driver's `status=S in=N out=M` line and exit 0 for a clean end,
  1 for an error status (the must-fail cases). Anything else, such as a sanitizer that ends the driver before its
  status line or after it with its own exit code, fails with the exit code and the last 2,000 characters of
  stderr, not a Python parse error. Three more tests run that helper against fake drivers (stderr only, a silent
  crash, a status line with a sanitizer's exit, a garbled line, and a clean and a must-fail run); they need no
  build.

Four planted decoder bugs each fail the suite: the probability update, the long length base, the dictionary bound
and the clean-end check.

`test/nullzero/run_test.sh` (the flake's `nullzero` check, clang) runs 34 checks on a synthetic guest memory, four
times: plain, with a planted wrong expectation and with a range list cut to 32 (both must fail), and under
AddressSanitizer and UBSan.
- **Normal runs:** through the registry and the macro-defined body, the declared outputs are zeroed and the bytes
  around them are untouched. Completion is signalled once (the counter down by one, the flag set once), and no put
  lands outside the outputs. A 10000-byte range is zeroed in chunks. 201 outputs are each zeroed, and
  the bytes between them kept.
- **Must fail:**
  - a range without WRITE, a refused parameter block, more than 65536 ranges, a callback that fills any room it is
    offered, and a wrapping range: each is refused before anything is written or completed;
  - registration of a job without a completion, without outputs, or without the flag;
  - a run without a completion;
  - a completion that signals nothing, which the harness's completion check catches;
  - a completion that writes outside the outputs, which the recording io refuses (`PK_JOB_EIO`);
  - a counter already at zero (`PK_JOB_EPROTO`), and an output outside guest memory (`PK_JOB_EIO`).

`test/jobprof/run_test.sh` (the flake's `jobprof` check, clang) runs 41 checks on synthetic jobs and guest memory:
- **counting:** off by default, and nothing counted before `pk_jobs_freeze` or for an unregistered key. Then two
  frames of known work: calls, bytes in and out (a failed read not counted), atomics, errors (a failed read, and a
  parameter block the registry refuses), a 2 ms body's time and longest call, and a 5 ms queue wait. An empty frame
  is kept;
- **the history:** bounded, keeping the newest frames; stop keeps it for a final dump; `PK_JOB_PROFILE` unset, 0, not
  a number, and 3;
- **the counting io:** every member forwarded, the log reaching the caller, the test decrementer source reaching the
  caller's own callbacks with the caller's own `user` pointer and their return codes kept, NULL members still NULL,
  a 64-bit CAS counted;
- **threads:** four threads with 1000 calls each in one frame give exact totals;
- **the dump:** its schema, rows, flag names and an escaped name;
- **overhead:** on an empty body, under 2000 ns per call (about 50 ns measured; the bound only catches a lock, an
  allocation or a system call per call).

The same units also run with a planted wrong expectation (which must fail), under AddressSanitizer and UBSan, and
under ThreadSanitizer. Then `lift/spu/job_profile.py` reads the units' dump. The 2 ms job must lead by time and the
copy job by calls, the totals must match what the units ran, and a bad file must exit 2.

`test/capture/run_test.sh` (the flake's `jobcapture` check, clang) runs 13 checks on a synthetic replay run:
- `capdemo` replays a made-up workload of Demo.Sum, Demo.Scale and Demo.Bump over one evolving guest memory, three
  times (two runs identical), and once under ASan and UBSan. Demo.Bump reads back its own write, swaps a counter
  and sets an event, which a capture must get right;
- **collect:** 108 calls give 71 distinct records;
- **faithful capture:** gated with the same bodies, every record replays EXACT;
- **the planted-fault build** (`-DPK_JOB_NEGCTL`) must fail exactly the records where its faults are (Sum with more
  than 3 words, Scale with more than 1 float), and each is shrunk. Sum records lose the 8 unread old bytes of their
  output. Every shrunk record still fails the same way under that build and passes under the correct one;
- **a padded record:** 4 KiB of memory around 5 words shrinks to the 20 bytes the body reads, and drops its note;
- **refusals:** a file that isn't a record, and a gate with nothing collected.

`test/bcheck/run_test.sh` (the flake's `bcheck` check, clang) runs the behaviour check on a synthetic program
(`bc_programs.py`: memory, continuations (one of two steps), an indirect call, a full frame, system calls with
buffers, a wait and a read-only descriptor, timebase reads, floats, a CR field):
- **the reference runner** against its models, and a planted wrong expectation it must reject; the independence grep;
- **`layout_check`** (every field of `loom.ppu-ctx/1` against the lifter's header, and its class and kind against
  the ABI as written in the check itself) and **`test_bcheck`** (the arena, held bytes, the record reader and its
  refusals, the compare under every policy and frame slot, the stack-window refusal, the table reader);
- **every unit** in the check-switch and the production-switch build: the twin gate and all five controls; the result
  identities against hashlib and the body they name; `--result-dir` refused for another body without a control;
  `fpmode` carried into the result, refused when it disagrees with the record's MXCSR or records disagree; an empty
  record set; the native-body contract;
- **77 plants** (`plants.tsv`), each applied to a copy of the sources and counted only when its named check fails (or
  the gate passes, for the must-pass rows);
- **the twin gates and lifted controls under ASan and UBSan** (`-fno-sanitize=function`: the lifter's trampoline
  slot calls its bodies through `void(*)(void*)` by design).

`bcheck/test_bcheck_table.py` (in the flake's `tests`) checks the table validator and compiler.

`devjobs/test_capture.py` (in the flake's `tests`) checks collect and shrink with a stand-in for the gate:
- shrinking to the bytes read, keeping a needed `in.consts` and leaving outputs and input values alone;
- the try cap, and a record with nothing to remove;
- deduplication, and the refusals.

`test/hle/run_test.sh` (the flake's `hle` check, clang) runs 171 checks on synthetic modules and services:
- **registration:** the static macros; duplicates refused (in one module, across modules, a service name), with both
  rows named, nothing of the refused module registered, and the freeze failing with the same message; ABI versions 0
  and 2 refused for modules and services; bad descriptors; registration after the freeze, refused and reported by
  the next freeze while the table stays in use;
- **dispatch:** handlers run (a native row, a stub row, a row of a stub service, a row without a service), and
  nothing runs before the freeze;
- **misses:** an unknown NID and each kind of unimplemented row give their typed status, run nothing and leave the
  register block untouched. `pk_hle_call_ex` hands each call its own miss. Two threads missing different NIDs at
  once, 2000 rounds, each get their own. The process-wide first miss and its clear for a new run (and for a second
  start in one process) are checked, and so are the fatal kind and text;
- **lookups:** each kind of row, before and after the freeze, with its typed status and `why`;
- **service lookups:** a version or table size not the caller's, an unknown service and an unimplemented one;
- **the listing:** equal to a listing written by hand, the same under two registration orders, and the same before and
  after the freeze but for `frozen`; cut snprintf-style. A write that fails when the file is closed, or at the
  rename, leaves the older listing whole and no `.tmp`;
- **threads:** four threads making 20,000 calls and 200 misses.

The same units run under AddressSanitizer and UBSan and under ThreadSanitizer. Then `lift/imports/import_status.py`
reads the listings and the fatal lines the units wrote:
- a complete listing passes;
- a listing with gaps fails with its rows named;
- for each kind of miss (no row, no handler, a service missing, a service unimplemented), the fatal line parses and
  marks that NID's row alone.

Ten planted faults, each in a copy of the registry, must fail the named tests:
- duplicates allowed;
- the ABI check skipped;
- an unknown NID answered OK;
- a row of a missing service run;
- rows kept in registration order;
- `pk_hle_call_ex` filling its miss from the process-wide first miss;
- a refusal after the freeze dropped;
- lookups answering OK for rows that can't run;
- the older listing removed before the new one is written;
- a failed close ignored, which leaves the listing a link to `/dev/full`: the test reads at most 4 MB of it.

`test/hle/test_guest.cpp`, in the same check, runs `port.guest`, `gcm.display` and module needs on a fake port (a
register block and a byte array as guest memory, with guard bytes past the window), a fake `port.guest` over
`pk_guest_window`, and a recording fake `gcm.display` that the test completes:
- **bounds:** a null address, one byte past the end, a length longer than what is left, and ends that wrap in 32 and in
  64 bits are refused; a refused write leaves the in-window bytes and the guard unchanged, a refused read leaves the
  host buffer unchanged, and each refusal is one fatal report with its text;
- **GuestMem:** big-endian bytes of every typed access, a fill that crosses the end written nowhere, `str` stopping at
  the NUL, the cap and the window's end without a report, and `put_str` cutting, terminating and zeroing its field;
- **4 GiB:** on a window larger than 4 GiB, `pk_guest_window_ok` accepts a range ending exactly at 2^32 and refuses
  one past it (`window_4gib_end`); over a provider that checks only its window, a fill, read or write across 4 GiB is
  refused by the view itself, one `mem` fatal each, with nothing moved (`guestmem_no_wrap`);
- **zero bytes:** true at a valid address with no report; at a null address or outside the window, false and one
  `mem` fatal each, for read, write and fill (`mem_zero_length`);
- **registers and calls:** r1, r3..r10 and f1..f4, other registers reported, an s32 result sign-extended; a call
  through the descriptor with three and with eight arguments, a descriptor without a function and one outside the
  window reported; nine arguments refused before the provider is entered;
- **stack arguments:** in a nine- and ten-argument call, `arg(8)` and `arg(9)` are the big-endian doublewords stored
  at r1 + 0x70 and r1 + 0x78, with a non-zero high word kept whole and dropped by `arg32`, and r1's high word ignored;
  neither r10 nor the neighbouring slots are read. A must-fail control runs the same check on a reader that answers
  r10 for the ninth argument, and one that reads r1 + 0x68, and both fail naming argument 8. A slot straddling the
  window's end, outside it, or past 4 GiB is one `mem` fatal naming the argument, 0, and the guard unchanged; a
  callback gets a ninth-argument userdata pointer back in r3;
- **the entry r1:** a row that calls back into lifted code through a provider that leaves r1 at the callback's frame
  still reads its ninth and tenth arguments from the entry frame after the callback (`stack_arg_entry_r1`), and
  answers the ninth in r3; a copy of the view keeps the entry r1, and a view made after the move reads the moved frame;
- **the entry registers:** handler(callback, out) calls the callback through a provider that runs it on the caller's
  own registers and restores nothing, then writes through `arg32(1)`: the write goes to the entry r4's address and not
  to the valid address the callback left in r4, `f(1)` and `f(2)` are the entry f1 and f2, and `r(4)` is the live
  register; a view made after the call takes what the callback left (`args_after_call`);
- **the namespace:** `test_guest_ns.cpp` is linked after `test_guest_ns_other.cpp`, another library's `pk::GuestMem`
  and `pk::GuestCaller` with the same member names and parameters, both at -O0 so no call is inlined; the view's
  memory and calls still go through the port's provider, a write outside the window is still refused, and the other
  library's copies are never called (`guest_namespace_own`);
- **version directions:** a version 1 `port.guest` for the sample module's need of 2
  (`guest_v1_provider_v2_need`, and the `guest_v1` case of `need_version`) and a version 2 one for a need of 1
  (`guest_v2_provider_v1_need`) each make every row miss with `PK_HLE_MISS_SERVICE_VERSION` naming `port.guest`,
  run nothing and leave the slot NULL; a version 2 provider for a need of 2 runs (`guest_v2_provider_v2_need`);
- **float arguments:** in `f(int a, double d, int b, ...)` with nine arguments, `f(1)` is the double, `arg(2)` is b
  in r5, `arg(1)` is r4 and not the double's bits, and the ninth argument is still at r1 + 0x70
  (`float_arg_slots`);
- **flip requests:** both kinds accepted, unknown kinds and bad sizes refused by the check, the module's view and the
  provider, with nothing queued and the provider not called;
- **the queue's answers:** a full queue answers 4 through the provider and the module's view, queues nothing and
  reports nothing, and the sample row returns its queue-full error; a provider answering anything else (1, 2, 3, 6, 7,
  -22) is reported once as a `service` fatal naming the value, and the module's view returns
  `PK_DISPLAY_PROVIDER_FAULT`;
- **refuse:** one `mem` fatal naming the op, address and length, nothing written; a sample row with three
  out-parameters checks them all first, so a bad second one is reported once and none is written, and a null one is
  skipped;
- **a sample generic module** using both services: it reads a 16-byte big-endian struct, writes an s32
  out-parameter (skipped when null), queues a resolution-converter flip with every field, refuses a bad pointer with
  an error result and nothing queued, and registers a flip handler that the fake display calls with 1 through
  `GuestCaller` when the test completes the flip; flip status and last flip time come from the provider every call;
- **needs:** `port.guest` missing, `gcm.display` unimplemented, another version (a version 1 `port.guest` too) and a
  short table each make every row
  of the module miss with its typed `why` and text, run nothing and leave the register block untouched, with the slot
  NULL, while a module without needs still runs; the first failing need by name is the one named, and a row's own
  service comes first; refused needs (another ABI, no module, an unnamed module, no service name, after the freeze) fail start; the
  macros register a need before `main`. A provider table bigger than the need's is refused too. A need of a module
  without a name (NULL or empty) is refused as bad and fails start, also when its slot clashes with an earlier
  need's (`need_module_unnamed`). A need whose module descriptor has no registered rows, one of two same-named
  descriptors or one never registered, makes the freeze refuse (`PK_HLE_BAD`) naming the need and the module, and no
  row runs with a NULL table; the same need on the rows' own descriptor is the control (`need_module_unregistered`).
  The refusal is not kept: after the rows are registered a second freeze starts and the row runs, and a module with
  no rows plus a need is refused (`need_rows_late`).
  A need with table size 0 is refused as bad and fails start (`need_size_zero`). The lookup and
  `pk_nid_at` name the needed service that failed;
- **a shared slot:** two modules' needs on one slot that differ in version or service are refused at registration,
  naming both, and start fails, so no row runs with a NULL slot; the same need twice on one slot gives both modules
  the table (`need_shared_slot`);
- **calls racing the freeze:** four threads call a needs-module's row while the main thread freezes: every call is
  `PK_HLE_NOT_FROZEN` with the register block untouched until the freeze, then runs with its slot set
  (`need_threads`; run under TSan as well);
- **put_str:** a 256 MiB field at a null address and outside the window is one `mem` fatal each, and the peak
  resident size does not grow by it, so the field is not made before the check (`put_str_checks_first`, run first);
- **the null page:** `pk_guest_in_null_page` is true below 4 KiB and false from there (`null_page`).

The same units run under ASan and UBSan and under TSan, each hle header is compiled first in an otherwise empty file
as C++ and as C, and import_status passes the sample's listing and fails the listing with `port.guest` missing,
reading the NID from its fatal line. Thirty-eight planted faults, each in a copy of the hle folder, must fail the
named tests (the namespace plant in the namespace pair; the race plant under TSan, where a data race reported while
`need_threads` runs counts as its failure):
- the window's bounds check removed (`window_bounds`, `mem_refused_whole`);
- the end checked as `ea + n` in 64 bits, or in 32 bits, with the 4 GiB end unchecked too (`window_bounds`,
  `mem_overflow_refused`);
- the in-window part written before a refusal (`mem_refused_whole`);
- `fill` without its whole-range check (`partial_fill`);
- a missing service taken as OK (`need_missing`, `need_order`);
- the version and table-size check removed (`need_version`);
- an unknown flip kind accepted (`flip_request_check`);
- `flip_status` kept in a local copy (`sample_row`, `flip_status_live`);
- more than eight arguments passed on (`call_more_than_8`);
- the provider's undefined `queue_flip` answer passed through (`queue_provider_contract`);
- `refuse` reporting nothing (`guest_mem_refuse`, `sample_out_params`);
- the stack slot at r1 + 0x68 instead of r1 + 0x70 (`stack_args`, `stack_arg_userdata`);
- a 4-byte slot read, its high word or its low word (`stack_args`, and `stack_arg_userdata` for the high word);
- r10 answered for the ninth argument (`stack_args`, `stack_arg_userdata`);
- an out-of-window slot answered 0 with no report, or reported without naming the argument (`stack_arg_refused`);
- a slot past 4 GiB wrapped to a low address (`stack_arg_refused`);
- a stack argument read from the live r1 (`stack_arg_entry_r1`);
- a newer provider accepted for an older need (`guest_v2_provider_v1_need`), and an older one for a newer need
  (`guest_v1_provider_v2_need`, `need_version`);
- the window's 4 GiB end unchecked (`window_4gib_end`), and the view's own 4 GiB guard removed (`guestmem_no_wrap`);
- zero bytes at any address answered true (`mem_zero_length`);
- needs on one slot that differ accepted (`need_shared_slot`);
- a bigger provider table accepted (`need_version`);
- the lookup's needed service dropped (`need_missing`, `need_version`, `need_order`);
- a need of an unnamed module accepted (`need_module_unnamed`);
- `arg(0..7)` read from the live registers, and `f(k)` from the live FPRs (`args_after_call`, one plant each);
- the C++ part put back in namespace `pk` (`guest_namespace_own`);
- a need whose descriptor has no registered rows accepted at the freeze, and the same-named descriptor left unnamed in
  its refusal (`need_module_unregistered`);
- the no-rows refusal kept, so a freeze after the rows arrive still fails (`need_rows_late`);
- a need with table size 0 accepted (`need_size_zero`);
- `put_str` making its field before the check (`put_str_checks_first`);
- "frozen" published before the slots are written and the rows resolved (`need_threads`, under TSan).

## Origin

`pk_bench` is written here. It takes the idea of a frozen recomp port's per-call job bench (time two bodies on the same
inputs, count only exact calls, compare medians), on Loom's job I/O and records; none of that port's code is carried.

The behaviour check (`bcheck/`, `test/bcheck/`) is written for Loom, with no outside code.

The rest was moved from kz3-godot `port_kit/native` and `tests/devjobs` (1d0f082) under MIT. kz3-godot had marked
these files for this move. `pk_spu_float.h` carries ps3recomp's MIT float semantics; see CREDITS.md. KZ3's job bodies,
Edge zlib task, kernel adapters and oracles stay in kz3-godot.

`hle/` was written here, to the shape of the ports' import tables (rows registered per module, refused twice, an unresolved call always fatal); no port code was copied. `pk_guest.h` and `pk_gcm_display.h` were written here too, with the method names and meanings of the ports' guest-call, guest-memory and flip interfaces.
