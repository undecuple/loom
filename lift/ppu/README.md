# lift/ppu: the PPU lifter

The PPU lifter a route B port runs on the player's own executable: it reads the executable, finds its functions and
writes them out as C++ that the port compiles into its GDExtension. It only translates, ahead of time; nothing here
runs guest code.

It is [ps3recomp](https://github.com/sp00nznet/ps3recomp) (MIT) v0.19.0, commit
`ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5`, cut to the eight files the lift needs, with a series of 20 patches. The
first 16 give, byte for byte, the tree kz3-godot built (its `lifter/` at 88aee95); 3006 to 3009 were written in Loom.

| Path | What it is |
|---|---|
| `ps3recomp/` | The carried files: the result of the pin plus the series, and ps3recomp's `LICENSE` |
| `files.txt` | The eight carried paths: `tools/ppu_loader.py`, `find_functions.py`, `ppu_lifter.py`, `lift_audit.py`, `ppu_disasm.py`, `elf_parser.py` and the two headers the lifted code includes, `runtime/ppu/ppu_vmx.h` and `ppu_setjmp.h` |
| `series.txt`, `patches/` | The patch series, in order. Each patch holds only its hunks in the carried files; the runtime parts of the original patches are left out |
| `PINNED.txt`, `pinned.py` | The pin record: the commit and the SHA-256 of every patch and carried file. `pinned.py` checks it with no network and no checkout; `--write` rewrites it; `--print-pin` prints the [lifter pin id](#the-lifter-pin-id) |
| `pin_series.py` | Rebuilds the carried tree from a ps3recomp checkout and the series, and compares it (`--compare`); `--probe` tries more patches on top |
| `exec_string_ops.py` | The flake's `lifter` check: lifts lswi/stswi cases, builds them with clang and a small harness, runs them and compares every register and stored byte with a PowerISA model |
| `exec_single_moves.py` | Also in the `lifter` check: `--keep-nan-bits`. Every lfs and stfs form, straight, through fmr, fneg, fabs and into arithmetic, on numbers, denormals, infinities and both kinds of NaN, built with -O0 and -O2, run and compared with a model of the rules in IBM's PowerPC Book I; the C conversions planted back must be found; a file of functions changes only those, and without the option nothing changes |
| `override_check.py` | The stale-override check: pins each typed override (and each setjmp/longjmp row) to the hash of the function it replaces and of its lifted body, and fails when a dump or lifter change alters either; refuses a row whose `ppu-pin=` is not the current lifter pin id |
| `lift_coverage.py` | The lift report and count gate: every direct-branch target sorted into a class (data, lifted, needs a fixup, unreachable), unhandled-instruction markers, counts as JSON, and a per-title baseline of maximum and minimum counts |
| `dropped_calls.py` | The dropped-call check: every branch the lifter left out of the lifted C, and every import without a dispatch, by NID; fails on any that is not explained |
| `crash_map.py` | Maps a crash's native frames in the port library to the guest function they were lifted from (`func_XXXXXXXX` in the symbol table); with line tables (`PORT_LINE_TABLES=ON`) and the lift folder, also to the guest block (the `loc_` label above the line, exact) and the instruction in it (approximate). Reads glibc backtraces, `LIB+0xOFF` or bare offsets; `--json` writes `loom.crash-map/1` |
| `hot_funcs.py` | Ranks a profiler's samples (`perf script`, or collapsed stacks) by guest function: self and inclusive share, per frame with `--frames`, milliseconds with `--hz`; `diff` compares two runs and fails with `--max-rise` when a function's share rose by more than that many points |
| `native_map.py` | The library's symbols (llvm-nm) and which are lifted functions, shared by the two above |
| `test_import_stub.py` | Lifts, builds and runs made-up programs with one and with two TOCs whose functions call an import (`--hle-stubs`), and checks that each still has its own TOC after the call |
| `test_keep_nan_bits_guard.py` | `--keep-nan-bits`: the header it writes stops a `-ffast-math` build, which could fold the NaN test away; a plain build of the same lift compiles |
| `test_dropped_trap.py` | `--trap-dropped`: lifts, builds and runs a made-up program with one dropped `bl`, `b` and `bc` each, and checks that each reached one calls the handler once with its site and target, that a `bc` not taken calls nothing, that the markers and every other line are the same as without the option, and that without it the lift names no handler; a lifter with one kind's trap planted out must be caught. Without a C++ compiler, each test still checks the lift's text and is skipped where it would build |
| `test_site_hooks.py` | `--site-hooks`: lifts, builds and runs made-up programs with a hook before an instruction and in place of a range, computed data in registers, a handler's memory writes read by the lifted code, a site that is a loop's branch target, CR, CTR, LR and XER set by a handler, and a site in two bodies; each refusal (a branch, call, return, system call or trap in a range, a branch target inside it, a range past the end of its body, a body that begins inside it, an entry placed in no body, overlaps) and each pin (bytes, lifter); `--jobs 2` equals `--jobs 1`; `lift_coverage.py` and `lift_diff.py` read the output; eleven planted faults must each be caught by the test named in the file. Without a C++ compiler the text checks still run |
| `test_lifter_jobs.py` | Lifts one made-up program with each option, and with `--overrides`, `--setjmp`, `--longjmp`, `--insn-patches`, `--site-hooks`, `--names`, `--weak` and `--symbol-prefix`, at `--jobs 1` and `--jobs 2` (the worker processes), and checks that every output file is the same; a lifter whose workers lose `--trap-dropped` must be caught. With every option off, the lift must equal, byte for byte, that of the lifter with 3007 to 3009 taken back out (`git apply -R`), and with 3006 out too, differ only by its line in each import stub |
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

The last one needs a ps3recomp checkout and prints `PIN-SERIES OK 20 patches` with every file `same`. The flake's
`lifter` check (`python3 lift/ppu/exec_string_ops.py` and `exec_single_moves.py`, clang++ or `$CXX`) runs lifted code,
which the unit tests don't.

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

A lift in which the tool finds no function at all is an error (exit 2), never a clean result. A lifter change or a
new function list that leaves more targets without code, or lifts fewer functions, fails with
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

## The dropped-call check

After a lift, beside the count gate:

    python3 lift/ppu/dropped_calls.py --elf EBOOT.elf --recomp-dir LIFT_DIR --allow TITLE-dropped.txt

The lifter turns an import stub into a dispatch by NID only when its `--hle-stubs` list names the stub. When the list
lacks one, the lifter says nothing and does one of two things:
- **outside the code window** (`--code-end`, or the end of the function list) it drops the branch and leaves only a
  comment, `/* bl -> non-code 0x... */`. The game goes on as if the call had returned, with r3 as it was. A tail call
  (`b`) and a conditional branch (`bc`) are dropped the same way;
- **inside the window** it lifts the stub's own code, an indirect call through a table that nobody fills.

`dropped_calls.py` fails on both and names the import by library and NID, with the functions that lost the call. The
fix is to pass the full list, which `ppu_loader.py` writes as `NAME.imports.json`.

**What it reads.** The lifted C, not the executable's code: the C records exactly what the lifter dropped, so the
check repeats none of the lifter's rules for its code window and can't disagree with them. The executable gives only
its import table: which targets are imports, with their names. The lifted C then shows which of those have a dispatch.
A marker that says `-> non-code` in a form the check doesn't know is an error, and the tests run the carried lifter,
so a lifter that words it another way fails there first.

**The allow list.** The lifter also drops branches that were never code (a data word read as a branch). Each such
target needs a row in the port's `--allow` file, with the reason:

    # a comment line
    0x00030000 a data word read as a branch

A row can't allow an import, and a row that nothing drops any more fails, so the list never covers a later gap.

**The result.** One line per gap, then the verdict with the counts. `dropped` counts branches in the lifted C, where a
block that the lifter wrote twice counts twice:

    GAP 0x00010078 import libdemo NID 0x22222222: no dispatch; dropped bl 2 in func_00010000
    DROPPED-CALLS FAIL imports=4 dispatched=3 dropped=3 bl=3 b=0 bc=0 allowed=1 gaps=1

Exit 0, 1 on a gap or a bad row, 2 when an input proves nothing: a file that can't be read, no import table (as in a
library module), an import table that can't be read in full, no lifted function, or a marker in a form the check
doesn't know or outside every function. The output holds addresses and NIDs from the player's executable, so it stays
in an ignored local folder. The tests lift a synthetic program with the carried lifter and leave imports out of its
list.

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
    0001A2B0  # ppu-pin=273fbfcbcc0a the frame limiter
    setjmp 0001C000 status=8  # ppu-pin=273fbfcbcc0a

`check` refuses (one line each, exit 1) a row whose pin is not the current id of `--loom-pinned` (default this
folder's `PINNED.txt`): "was reviewed against lifter pin X (older), the lifter is now Y: compare the lifts (lift/diff),
review the override, then set ppu-pin=Y". It says older or newer when the git history of that `PINNED.txt` shows the
row's pin, and unknown otherwise (always unknown without git). A malformed pin, or `spu-pin=` in this PPU table, is an
error. A row with no pin is a `warning:` line, and an error when the table has a `# require-pinned` line or
`--require-pinned` is given. The setup doctor (`localbuild/doctor`) runs the same reader and comparison for the player.

## Changing the lifter

A change is a new patch at the end of `series.txt`, cut to the carried files, never an edit to `ps3recomp/` alone. Then
build the tree into an empty folder with `pin_series.py --out FOLDER` (it refuses one that isn't empty), copy the
changed files over `ps3recomp/`, run `pinned.py --write`, and check with `pin_series.py --compare lift/ppu/ps3recomp`.
Show the change's effect on each title's lift with `lift_diff.py`. Moving to a newer ps3recomp release means a new pin
and a rebased series, with `--probe` saying which patches upstream already took.
[`lift/upstream/check.py`](../upstream) checks a candidate commit first, offline and read-only: both base pins, the
listed paths, and each whole series replayed on it.

## Origin audit

Classes: **a** upstream ps3recomp, unchanged; **b** written in the KZ3 port (its frozen recomp port) or in Loom, with its own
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
| 3006 import stub saves the TOC | 1 | b | Written in Loom. The store every firmware import stub makes itself; `test_import_stub.py` runs it |
| 3007 keep NaN bits, an option | 7 | b | Written from IBM's PowerPC User Instruction Set Architecture, Book I, version 2.01, sections 4.6.2 to 4.6.4 |
| 3008 trap dropped branches, an option | 13 | b | Written in Loom; `test_dropped_trap.py` and `test_lifter_jobs.py` run it |
| 3009 site hooks, an option | 17 | b | Written in Loom; `test_site_hooks.py` and `test_lifter_jobs.py` run it |

89 hunks in all: 7 of class c in four patches, the rest b.

## Words that are no floats: `--keep-nan-bits`

A title may copy a word with `lfs` and `stfs` that is no float, such as a colour. The console keeps every bit. The C
conversions the two are lifted to make a signaling NaN's pattern quiet (0xFFA0C8BF becomes 0xFFE0C8BF), unless the
compiler folds the pair away, so two builds of one lift can differ. `--keep-nan-bits all` writes the console's rule at
every load and store of a single, and `--keep-nan-bits FILE` in the functions FILE names (entry addresses as the lift
names them, one a line; one that is no lifted function stops the lift). It is off by default, because it changes the text
of every function it applies to, and a port reviews its overrides against that text. Its cost has not been measured on a
whole title; it is limited to the functions the option applies to (every function with `all`). A store matters
only if its value came from an `lfs` with no arithmetic between. The header the option writes stops a build with
`-ffast-math`, which lets the compiler fold the NaN test away.

## Dropped branches that trap: `--trap-dropped`

The lifter drops a branch whose target is outside the code window (`--code-end`) and is no import stub: a `bl` becomes
a comment and the program goes on as if the call had returned, a `b` becomes a return, and a taken `bc` a return. In a
real lift such a branch is data read as code, or code that never runs; `/* bl -> non-code 0x... */` and its `b` and `bc`
forms mark each one. With `--trap-dropped`, each also calls the port's

    extern "C" void ps3_dropped_branch(ppu_context* ctx, uint32_t site, uint32_t target, const char* kind);

when it is reached (`site` and `target` are guest addresses, `kind` is `"bl"`, `"b"` or `"bc"`; a `bc` calls it only
when taken). The port's handler should stop with a report that names the site; if it returns, the lifted code does what
it does without the option. The option keeps each line's shape (a statement, `return ...;`, `if (...) return;`) and its
marker, so the lifter's own scans of the lifted text, and a list of dropped branches made from the markers, read the lift
the same either way. It is off by default: then the lift is the same as without the patch, and the header declares no
handler. A port that turns it on keeps the reason for each dropped branch in its allow list as before; the trap is what
happens if that reason turns out to be wrong.

## Native calls inside a lifted function: `--site-hooks`

`--overrides` replaces a whole function and `--insn-patches` switches one instruction for another at run time; neither
can call native code at an address in the middle of a function. A port that replaces a library's command writers by
typed functions meets large functions that also write command words inline: a few constant words and some computed
data stored through a pointer in the context, then the pointer bumped. `--site-hooks FILE` calls a native function
there, without rewriting the function:

    {"schema": "loom.site-hooks/1",
     "hooks": [{"addr": "0x00123450", "handler": "port_hook_a", "mode": "before",
                "code": "<SHA-256 of the 4 bytes at addr>", "ppu_pin": "<lifter pin id>"},
               {"addr": "0x00123460", "end": "0x00123470", "handler": "port_hook_b", "mode": "instead",
                "code": "<SHA-256 of the input's bytes of [addr, end)>", "ppu_pin": "<lifter pin id>"}]}

- `before` calls `void handler(ppu_context* ctx)` before the instruction at `addr` and goes on with it. `instead` calls
  it in place of the straight-line instructions `[addr, end)` and goes on at `end`. The handler reads and writes the
  registers (`gpr`, `fpr`, `cr`, `xer`, `ctr`, `lr`) and guest memory; the lifted code keeps all of them in the context,
  so the context is current at the call and read again after it. An `instead` handler does what the range's
  instructions did, including their effect on CR, XER, CTR and LR. The line also drains a pending trampoline, as a call
  does. The port defines the handler (`extern "C"`); each chunk that uses it declares it.
- **Pins.** `code` is the SHA-256 of the input's bytes in the range, `ppu_pin` the lifter pin id (`pinned.py
  --print-pin`) the hook was reviewed against, read from `--site-hooks-pinned PINNED.txt` (default: the `PINNED.txt` two
  folders above the lifter, in this tree). A different executable or any change to a carried file refuses the lift,
  naming the entry. The file of a real title holds hashes of its code: keep it in the title's private folder, never in
  Loom. The lifter reads the pins itself, so no second record is needed; a port may check the same pins earlier.
- **Every entry is placed.** A hook goes into every lifted body that holds its address: a function and each tail entry
  into it (a branch from another function to a mid-function address) get the call, so no path skips it. The lift prints
  one line per entry, `0x00123450 before port_hook_a: 2 bodies`, and stops, naming the entries, when one is placed in no
  body (an address no function covers, an import stub, a body the lifter cut short). It counts the bodies that are
  written: a duplicate body the lifter drops does not count, and a body of a function left to `--overrides` is counted
  separately, because the host's function replaces it.
- **Refused, naming the entry:** a range that holds a branch, call, return, system call or trap; a branch target
  inside it (a label of the body, or a body that begins there because another function branches or calls into it);
  a range that runs past the end of its body (a function end, or a tail the lifter capped); two entries at one address
  or one inside the range of another; a `--insn-patches` patch inside a range; a handler named like a lifted function.
  A branch to the first instruction or to `end` is fine. A computed branch (`bctr`) that lands inside a range cannot be
  seen: ranges are for straight-line code, and a port checks the site against the code.
- **CR fusion** (the lifter leaves out the CR write of a compare it folds into the next branch) is off in a body that holds
  a hook, since a handler may read any CR field; what that costs at run time is not measured. Every other body is the same.
  So a compare folded in another body (the caller, or the piece of the function that jumps here) can leave an old value in
  its CR field: a handler reads only CR fields the body it is in has set.
- **Saved registers** (the lifter turns the reload of a saved r14 to r31 into a copy taken at the function's entry) stay real
  loads in a body that holds a hook, since a handler may set any of them and an `instead` range hides its own instructions.
- `before` pins only the 4 bytes at `addr`: a change around the site is not seen, so a port that needs more pins the function.
- An unknown key, an empty or missing file and `--site-hooks-pinned` alone are refused. A build that caches lifts must list
  the hooks file among its inputs, or an edited file does not cause a new lift.
- Off by default: without the option the lift is the same, byte for byte. With more than one job each worker process gets
  the hooks. `lift_coverage.py` and `lift_diff.py` read the output as before (`test_site_hooks.py` runs both).

`test_site_hooks.py` lifts, builds and runs made-up programs: both modes, values computed in registers, memory written by
a handler and read by the lifted code, a site that is a loop's branch target, CR, CTR, LR and XER set by a handler, a
register set by a handler and spilled, a tail call a handler leaves pending, a site in two bodies; each refusal and each pin; `--jobs 2` against `--jobs 1`; and the planted faults it must catch (the
`PLANTS` table in the file names the test for each).

## Not carried

- **KZ2 patch 6012** (lswi/stswi). It was written when the lifter emitted those ops as no-op comments. Upstream has
  implemented lswi, lswx, stswi and stswx since v0.15.0 (commit 12158c45), with the same semantics; 6012 applied on
  top would only shadow upstream's handler. Both were built and run on the same cases (2026-12-20) with identical
  results, and `exec_string_ops.py` now guards upstream's handler.

## Known gaps

- On MinGW x64 only, `ppu_setjmp.h` includes `../platform/host_jmp_win64.h`, which is not carried. Linux and
  clang-cl builds don't take that branch.
- `stfs` of a double that is a number but has more precision or range than a single is rounded by the C conversion. Book I
  4.6.3 cuts the bits off instead, and leaves the result undefined below the single denormals. Compilers round with
  `frsp` or single arithmetic first, where both agree.
- Some comments inside the hunks point at files and switches of the KZ3 port (`tools/smoke/...`, `tools/spu/...`)
  that are not here. They are history. Each patch's description (the text above its first hunk) is a neutral summary
  of what it changes and why; its origin and credit are in the table above and in `NOTICE`.
