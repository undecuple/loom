# trace/service: service traces and the first boot blocker

Compares the native service calls of a port (its handlers for firmware imports and syscalls) with a reference
recording of the same synthetic contract, and names the first thing that went wrong: the first call that differs,
the call before it that matched, and the typed argument or byte that changed. Then it sorts the run into one of five
diagnosis classes, joined with the import table of [`lift/imports`](../../lift/imports) when one is given.

It reads two trace files and runs nothing. Standard library only.

```sh
python3 -I -B trace/service/service_trace.py check TRACE.jsonl
python3 -I -B trace/service/service_trace.py compare --native NATIVE.jsonl --reference REFERENCE.jsonl \
    [--static local/imports/status.json --static-build BUILD [--static-run RUN]] [--json local/service/report.json]
```

`check` reads one trace and checks its stream (exit 0 complete, 1 incomplete, 2 invalid). `compare` prints a short
summary and, with `--json`, writes the report (`loom.service-report/1`).

## What it compares

- **Pointers and handles by identity, not value.** Each run binds a raw value to a logical identity when a call
  creates it: the creating event (`kind@thread:seq#n`) and its kind. A pointer becomes its region, offset and
  generation; a handle its id and generation. Retiring (free, close) ends the binding, and a raw value used again
  gets a new generation. Generations are per run, so they are shown but not compared. Null and the invalid sentinels
  the header declares stay distinct. An unmapped, dangling, ambiguous or unordered value blocks a pass; nothing is
  ever matched by order of first appearance. Pointers stored inside outputs (`pointers`) are decoded with the header's
  byte order and compared the same way.
- **Outputs by their defined bytes.** Every defined byte is compared, changed or not (a before/after diff can't show
  a write of the same value). In each run, the bytes inside the capacity that the return path leaves undefined must
  keep their sentinel values, and the guard bytes after the buffer must be untouched. An unknown size
  (`unbounded_output`), a sampled prefix (`sampled_prefix`), a size that wraps the address space or overflows when
  its arguments are multiplied (`wrapped_length`), sizes that disagree (`size_mismatch`), an output over the
  service's byte ceiling (`over_ceiling`), an output past its region (`output_past_region`) or a missing NUL
  (`missing_terminator`) makes that call inconclusive, with that reason; its bytes are not compared.
- **Threads as strict per-thread streams.** Each thread's events are compared position by position: no
  resynchronisation, no sorting, no accepting a common prefix. The order between threads may differ wherever no edge
  orders the events. A child thread's id comes from its spawn (`main/1` is main's first spawn). Waits name the signal
  that released them and locks the unlock before them, as positions, so the synchronisation edges are compared too.
  The manifest must list every thread, with zero drops, the producer's event count equal to the events received,
  and a digest of each stream. A crash before the manifest is incomplete.

## Results and exit codes

| Result | When | Exit |
|---|---|---|
| `pass` | The streams match, both runs end as the header expects, and the import table (if given) has no gap and full syscall coverage | 0 |
| `static_gap` | The streams match, but the import table lists a missing import or syscall | 1 |
| `observed_blocker` | The first divergence is the native run reaching `missing_service` or `unsupported`; shows the service, its caller's last milestone and the import table's row for it | 1 |
| `contract_divergence` | A handler gave another status, result, output byte, argument or event | 1 |
| `stall` | The native run ended on its progress budget (terminal `stall`) with every recorded event matching; shows the last milestones and the calls still open | 1 |
| `inconclusive` | The observation can't be trusted: drops, a gap or duplicate, a missing manifest, a digest or count mismatch, headers that differ, a reference that missed its own ending, an unresolved pointer, an inconclusive output, an import table from another build, a fatal from another run, or unknown syscall coverage | 1 |
| invalid input | Anything malformed or unknown: a bad line, an unknown field or type, a raw value not at its fixed width, an output that doesn't match its call | 2 |

The first divergence comes before any count of later ones (`LATER n more difference(s)`). When several threads
diverge, the others are listed as candidates: the order between threads is not known, and no timestamp picks one.
The last line is `SERVICE PASS` or `SERVICE FAIL <result>`. The report holds no timestamps, paths or raw addresses,
and the same inputs give the same bytes. It does hold output bytes from the run, so keep a report of a real title in
the port's ignored `local/` folder.

**Binding.** `--static` takes the report of `import_status.py --json` and needs `--static-build`: the build it was
made for, which must be the native trace's build. If that report carries a first fatal, `--static-run` must name the
native trace's run. A report from another build or run is never attached.

## The trace format, `loom.service/1`

JSON lines: a header, the events of every thread in any interleaving, and a manifest last. Hex values are fixed
width: pointers at the header's pointer width, handles and NIDs at 32 bits.

```json
{"type": "header", "schema": "loom.service/1", "byte_order": "big", "pointer_width": 32, "fixture": "toy-boot",
 "build": "native-1", "run": "run-1", "scenario": "boot", "seed": "0x2a", "provenance": {"emitter": "toy"},
 "bounds": {"max_output_bytes": 4096, "services": {"toy_io.read": 1024}},
 "expect": {"terminal": "exit", "milestone": "done"}, "capture": {"outputs": "full", "guards": true},
 "invalid": {"ptr": ["0xffffffff"], "handle": ["0xffffffff"]},
 "regions": [{"id": "module:toy", "raw": "0x00010000", "size": 4096}],
 "handles": [{"id": "cond:ready", "kind": "cond", "raw": "0x00000040"}]}
{"type": "enter", "thread": "main", "seq": 7, "call": "c3", "module": "toy_io", "operation": "read",
 "args": [{"type": "handle", "kind": "file", "raw": "0x00000007"}, {"type": "ptr", "raw": "0x00002004"},
          {"type": "u32", "value": 4}]}
{"type": "return", "thread": "main", "seq": 8, "call": "c3", "result": {"type": "i32", "value": 2},
 "outputs": [{"arg": 1, "capacity": 4, "defined": [[0, 2]], "before": "0000aaaa", "after": "4142aaaa",
              "guard": {"before": "cdcd", "after": "cdcd"}}]}
{"type": "manifest", "run": "run-1", "terminal": {"reason": "exit"},
 "threads": {"main": {"events": 15, "drops": 0, "digest": "<SHA-256 of the thread's events>"}}}
```

- **Header:** the contract version, byte order, pointer width, fixture, build and run, scenario, seed, the declared
  bounds (a default byte ceiling and one per service), the expected ending (terminal reason and milestone) and the
  capture policy (`full` or `sampled` outputs; whether every output has guard bytes). Optional: emitter provenance,
  invalid sentinels, and regions and handles that exist before the first call (module ranges, named stack slots,
  synchronisation objects). The two runs must agree on everything but the build, run, provenance and raw values.
- **Events** carry `thread` and `seq` (contiguous from 1 per thread, reserved before the event is queued):
  `milestone` (`name`); `enter` (`call`, `module`, `operation`, `args`, optional `nid` or `syscall`) before
  dispatch; then one completion of the same call on the same thread: `return` (`result`, optional `outputs`,
  `creates`, `retires`), `fault` (`reason`), `missing_service` (optional `nid` or `syscall`) or `unsupported`
  (`reason`); and the synchronisation events `spawn` and `join` (`child`), `exit` (not on main), `lock` and `unlock`
  (`object`, `order`: the lock's acquisition number on that object) and `signal` and `wait` (`object`, `edge`: a
  wait names the signal's edge).
- **Typed values:** `u8` to `u64` and `i8` to `i64` (JSON numbers up to 32 bits, fixed-width hex at 64), `f32` and
  `f64` as `bits` in hex, `ptr` (`raw`), `handle` (`kind`, `raw`), and `void` for results.
- **Outputs:** `arg` (a pointer argument of the call), `capacity` (or null when unknown, with no bytes), `defined`
  ranges, `before` and `after` (the whole capacity, or `sampled` bytes), and optionally `guard`, `terminator`
  (`nul`), `pointers` (offsets of pointer fields), `size_from` (the integer arguments whose product is the capacity)
  and `changes` (checked against before and after).
- **Creates and retires:** `{"what": "region", "kind", "raw", "size"}` or `{"what": "handle", "kind", "raw"}`;
  a retire names the region's base or the handle.
- **Manifest:** the run, the terminal reason (`exit`, `fault`, `missing_service`, `unsupported` or `stall`), and
  per thread the producer's event count, its drop counter and the SHA-256 of the thread's events (each record as
  compact JSON with sorted keys, in seq order, joined by newlines).

## Limits

- Capture hooks come later, at the native service boundary. A player may supply an offline recording of their own
  title revision with a compatible schema; never invoke a reference runtime from the player.
- No chunked digests yet: an output over its ceiling is inconclusive, not compared in pieces. Overlapping outputs are
  compared per argument, not snapshotted once over their union.
- Without guard bytes (`capture.guards` false) writes outside the declared outputs are not checked, and the report
  says so. Same-value writes are not detected without write instrumentation.
- If events can be lost before the recorder sees them on both sides, no stream format detects it; the manifest's
  counts cover only what the producer counted.

## Test

```sh
python3 -W error -m unittest discover -s trace/service   # 75 tests on hand-written synthetic traces
```

The fixtures are a toy allocator and file service at different addresses and handles in each run (bases 0x2000 and
0x9000, handles 7 and 81), and a few worker threads. They cover each fixture of the contract (offsets, aliasing,
stale generations, defined and sentinel bytes, guards, unknown sizes, missing terminators, wrapped lengths, sampled
prefixes, the first divergence with its previous call and argument delta, swapped independent threads, reversed
notify and wait, dropped, omitted and duplicated events, drops), the five diagnosis classes with a real
`import_status.py` report (a static gap, a missing service and an unimplemented syscall, a reviewed handler with a
wrong output, a stall, and a report from another build or run), and every refusal.

Planted faults, each in a copy of the tool, each caught by the named tests:
- unknown pointers matched by first appearance: `test_unknown_pointer_is_never_matched`; every pointer matched that
  way: also `test_pointer_offset_5_fails` and `test_output_past_its_region_is_inconclusive`;
- sentinel bytes unchecked: `test_changed_sentinel_tail_fails`; guard bytes unchecked:
  `test_write_past_the_buffer_fails`; defined bytes compared only where they changed:
  `test_unchanged_defined_bytes_are_still_compared` and four more;
- drops ignored: `test_one_drop_fails`; a shorter native stream accepted: `test_shorter_native_stream_fails`;
- a sampled prefix accepted: `test_sampled_prefix_is_inconclusive` and `test_sampled_capture_policy_is_inconclusive`.
