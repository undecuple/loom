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

## Art

Weft's look is plain boxes in Loom's palette, built in code. It has no textures or models. The screenshot is Loom's
own art (see [CREDITS.md](../../CREDITS.md)).
