# Building a port on your machine

Ports built with Loom ship no game code and no game data. You build the game yourself, from your own copy, on your own
machine. This page describes what that looks like for any Loom port. [Weft](../samples/weft), the sample title, goes
through every step here with made-up data, so you can try the whole path before you use a real game.

## What you need

- **Your own copy of the game,** dumped from your disc, at the version the port supports. The port's own
  instructions name the version and the files.
- **Already decrypted.** The build takes the decrypted executable and files. It holds no keys and does no
  decryption.
- **The pinned toolchain:** Godot 4.7.2, clang 21 with lld, CMake, Ninja and godot-cpp at a fixed commit. Two ways
  to get it, with the same versions:
  - **With Nix:** `nix develop ./nix` (64-bit Linux).
  - **Without Nix:** `python3 localbuild/toolchain/toolchain.py fetch` downloads the official releases after one
    confirmation, checks each hash, and installs them in one folder;
    `eval "$(python3 localbuild/toolchain/toolchain.py env)"` puts them on `PATH`. There is an offline bundle for
    machines without network. Linux x86-64 is tested; Linux ARM64, Windows (clang-cl) and macOS (Apple silicon)
    are pinned but not yet tested. See [localbuild/toolchain](../localbuild/toolchain).
- **Disk space and memory** for the lift. A real game's lift is large; each port gives its own figures.

## What the build does

| Step | What happens | If it fails |
|---|---|---|
| **1. Check your files** | Each file's name, size and SHA-256 is checked against the port's manifest. The disc's identity (title ID and version) is checked first. | Nothing else runs. The report names each file that differs or is missing, and for the wrong version it says what it found (`APP_VER 01.29, expected 01.00`). An encrypted file is reported as encrypted, with what to supply instead. |
| **2. Derive** | The port's conversion steps run on your files: the lift (your executable becomes C++), SPU images, scenes and assets. Output goes to your work folder. | The step's own message says why. A failed step never looks finished, and the next run starts it again. |
| **3. Build** | The extension (the port's runtime plus your lift) is compiled with clang and installed into a copy of the port's Godot project in your work folder. | The compiler's output is in the build folder; the message names it. |
| **4. Guard** | A check that nothing made from your game is inside the port's source folder. | The file is named. Move it out of the source folder. |
| **5. Play** | Godot opens the project from your work folder. | The game says what is missing (an unbuilt extension, missing derived data). |

A second build reuses everything whose inputs haven't changed. Changing your files, the port's tools or the
toolchain reruns only the steps that depend on them. A step that reruns but writes the same files as before (a
lift after a lifter update that changed little, say) leaves those files' times alone, so only the parts that really
changed are compiled again. To also reuse compiled objects after a clean rebuild or in a new work folder, set
`PORT_COMPILER_CACHE=auto` before building (it needs ccache; the Loom shell has it).

## When something goes wrong

The port's setup doctor checks everything at once: your game, update and DLC folders against the port's manifests,
the toolchain, the port's copy of the lifter and its typed overrides against Loom's lifter pins, the Vulkan driver,
disk space and the machine. Its report is safe to paste when you ask for help: it
holds no folder paths, user or machine names, or hashes of your files. The port's guide gives the exact command; in
Loom it is

```
python3 localbuild/doctor/doctor.py --config PORT-doctor.json --input game=~/my-disc-dump [--input update=...]
```

## Where things go

- **Your game files:** where you keep them. The build only reads them.
- **The work folder** (you choose it): the derived data, the lift, the build and the playable project. It is made
  from your game, so keep it private. Don't share it, upload it or commit it.
- **The port's source:** unchanged. The guard checks this.

## Try it with Weft

```sh
nix develop ./nix                                        # or, without Nix:
# python3 localbuild/toolchain/toolchain.py fetch && eval "$(python3 localbuild/toolchain/toolchain.py env)"
python3 samples/weft/make_disc.py ~/weft-disc
python3 samples/weft/build.py ~/weft-disc --work ~/weft-build
```

Then try a refusal: change one byte of `~/weft-disc/PS3_GAME/USRDIR/EBOOT.ELF` and build again. The check fails
before anything is built.

## For port authors

Weft's [README](../samples/weft/README.md) maps each piece to a real port. A port supplies:
- its manifest (`pack/inputs`), and a doctor config naming the manifests of the game, updates and DLC, and its copy
  of Loom and typed-override tables, whose rows record the lifter pin they were reviewed at (`localbuild/doctor`);
- its `steps.json` and the tools behind it (`localbuild/derive`). Lift with the lifter's `--chunks N`, so that a
  relift changing one function rewrites one chunk and the rebuild compiles only that one;
- its extension sources and godot-cpp profile (`localbuild/gdext`);
- its Godot project;
- a build command that runs the five steps in this order.
