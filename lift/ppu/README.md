# lift/ppu: the PPU lifter

The PPU lifter a route B port runs on the player's own executable: it reads the executable, finds its functions and
writes them out as C++ that the port compiles into its GDExtension. It only translates, ahead of time; nothing here
runs guest code.

It is [ps3recomp](https://github.com/sp00nznet/ps3recomp) (MIT) v0.19.0, commit
`ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5`, cut to the eight files the lift needs, with a series of 16 patches. The
carried tree is byte for byte the one kz3-godot builds (its `lifter/` at 88aee95).

| Path | What it is |
|---|---|
| `ps3recomp/` | The carried files: the result of the pin plus the series, and ps3recomp's `LICENSE` |
| `files.txt` | The eight carried paths: `tools/ppu_loader.py`, `find_functions.py`, `ppu_lifter.py`, `lift_audit.py`, `ppu_disasm.py`, `elf_parser.py` and the two headers the lifted code includes, `runtime/ppu/ppu_vmx.h` and `ppu_setjmp.h` |
| `series.txt`, `patches/` | The patch series, in order. Each patch holds only its hunks in the carried files; the runtime parts of the original patches are left out |
| `PINNED.txt`, `pinned.py` | The pin record: the commit and the SHA-256 of every patch and carried file. `pinned.py` checks it with no network and no checkout; `--write` rewrites it; `--print-pin` prints the [lifter pin id](#the-lifter-pin-id) |
| `pin_series.py` | Rebuilds the carried tree from a ps3recomp checkout and the series, and compares it (`--compare`); `--probe` tries more patches on top |
| `exec_string_ops.py` | The flake's `lifter` check: lifts lswi/stswi cases, builds them with clang and a small harness, runs them and compares every register and stored byte with a PowerISA model |
| `override_check.py` | The stale-override check: pins each typed override (and each setjmp/longjmp row) to the hash of the function it replaces and of its lifted body, and fails when a dump or lifter change alters either; refuses a row whose `ppu-pin=` is not the current lifter pin id |
| `lift_coverage.py` | The lift report and count gate: every direct-branch target sorted into a class (data, lifted, needs a fixup, unreachable), unhandled-instruction markers, counts as JSON, and a per-title baseline of maximum and minimum counts |
| `crash_map.py` | Maps a crash's native frames in the port library to the guest function they were lifted from (`func_XXXXXXXX` in the symbol table); with line tables (`PORT_LINE_TABLES=ON`) and the lift folder, also to the guest block (the `loc_` label above the line, exact) and the instruction in it (approximate). Reads glibc backtraces, `LIB+0xOFF` or bare offsets; `--json` writes `loom.crash-map/1` |
| `hot_funcs.py` | Ranks a profiler's samples (`perf script`, or collapsed stacks) by guest function: self and inclusive share, per frame with `--frames`, milliseconds with `--hz`; `diff` compares two runs and fails with `--max-rise` when a function's share rose by more than that many points |
| `native_map.py` | The library's symbols (llvm-nm) and which are lifted functions, shared by the two above |
| `synth_ppc.py`, `synth_elf.py` | A synthetic PPC64 program (hand-encoded, no game code), and a minimal big-endian ELF64 writer with fake lift output, for the tests |
| `NOTICE` | The credits for outside work in the series, with the MIT notice |

## Use

    python3 lift/ppu/ps3recomp/tools/ppu_lifter.py EBOOT.ELF -o OUT [--functions FILE] [--hle-stubs FILE] ...

The lifter's own `--help` lists every option. A port wraps this call in its build; the lift's output and the
player's executable stay on the player's machine.

## Crashes and hot functions

    python3 lift/ppu/crash_map.py --lib libport.so --lift LIFT_DIR --log crash.txt
    perf record -F 999 -g -p PID -- sleep 20; perf script -F comm,tid,time,event,ip,sym,dso > run.txt
    python3 lift/ppu/hot_funcs.py rank run.txt --frames 1200 --hz 999 --json a.json
    python3 lift/ppu/hot_funcs.py diff a.json b.json --max-rise 2

Both need the LLVM tools (`llvm-nm`, `llvm-symbolizer`), which the Loom shell has. The guest block needs a library
built with `PORT_LINE_TABLES=ON` (localbuild/gdext); without it a frame maps to its guest function only. Their output
holds addresses and counts, never paths.

## Checks

    python3 lift/ppu/pinned.py                     # the carried files and patches are the recorded ones
    python3 -m unittest discover -s lift/ppu       # pin record and id, pin_series, a lift of synth_ppc.py, determinism
    python3 lift/ppu/pinned.py --print-pin         # the lifter pin id that override rows record
    python3 lift/ppu/pin_series.py --toolkit PS3RECOMP_CHECKOUT --commit ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5 \
        --files lift/ppu/files.txt --series lift/ppu/series.txt --dir loom=lift/ppu/patches --compare lift/ppu/ps3recomp

The last one needs a ps3recomp checkout and prints `PIN-SERIES OK 16 patches` with every file `same`. The flake's
`lifter` check (`python3 lift/ppu/exec_string_ops.py`, clang++ or `$CXX`) runs lifted code, which the unit tests
don't.

## The lifter pin id

A typed override is reviewed against one lifter, and its row says which: the lifter pin id, 12 hex digits that
`python3 lift/ppu/pinned.py --print-pin` prints (`lift/spu/pinned.py --print-pin` for the SPU lifter). `lifter_pin()`
in `pinned.py` is the one definition; `override_check.py` and the setup doctor call it.

The id is the first 12 hex digits of the SHA-256 of `PINNED.txt`'s `toolkit` line and `file` lines only, in file order,
each exactly as written, joined by a newline with a trailing newline.

- **What it covers:** everything Loom controls that decides the lift's output: the ps3recomp commit and the SHA-256 of
  every carried file after the series is applied. `pinned.py` fails unless every path in `files.txt` (and `LICENSE`)
  has its `file` line with the hash of its current contents, so no carried file can be left out.
- **What it leaves out:** the `patch` lines. A patch change that leaves every carried file the same (its header, its
  description, a hunk comment trimmed outside the carried files) keeps the id, so ports don't re-review for wording.
  Any change to a carried file moves it.
- **Not in it:** a port's own lift options, override table and inputs. Those belong to the port's lift record and
  gate (the lift report and count gate below, and the override pins file).

`test_lifter_pin.py` checks the definition against an independent computation, that a changed `patch` line keeps the
id and a changed `file` or `toolkit` line moves it, that a planted change to each carried file of each tree (in a
copy) moves it, that a patch-only change keeps it, and `--print-pin` for both trees.

## The lift report and count gate

After a lift, on the player's machine or in a port's CI:

    python3 lift/ppu/lift_coverage.py --elf EBOOT.elf --functions functions.json --recomp-dir LIFT_DIR \
        --code-end 0x... --toc 0x... --json coverage.json --baseline TITLE-baseline.json

It repeats the lifter audit's census of direct-branch targets and says, for every target outside a listed function
start, whether it is data, lifted after all, needs a fixup (a lifted branch with no code to land on, which is a fatal
dispatch miss at run time) or unreachable. The baseline is the title's count gate and lives in the port, with counts
only (schema `loom.lift-baseline/1`):

    {"schema": "loom.lift-baseline/1",
     "max": {"gap fixup:direct": 0, "mid cross:missing": 0, "markers code": 0},
     "min": {"lifted functions": 60000}}

A lifter change or a new function list that leaves more targets without code, or lifts fewer functions, fails with
`LIFT-COVERAGE FAIL`. A count better than its bound is reported so the bound can be tightened. `--audit-log
lift_audit.log` also compares the decoded-word, GAP and MID-FUNC totals with the lifter's audit; a total that
differs or that the log lacks (an empty or cut-off log) fails. Every failure, of a bound or of the audit, is
collected before anything is written: the exit status, the last line (`LIFT-COVERAGE OK` or `LIFT-COVERAGE FAIL
<first failure> (and N more)`) and the JSON's `gate.failures`, which port_kit's status dock shows, always agree.
`--lists DIR` writes the addresses of each class, and `edges.txt` with every classified branch edge and its owners;
they come from game code, so DIR must be an ignored local folder.

**Label ownership** (classifier `label-ownership/1`, named in the JSON). A label is credited only to the function
body that emitted it, and a source or target inside overlapping extents (a function the lifter extended past its
listed end into the next one) has every covering function as a possible owner, not just the nearest start. Each
direct branch into a MID-FUNC target or a GAP target with a label is classified on its own: `intra:label`
when every possible source body emitted the target's label, `intra:extent` when one function covers both ends but
emitted no label (counted as `mid intra unverified`), `cross:lifted` at a table entry, `cross:missing`, `gap-source`,
`ambiguous:owner` when the owners can't decide it, and `call:unverified` for a `bl`/`bla` that reaches only a local
label (a call needs a callable entry). The target's bucket takes its worst edge: missing, unresolved, uncovered
source, covered entry, intra. `unresolved` counts the ambiguous and unverified edges into MID-FUNC targets; `labels
shared` the labels more than one body emitted. A GAP target with an emitted label stays `gap lifted:label` whatever
its edges, since lifted code is there; by its worst edge it is also counted in `gap label cross:missing`, `gap label
unresolved` or `gap label intra unverified` (every edge local, at least one by extent only). These three were
uncounted before this classifier (hidden inside `lifted:label`), so look at them on a real lift before bounding them;
a baseline bounds them only by name, and no other bound implies them. Jump tables add no direct edges: the lifter's `switch` case arms (`case 0x...u: goto
loc_...`) are the only case evidence, `jump-table cases unlabelled` counts arms whose label their body lacks, and
`indirect jumps unknown` counts `bctr` words in lifted functions with no case evidence. A baseline that bounds `mid
cross:missing` also bounds `unresolved` and `jump-table cases unlabelled` at 0 unless it names them, so a failure
can't pass by moving into a new bucket. The GAP and MID-FUNC totals and the audit cross-check are unchanged.
The tests lift `synth_ppc.py` twice and compare the two outputs with [`lift/diff`](../diff) (`--expect-same`).

How the move was checked (2026-12-20): `pin_series.py --compare` against kz3-godot's carried tree gave all eight files
`same`. Then this lifter and kz3-godot's each lifted `synth_ppc.py` (8 functions) and kz3-godot's own L1 synthetic
guest (17 functions); `lift_diff.py --expect-same` and `diff -r` found each pair of outputs identical.

## The stale-override check

A typed override is a row of the lifter's `--overrides` table: the port's host body takes over `func_<addr>`, and the
game's own code stays callable as `func_<addr>__lifted`. The override was written for one function as one executable
holds it and as one lifter lifts it. When either changes, the override can be wrong without any error, so the port
pins each row and checks the pins in every build:

    python3 lift/ppu/override_check.py record --table OVERRIDES --elf EBOOT.elf --functions F --lift LIFT_DIR
    python3 lift/ppu/override_check.py check  --table OVERRIDES --elf EBOOT.elf --functions F --lift LIFT_DIR

**The pins file is never committed.** Its hashes come from game code and its lift, so it lives in an ignored folder,
by default `local/override-pins.txt` (`--pins` names another), and both commands refuse a path that git tracks or
doesn't ignore.

A pins file (`loom.override-pins/1`, one per title) holds per row the address, the SHA-256 and size
of the function's bytes, and the SHA-256 of its lifted body with comments and spacing removed: hashes only, never
bytes, names or descriptions. `check` fails on a changed code hash (another dump), a changed lift hash (the lifter
emits other code; `lift/diff` shows what), a row that starts no listed function, a row without a pin or a pin without
a row, and a row with no lifted body. After reviewing the override against the change, `record` writes the new pins.

**Row pins.** Each row of the table also records the lifter pin id it was reviewed against, as the first word of its
comment, so a lifter change is caught even before a relift measures it:

    # require-pinned
    0001A2B0  # ppu-pin=0c6400d3c3bf the frame limiter
    setjmp 0001C000 status=8  # ppu-pin=0c6400d3c3bf

`check` refuses (one line each, exit 1) a row whose pin is not the current id of `--loom-pinned` (default this
folder's `PINNED.txt`): "was reviewed against lifter pin X (older), the lifter is now Y: compare the lifts (lift/diff),
review the override, then set ppu-pin=Y". It says older or newer when the git history of that `PINNED.txt` shows the
row's pin, and unknown otherwise (always unknown without git). A malformed pin, or `spu-pin=` in this PPU table, is an
error. A row with no pin is a `warning:` line, and an error when the table has a `# require-pinned` line or
`--require-pinned` is given. The setup doctor (`localbuild/doctor`) runs the same reader and comparison for the player.

## Changing the lifter

A change is a new patch at the end of `series.txt`, cut to the carried files, never an edit to `ps3recomp/` alone.
Then rebuild `ps3recomp/` with `pin_series.py --out`, run `pinned.py --write`, and show the change's effect on each
title's lift with `lift_diff.py`. Moving to a newer ps3recomp release means a new pin and a rebased series, with
`--probe` saying which patches upstream already took.

## Origin audit

Classes: **a** upstream ps3recomp, unchanged; **b** written in the KZ3 port (its frozen recomp port), with its own
tests; **c** written after outside MIT work, credited in `NOTICE` and [CREDITS.md](../../CREDITS.md). Two
independent reads agree (kz3-godot's audit of its build kit, and a keyword read of the carried hunks for this move):
nothing GPL-derived, SDK-derived or proprietary.

| File or patch | Hunks | Class | Origin |
|---|---|---|---|
| `tools/ppu_loader.py`, `find_functions.py`, `lift_audit.py`, `ppu_disasm.py`, `elf_parser.py` | | a | Unchanged upstream v0.19.0 |
| `tools/ppu_lifter.py`, `runtime/ppu/ppu_vmx.h`: upstream lines | | a | Upstream v0.19.0. Their comments name RPCS3 as a behaviour reference, and one opcode-name table says it is "from PowerISA / RPCS3 PPUOpcodes.h"; that is upstream's own text |
| 1018 host overrides | 5 | b | The host may override lifted functions |
| 1091 inline guest loads | 1 | c | The page-byte gate follows soyjxck/ps3recomp (MIT); the code was written in the KZ3 port |
| 1111 coherent raw stores | 2 | c | Adapted from JonathanDC64/ps3recomp pull request #38 (MIT): that fork fixed the SPU side, this the store side |
| 1115 trampoline TEB slot | 1 | b | Uses the documented x64 Windows TLS-slot offset |
| 1116 guest setjmp/longjmp host frames | 13 | b | Creates `ppu_setjmp.h`; only the C library's setjmp/longjmp |
| 1163 floating point tests NaN first | 2 | c | Written after Project Vekta patch 3008 (MIT), not copied |
| 1165 `__restrict` context switch | 2 | c | Written after Project Vekta patch 3030 (MIT), not copied |
| 1166 frameless longjmp without the C runtime | 1 | b | The same change as patch 7066 of a sibling port by the same maintainer |
| 1173 VMX SSE helpers | 3 | b | Standard SSE4.1/FMA intrinsics, bit-identity tested against the scalar code. One comment's machine name is replaced with "the test machine" (as kz3-godot's `fixups.sed` does) |
| 1176 raw16 always_inline | 1 | b | Two declarations and a comment |
| 2082 store notes | 8 | b | From the KZ3 port's own texture-writer work |
| 2219 store gate | 3 | b | Own design and test |
| 2236 main-thread cost | 13 | b | Standard intrinsics; mcfgthread is named only as a profile entry |
| 2245 wide vr stores | 8 | b | The `#else` arm of each macro is upstream's emitted text moved into a macro (a); the SSE arm is the KZ3 port's |
| 3004 jump-table hints | 1 | b | From the KZ3 port's analysis of one dispatcher |
| 3005 overrides header | 4 | b | Upstream took the stable chunks (its PR 254); the separate `ppu_overrides.h` remains |

68 hunks in all: 7 of class c in four patches, the rest b.

## Not carried

- **KZ2 patch 6012** (lswi/stswi). It was written when the lifter emitted those ops as no-op comments. Upstream has
  implemented lswi, lswx, stswi and stswx since v0.15.0 (commit 12158c45), with the same semantics; 6012 applied on
  top would only shadow upstream's handler. Both were built and run on the same cases (2026-12-20) with identical
  results, and `exec_string_ops.py` now guards upstream's handler.

## Known gaps

- On MinGW x64 only, `ppu_setjmp.h` includes `../platform/host_jmp_win64.h`, which is not carried. Linux and
  clang-cl builds don't take that branch.
- Some comments inside the hunks point at files and switches of the KZ3 port (`tools/smoke/...`, `tools/spu/...`)
  that are not here. They are history. Each patch's description (the text above its first hunk) is a neutral summary
  of what it changes and why; its origin and credit are in the table above and in `NOTICE`.
