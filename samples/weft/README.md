# Weft: Loom's sample title

![Weft running in Godot 4.7 on Forward+](../../docs/assets/weft.png)

Weft is a tiny made-up "game" that goes through the whole route B player path, the same path a real port takes,
without any game data:

```sh
nix develop ./nix
python3 samples/weft/make_disc.py ~/weft-disc                    # stands in for the player's own disc dump
python3 samples/weft/build.py ~/weft-disc --work ~/weft-build     # check, derive, build, guard, run
```

The second command checks the folder, lifts the executable, builds the extension with clang and opens the scene: a
field of pillars whose heights come from functions lifted out of the executable. Add `--probe FILE` to run it
headless and write a report instead, or `--no-run` to stop after the build.

## What each piece stands for

| Weft | In a real port |
|---|---|
| [`make_disc.py`](make_disc.py): a PARAM.SFO, a big-endian PowerPC executable and a PSARC holding the level, from a fixed seed | The player's own disc dump, already decrypted by the player |
| [`manifest.json`](manifest.json): the identity (TITLE_ID, APP_VER), sizes and SHA-256 of those three files | The title's manifest, pinned to the one supported version |
| [`steps.json`](steps.json): two derive steps | The title's conversion steps: the lift, scene and asset conversion, SPU carving |
| [`tools/lift_ppc.py`](tools/lift_ppc.py): turns the executable's functions into C++ in the lifter's output shape | The PPU lifter, which handles the whole instruction set, calls, branches and guest memory |
| [`tools/unpack_level.py`](tools/unpack_level.py): takes the level out of the archive | Asset and scene converters (Spindle, the PSARC reader, title tools) |
| [`extension/`](extension): a godot-cpp class that calls the lifted functions | The port's runtime: native platform services, the native SPU jobs, the graphics hooks |
| [`project/`](project): one scene, built from the derived level | The port's Godot project |
| [`build.py`](build.py): the five steps in order | The port's own build command |

## The five steps

1. **inputs:** [`pack/inputs/check.py`](../../pack/inputs) checks the folder against `manifest.json`. The identity is
   checked first, then the sizes and hashes. If it fails, nothing else runs and no work folder is made.
2. **derive:** [`localbuild/derive`](../../localbuild/derive) runs `steps.json`. The lift goes to
   `WORK/derived/lift` and the level to `WORK/derived/level`. A second run skips steps whose inputs and tools are
   unchanged.
3. **build:** [`localbuild/gdext`](../../localbuild/gdext) builds `libweft.so` with clang. That is the hand-written
   extension, allow-listed in `extension/sources.txt`, plus the lifted chunks, against the pinned godot-cpp. It
   installs the library into `WORK/project`, a copy of `project/`. The lifted symbols stay hidden.
4. **guard:** `derive.py guard` fails if any file in `samples/weft` is identical to a derived output, so lifted
   code or level data can't end up in the repository. `derive.py leaks` then fails if the built project holds the
   work folder's, the game folder's or the home folder's path.
5. **run:** Godot opens `WORK/project` with `--data WORK/derived/level`.

Everything made from the "game" stays under `WORK`. Nothing in it is ever committed or shipped.

## The lift stand-in

`lift_ppc.py` reads the executable's PT_LOAD segments and the function table at the start of its data segment. It
decodes each function from its entry to its `blr` and writes `ppu_recomp.h`, `ppu_recomp_000.cpp` and
`ppu_recomp_table.cpp`. Those are the same file names and table shape `localbuild/gdext` builds for a real lift.

It knows only the instructions Weft uses: `addi`/`li`, `addis`/`lis`, `mulli`, `ori`, `xori`, `andi.` (with CR0),
`add` and `rlwinm`. It stops on anything else and names the address and the word, the way a real lifter must fail
closed.

`make_disc.py` has its own `model()`, written from the PowerPC semantics apart from the lifter. The test runs every
lifted function inside Godot on seven inputs, including 0, 2^32−1 and 2^63, and compares each result with the
model.

## Tests

```sh
python3 -m unittest discover -s samples/weft/test        # the tools, no compiler or Godot needed
nix develop ./nix -c samples/weft/test/run_test.sh        # end to end; the flake's `sample` check
```

The end-to-end test:
- builds from a fresh synthetic disc and checks the probe report against the model (56 calls), and checks that the
  build used clang and that no lifted symbol is exported;
- runs the build again and checks that both derive steps were skipped and that the report is the same;
- refuses a changed executable (no work folder is made), the wrong version (`APP_VER 01.29, expected 01.00`), lifted
  code copied into the repository, a project without its extension, and a missing level;
- captures two Forward+ frames on Mesa lavapipe, which must not be blank and must differ.

The unit tests:
- the disc matches the manifest byte for byte;
- hand-checked encodings and model values;
- the lifter's refusals (an unknown instruction, not a PPC64 ELF, an entry outside the text) and a wrapping
  `rlwinm` mask;
- the level step's refusal, and the probe checker catching one wrong value.

The PSARC is stored uncompressed, so the disc's hashes don't depend on the zlib build.

## Replay

A fixed 120-tick fixture for replay tests, in two parts: the pad's poll boundaries, then the replay step in a
test-only variant of the extension. The pad schedule is `0:0x4000 1:-1,1,0,0.5,1,0/0.5`, polled once per tick
at `t / 60` seconds for the integer ticks `t = 0..119`. Each time is computed from the integer tick (`(double)t / 60`
in C, `float(t) / 60.0` in GDScript), never accumulated, never narrowed to 32 bits and with no epsilon.

```sh
nix develop ./nix -c samples/weft/test/replay_test.sh     # the flake's `replay` check
```

**The expected packets** ([`test/replay_model.py`](test/replay_model.py)) are written out by hand, 9 bytes per tick
(mask low, mask high, analog, LX, LY, RX, RY, L2, R2):

| Ticks, inclusive | Count | Packet |
|---|---:|---|
| 0-39 | 40 | `0 64 0 128 128 128 128 0 0`: the button has no duration, so it lasts 40 polls |
| 40-59 | 20 | `0 0 0 128 128 128 128 0 0` |
| 60-90 | 31 | `0 1 1 0 255 128 192 255 0`: from 1 s through 1.5 s inclusive; L2 over half sets `0x0100` |
| 91-119 | 29 | the neutral packet again |

The model works the same table out again from the schedule in exact rational arithmetic: an event starts on the
first poll at or after its time, and one with a duration `p/q` started at tick `s` is active while
`(t - s) * q <= 60 * p`. A unit test holds the two to each other.

**Poll boundaries** ([`test/check_poll_boundaries.py`](test/check_poll_boundaries.py)): the C pad player
([`fidelity/pad/test/synthetic_player.c`](../../fidelity/pad/test/synthetic_player.c), cut the way
[`compare_pad.py`](../../fidelity/pad) cuts a port's player, through [`test/poll_ticks.c`](test/poll_ticks.c)) and
port_kit's [`port_pad.gd`](../../addons/port_kit/input/port_pad.gd) (through [`test/poll_ticks.gd`](test/poll_ticks.gd))
each write one row per tick. [`test/check_replay.py`](test/check_replay.py) checks each side's rows on their own:
1. the shape first: one LF-terminated row per tick, ticks 0..119 in order. A missing, duplicate, reordered, extra or
   malformed row is a sequence error, reported before any packet is compared;
2. then all 1,080 bytes against the table, naming the first differing tick and field and the last good tick;
3. then the counts from the stream itself: 1,080 bytes and 71 active packets.

The players are only read. Each plant goes into a temporary copy, on both sides, and must be caught:

| Plant | Caught as |
|---|---|
| `>=` in the expiry test | packet mismatch at tick 90 |
| a 39-poll button budget | packet mismatch at tick 39 |
| tick 39 polled twice | sequence error: duplicate tick 39 |
| tick 60 skipped | sequence error: missing tick 60 |

**The replay step** is one tick of a shared integer transition ([`test/replay/weft_step.h`](test/replay/weft_step.h),
free of Godot types), modulo 2^64:

```
x = state + t;  then x = 257 * x + b for each packet byte b
y = r3 after lifted function t % 8 runs with r3 = x, on a zeroed context
state = 33 * state + y + t;  signal = y & 0xFFFF
record: "tick function x y state signal"   (decimal, decimal, then hex of widths 16, 16, 16 and 4)
```

The lifted function comes in through the production `WeftLift.call_function`, so the transition holds no lifted code
and no copy of what the functions compute. A tick out of order, a packet that isn't 9 bytes or a lift without 8
functions is refused with a status, apart from the result, and the state stays as it was. The model (make_disc's
`program()` and `model()`, with the same transition written again in Python) gives the expected records.

**A test-only variant of the extension** ([`test/replay_variant.py`](test/replay_variant.py)). `WeftReplayProbe`,
the class that binds `replay_step`, lives only under [`test/replay/`](test/replay); the player's extension and the
`WeftLift` API don't change. The driver assembles a second source root from the production allow-list without the
player's entry unit (`register_types.cpp`), plus the adapter and a test registration unit. Both entry units call the
same `weft_register_classes()` ([`extension/src/weft_classes.cpp`](extension/src/weft_classes.cpp)), and each binary
has one initializer. The variant goes through the same `localbuild/gdext` template with the strict source check on,
as `weft_replay`, with its own build, compiler cache and project folders, and reuses the player build's lift. No
CMake option or macro is involved, so nothing in a player's build folder can switch it on. Each Godot process loads
one variant only. In order:
1. **player:** `build.py`, unchanged, from a fresh synthetic disc;
2. **absence** ([`test/replay/absence_probe.gd`](test/replay/absence_probe.gd)): the player's project loads only
   `weft.gdextension`, `WeftLift` answers a public call (eight functions, function 0 on a fixed input), and then
   `WeftReplayProbe` doesn't exist and `WeftLift` has no `replay_step`. Hidden symbols make a negative `nm` scan
   insufficient, so the build is audited instead: every compiled source, linked object and header dependency must come
   from the production allow-list, the lift or godot-cpp (`ninja -t commands`, `ninja -t deps`). The packaged files
   must be exactly the project's own files, `bin/libweft.so` and `weft.gdextension`, with only that extension listed;
3. **test:** the variant is built, and the same audit must flag its adapter and test unit;
4. **positive** ([`test/replay/replay_probe.gd`](test/replay/replay_probe.gd)), in the variant's project:
   `WeftLift` with eight functions, a callable `WeftReplayProbe.replay_step` and the model's first record. Then the
   120 ticks, each packet polled from `port_pad.gd` at `float(t) / 60.0`, under seven controls that must all give
   the clean run's records: a rerun after reset; 2 and 4 ticks per frame; all ticks in one frame; a pause of five
   frames after tick 46 (no step in between: the next tick stays 47); tick 39 sent twice and tick 61 sent in place
   of 60 (each refused as a sequence error, the run then completing). `check_replay.py` compares the records with
   the model. One flipped bit in tick 47's signal is then named exactly (`tick 47 field signal`), while the final
   state and every even tick still agree: sampling them would miss it;
5. **player again** in the same work folder and build configuration: the same library bytes, and step 2 again;
6. **plants**, each of which must fail: the adapter built into a player extension and registered (the absence probe
   and the input audit both catch it), a player project without its extension, the positive probe in a test project
   without its extension, and test files packaged into the player's project.

With `--work DIR` everything is kept in DIR, which must be new or empty; by default a temporary folder is used.

## Art

Weft's look is plain boxes in Loom's palette, built in code. It has no textures or models. The screenshot is Loom's
own art (see [CREDITS.md](../../CREDITS.md)).
