# localbuild/gdext

A CMake template that builds a port's GDExtension, one shared library, from an **allow-listed** set of C and C++ sources. C++ classes go through godot-cpp at the shared pin; plain C code can use the interface header of the pinned Godot. A port's local build configures it with its own names and lists. Nothing here knows any title.

## Use

```sh
# C++ classes through godot-cpp (inside the nix shell, which sets PORT_GODOT_CPP):
cmake -S localbuild/gdext -B build -DPORT_NAME=myport \
  -DPORT_SOURCE_ROOT=/abs/src -DPORT_SOURCES=/abs/sources.txt -DGODOT_CPP_DIR=$PORT_GODOT_CPP \
  -DGODOT_CPP_PROFILE=/abs/profile.json -DPORT_PROJECT_DIR=/abs/godot-project
cmake --build build -j 8

# Or the C interface only:
mkdir iface && (cd iface && godot --headless --dump-gdextension-interface)   # header from the pinned Godot
cmake -S localbuild/gdext -B build -DPORT_NAME=myport \
  -DPORT_SOURCE_ROOT=/abs/src -DPORT_SOURCES=/abs/sources.txt -DGODOT_INTERFACE_DIR=$PWD/iface
```

## godot-cpp: one pin for every port

**The pin:** commit `7d69bf214ce5f4bd2a75ce9047f606bdd536e679`, which is godot-cpp 10.0.1-stable synced to Godot 4.8 (MIT). Other Godot plugins of the same projects already use it.

**Pinned Godot vs API version:**
- The pinned Godot is 4.7.2, so the template builds for API `4.7` by default (`GODOT_API_VERSION`). godot-cpp carries that API file.
- An extension built for an API loads in that Godot and every later 4.x.

**Where the checkout comes from:**
- The nix flake fetches godot-cpp by content hash (`packages.godot-cpp`) and the shells export `PORT_GODOT_CPP` and `PORT_GODOT_CPP_COMMIT`.
- A git checkout given as `GODOT_CPP_DIR` must be at `GODOT_CPP_COMMIT`, or configuring fails.
- A source tree without `.git`, from the nix store or an offline bundle, is checked by its fetcher's hash instead.

**Build profile:** `GODOT_CPP_PROFILE` is a JSON list of the engine classes the port uses, which keeps the bindings build short. godot-cpp's own core needs `OS` and `Engine`, so a profile must list them:

```json
{ "enabled_classes": ["RefCounted", "OS", "Engine"] }
```

**`GODOT_CPP_TARGET`:** `template_release` by default, or `template_debug`.

**Variables:**

| Variable | Meaning |
|---|---|
| `PORT_NAME` | Library and extension name: letters, digits and underscores |
| `PORT_SOURCE_ROOT` | Folder the allow-list's paths are relative to |
| `PORT_SOURCES` | The allow-list (below) |
| `GODOT_CPP_DIR` | godot-cpp checkout at the shared pin (`$PORT_GODOT_CPP`), for C++ classes |
| `GODOT_CPP_COMMIT`, `GODOT_API_VERSION`, `GODOT_CPP_TARGET`, `GODOT_CPP_PROFILE` | The pin a git checkout must match; API version (`4.7`); bindings target (`template_release`); build profile |
| `GODOT_INTERFACE_DIR` | Folder holding `gdextension_interface.h` dumped from the pinned Godot (C interface only). One of the two is required |
| `PORT_ENTRY` | Entry symbol, default `<PORT_NAME>_init`. Sources see it as the `PORT_ENTRY` macro |
| `PORT_INCLUDE_DIRS`, `PORT_DEFINES` | Extra include folders and definitions (CMake lists) |
| `PORT_PROJECT_DIR` | Optional: a Godot project to install into |
| `PORT_STRICT_SOURCES` | Default `ON`; see below |
| `PORT_COMPILER_CACHE`, `PORT_CCACHE_BASEDIR` | Optional compiler cache, off by default: `auto` (ccache from `PATH`) or a ccache path; also read from the environment. The base folder defaults to the build folder's grandparent; see below |
| `PORT_LINE_TABLES` | Optional, off by default (also read from the environment): line tables (`-gline-tables-only`), so `lift/ppu/crash_map.py` maps a crash to the lifted line and the guest block. The path maps keep the recorded names relative. Not with clang-cl yet |
| `PORT_LINK_ALL_ERRORS` | Optional, off by default (also read from the environment): report every link error (`-Wl,--error-limit=0`), not lld's first 20, for a pass that collects the undefined symbols in one link. lld stops at 20 without it; GNU ld, the default, lists them all anyway and gets a warning instead |
| `GODOT_COMPATIBILITY_MINIMUM` | Written to the `.gdextension` file; default `4.7` |

**Compiler:** clang, pinned to LLVM 21 (clang-cl on Windows later). The nix shell sets `CC=clang` and `CXX=clang++`. Without those, the template looks for clang itself. Configuring fails on another compiler, or on a clang off `PORT_CLANG_MAJOR`, unless `-DPORT_REQUIRE_CLANG=OFF`. Use that only where something really needs another compiler.

**Build settings:**
- C11 and C++17;
- hidden symbol visibility, so only the entry symbol is exported;
- position-independent code;
- `--no-undefined`, so a missing symbol fails the link instead of the game's start-up.

## Compiler cache (optional)

With `PORT_COMPILER_CACHE=auto` (CMake or environment), every compile goes through ccache, with `CCACHE_BASEDIR` set
to the folder that holds the work folders and the working folder left out of the hash. A clean rebuild, or a build
in another work folder, then takes unchanged objects from the cache. Two clean Weft builds in folders at different
depths share all 67 objects and give byte-identical libraries; on Weft a clean build drops from 6.4 s to 3.5 s.
The path maps below are what make the objects folder-independent. The Loom shell provides ccache. Without Nix,
install it yourself: it is optional and not pinned. Set `CCACHE_DIR` to choose where the cache lives.

## Paths stay out of the library

Every compile maps the build folder, `PORT_SOURCE_ROOT`, `PORT_LIFT_DIR` and `GODOT_CPP_DIR` to the fixed names
`build`, `src`, `lift` and `godot-cpp` (`-ffile-prefix-map`; `/clang:-ffile-prefix-map` under clang-cl). `__FILE__`
strings and debug paths then hold none of the player's folders, and two builds of the same inputs in different folders
give the same library. [`localbuild/repro`](../repro) checks this on Weft, and `derive.py leaks` checks every
built project for the player's folders. The Loom shell also sets `NIX_NO_SELF_RPATH`: otherwise `nix develop` links
every library with `-rpath <checkout>/outputs/out/lib`.

## The allow-list

One source path per line, relative to `PORT_SOURCE_ROOT`. Blank lines and `#` comments are ignored.

```
# sources.txt
entry.c
ppu/lifted_0000.cpp
spu_jobs/particles.cpp
```

**Only listed files are compiled.** Configuring fails when an entry:
- is missing;
- is absolute, or has a `.` or `..` part, a backslash or a wildcard;
- is listed twice;
- is not a `.c`, `.cc`, `.cpp` or `.cxx` file.

With `PORT_STRICT_SOURCES` (the default), configuring also fails when the root holds a C or C++ source the list lacks. So nothing is compiled, and nothing is left out, without anyone seeing it.

Together with `ci/guards/scrub.py --extra`, the list keeps excluded code (interpreters, key handling) out of the build: the list says exactly what goes in, and the guard checks what may exist at all.

## Lifted code (PORT_LIFT_DIR)

**What a lift is:** tens of thousands of functions in large chunk files: `ppu_recomp_NNN.cpp`, `ppu_recomp_table.cpp` and the shared `ppu_recomp.h`. It is generated on the player's machine and never committed.

**How the template builds it:** with `-DPORT_LIFT_DIR=DIR`, `lifted.cmake` builds the chunks matching `PORT_LIFT_PATTERN` as their own library, `<PORT_NAME>_lift`, and links it into the extension. They're generated, so they aren't in the hand-written allow-list. Lifted symbols stay hidden.

| Variable | Default | Meaning |
|---|---|---|
| `PORT_LIFT_KIND` | `OBJECT` | `OBJECT` puts the objects straight into the shared library; `STATIC` links an archive |
| `PORT_LIFT_UNITY` | `0` | A unity batch size: compile that many chunks per translation unit |
| `PORT_LIFT_JOBS` | `0` | Parallel chunk compiles, through a Ninja job pool. `0` sizes it from free memory, or from the cgroup's limit when lower (containers, systemd scopes), ÷ `PORT_LIFT_JOB_MB`, capped at the core count |
| `PORT_LIFT_JOB_MB` | `1024` | Memory one chunk compile may take (ESTIMATE from a frozen port: about 750 MB) |
| `PORT_LIFT_FLAGS` | `-O2` | Compile options for the chunks |
| `PORT_LIFT_RUNTIME_DIR` | this Loom's `lift/ppu/ps3recomp/runtime/ppu` | The lifter's runtime headers that every chunk includes (`ppu_vmx.h`, `ppu_setjmp.h`): an include folder of the lift and the extension, mapped to `lift-runtime/`. Configuring fails when either header is missing. A lift folder holds only the lifter's output |

**Measuring a build:**

```sh
python3 localbuild/gdext/measure.py BUILD --json report.json -- -DPORT_NAME=myport ... -DPORT_LIFT_DIR=/abs/lift
```

It configures with Ninja, then builds the lift library, then the extension, which by then is mostly the link. For each phase it reports the wall time, the peak memory of the whole process tree (every compiler and linker running at once) and the largest single process, sampled from `/proc`.

When a phase fails, `measure.py` also writes that phase's log to stderr, so a runner that keeps only the job log (the build server does not hand out the results of a failed job) still shows the cause. The server's job log keeps its first 1 MiB and drops the rest unmarked, so the output is held to 256 KiB and says what it left out: first every distinct linker `undefined symbol` / `undefined reference` and compiler `error:` line once, with its count (`x3 ...`), in first-seen order; then the last 100 lines of the log; then one `measure: N lines omitted ..., full log at <path>` line. If the distinct error lines alone exceed the budget, a `N distinct error lines omitted` line says so. Nothing is capped without a line. A passing run prints nothing extra. This is what a deliberate first link pass with `PORT_LINK_ALL_ERRORS` uses to collect every undefined symbol in one job.

**Synthetic lifts:** `test/synth_lift.py OUT --functions N --chunks K` writes a lift in the same shape: the context struct, generated register, memory and call bodies, and the function table. It is generated from a seed and has nothing from any game. Its header has `synth_lift_expect()`, the checksum a run of the first function must give, so a test can prove the lifted code linked and runs.

**On the build server:** `localbuild/remote` runs these builds on the shared build server, booked first, and fetches the measurements.

## Installing into a project

With `PORT_PROJECT_DIR`, each build:
- copies the library to `PROJECT/bin/lib<name>.so`;
- writes `PROJECT/<name>.gdextension` from `port.gdextension.in`;
- adds `res://<name>.gdextension` to `PROJECT/.godot/extension_list.cfg`, once.

Godot loads the extensions named in that list at start-up. The editor normally writes the list during an import, but nixpkgs' Godot 4.7.2 is reported to crash on `--headless --import` in GDExtension projects. Writing the list here means test runs, `--script` runs and exports don't need the import. open-net's Godot client test does the same.

## Limits

- **Platform:** Linux x86_64 only for now. Windows and macOS entries in the `.gdextension` file come with those builds.

## Tests

```sh
nix develop ./nix -c localbuild/gdext/test/run_test.sh    # about 90 s with 8 jobs (PORT_GDEXT_JOBS); synthetic only
```

`nix flake check ./nix` runs the same test in the Nix sandbox, as the check `gdext`.

**What the test does:**
- dumps the interface from the pinned Godot;
- builds `test/ext`, a C entry plus a C++ source, and checks that only the entry symbol is exported;
- installs it into `test/project`, checking that a rebuild doesn't list it twice;
- runs Godot headless with no import. The extension writes `entry=probe_init godot=4.7.2 answer=42`, which shows it loaded, reached the interface and linked the C++ code.

**Negative controls:** configuring must fail for:
- an unlisted source;
- a missing, parent-relative, absolute, wildcard, duplicate or header entry;
- a bad name.

It must also succeed with `PORT_STRICT_SOURCES=OFF`.

**Lifted-code checks:**
- a 3000-function synthetic lift is built as an OBJECT library through `measure.py`, and its report is checked;
- the extension is loaded in Godot, where the first lifted function must give the generator's checksum;
- a STATIC build with unity batches and 2 jobs links, with the lifted symbols hidden;
- `test/test_measure.py` (unit test, in the flake's `tests` check) runs `measure.py` with a fake `cmake` that fails with linker errors: the error lines appear on stderr once with their counts, the tail and the omitted-lines line follow, the budget overflow is reported, and a passing run prints nothing extra;
- an empty lift folder, a bad kind and a bad job count are refused.

**Compiler checks:**
- the default build uses clang;
- gcc is refused unless `PORT_REQUIRE_CLANG=OFF`;
- a clang off the pinned major is refused.

**godot-cpp checks:**
- builds `test/cppext`, a `PortProbeCpp` class with a bound `answer()` method, against `$PORT_GODOT_CPP` with a small profile;
- installs it and calls `answer()` from GDScript, which must return 42;
- configuring must fail for a git checkout off the pin, and when neither godot-cpp nor the interface is given.
- **native render target:** `PortRdTarget` (C++, `test/cppext/src/rd_target.cpp`) clears a 64x32 target on Godot's
  main RenderingDevice every frame and hands it to `Texture2DRD`, which is a route B port's render path. The test
  captures `rdcpp.tscn` on Forward+ (lavapipe) through `capture/` and checks the following:
  - the clear colour fills the screen at frame 5 and the switched colour at frame 30;
  - Forward+ and llvmpipe are recorded;
  - 30 of 30 frames were presented and none rejected;
  - under Compatibility, which has no RenderingDevice, every frame is rejected.
