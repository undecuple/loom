# addons/port_kit/native: native job code for route B ports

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
| `spu_rt/` | `pk_be.h` (big-endian loads and stores) and `pk_spu_float.h` (SPU single-precision arithmetic as native functions, bit-exact with the recomp ports' helpers, plus frsqest, frest and fi; build with `-ffp-contract=off`, no fast-math) | yes |
| `lzma/` | `pk_lzma`, a native LZMA decoder for .lzma "alone" streams and raw LZMA data: streaming (any input and output chunk sizes, bytes in and out reported), a dictionary limit, and failing closed with a message on anything malformed. It replaces a title's SPU decompression task outright | yes |
| `devjobs/` | The bit-exact gate harness: `pk_jrec` (PKJREC01 job I/O records; `pkjr.py` writes them from Python), `pk_memio` (a recorded guest memory behind `pk_job_io`; a read outside it is a miss), `pk_gate` (the `devjobs` command line), `pk_capture` (records captured from a replay run) and `capture.py` (collect, gate and shrink them) | **never** |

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
2. refuses, with `PK_JOB_EINVAL` and before writing anything, a refused parameter block, more than 32 ranges, a
   range without `PK_SG_WRITE`, or a range that wraps;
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

## Test

`test/devjobs/run_test.sh` (the flake's `devjobs` check, clang) runs:
- **unit tests:** the registry, the completion helpers, the big-endian helpers, SPU float edge cases, the SPU
  estimates (above), MemIo, record files and the comparator, plus a planted failing check, which must fail;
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

`test/stopgap/run_test.sh` (the flake's `stopgap` check, clang) runs:
- **37 unit checks** on synthetic bodies and guest memory: a hand-wrapped LS body (get, transform, put; a list round
  trip that checks the LS stepping), the allow-list (static, callback, both, rights ANDed), a lifted-style body on a
  fake lifter context that reaches the outside only through the three channel functions (single and list DMA, tag
  waits), every refused channel and command with its log text, proof that no lifted code runs after a fatal report,
  an unfinished print, registry listing and the trace;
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

`test/nullzero/run_test.sh` (the flake's `nullzero` check, clang) runs 32 checks on a synthetic guest memory, three
times: plain, with a planted wrong expectation (which must fail), and under AddressSanitizer and UBSan.
- **Normal runs:** through the registry and the macro-defined body, the declared outputs are zeroed and the bytes
  around them are untouched. Completion is signalled once (the counter down by one, the flag set once), and no put
  lands outside the outputs. A 10000-byte range is zeroed in chunks.
- **Must fail:**
  - a range without WRITE, a refused parameter block, more than 32 ranges and a wrapping range: each is refused
    before anything is written or completed;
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

`devjobs/test_capture.py` (in the flake's `tests`) checks collect and shrink with a stand-in for the gate:
- shrinking to the bytes read, keeping a needed `in.consts` and leaving outputs and input values alone;
- the try cap, and a record with nothing to remove;
- deduplication, and the refusals.

## Origin

Moved from kz3-godot `port_kit/native` and `tests/devjobs` (1d0f082) under MIT. kz3-godot had marked these
files for this move. `pk_spu_float.h` carries ps3recomp's MIT float semantics; see CREDITS.md. KZ3's job bodies,
Edge zlib task, kernel adapters and oracles stay in kz3-godot.
