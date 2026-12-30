{
  description = "Loom: shared Godot 4.7.2 development shells for native Godot ports";

  # Pinned by nix/flake.lock to the same nixpkgs revision kz2-godot used (151fa4e8), which provides Godot 4.7.2.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      godotVersion = "4.7.2";
      # nixpkgs reports "4.7.2-stable"; compare the release number only.
      godot =
        if builtins.head (pkgs.lib.splitString "-" pkgs.godot_4.version) == godotVersion then pkgs.godot_4
        else throw "loom: expected Godot ${godotVersion}, the pinned nixpkgs has ${pkgs.godot_4.version}";
      # godot-cpp, the C++ bindings every port's GDExtension builds with: one pin for all ports (the commit open-net
      # and kz3-godot already use, 10.0.1-stable synced to Godot 4.8; it carries the 4.7 API file). Fetched by hash,
      # never committed; MIT. localbuild/gdext checks a git checkout against the same commit.
      godotCppCommit = "7d69bf214ce5f4bd2a75ce9047f606bdd536e679";
      godotCpp = pkgs.fetchFromGitHub {
        owner = "godotengine";
        repo = "godot-cpp";
        rev = godotCppCommit;
        hash = "sha256-kVP7PH40b2JgTO21CkLoEijFO8kUjO3HeUiAbaqOf3g=";
      };
      # The ports' compiler: clang everywhere (clang-cl on Windows), pinned to LLVM 21, the same LLVM
      # the pinned Mesa's llvmpipe uses. gcc stays in the shell only for what needs it.
      clangMajor = "21";
      llvm = pkgs.llvmPackages_21;
      clang =
        if builtins.head (pkgs.lib.splitString "." llvm.clang.version) == clangMajor then llvm.clang
        else throw "loom: expected clang ${clangMajor}, the pinned nixpkgs has ${llvm.clang.version}";
      # The repository root (this flake lives in nix/).
      root = ../.;

      # Packages every port's full shell needs: Godot, Python, clang (with lld; gcc kept for what needs it), CMake and
      # Ninja, the bwrap sandbox, a hidden X server
      # with Mesa software rendering (llvmpipe GL and lavapipe Vulkan), and the capture helpers.
      basePackages = [
        godot pkgs.python3 clang llvm.lld llvm.llvm pkgs.gcc pkgs.cmake pkgs.ninja pkgs.ccache pkgs.bubblewrap
        pkgs.xorg-server pkgs.xauth pkgs.openbox pkgs.xwininfo pkgs.imagemagick pkgs.ffmpeg
      ];
      fixturePackages = [ pkgs.coreutils pkgs.gnugrep godot pkgs.python3 clang pkgs.gcc pkgs.xorg-server ];
      baseEnv = {
        PORT_GODOT_VERSION = godotVersion;
        # clang is the default C and C++ compiler; PORT_CLANG_MAJOR is the pin. CC and CXX are set in shellHook, because
        # the gcc wrapper's setup hook would otherwise set them to gcc after these attributes.
        PORT_CLANG_MAJOR = clangMajor;
        shellHook = "export CC=clang CXX=clang++";
        PORT_MESA = "${pkgs.mesa}/lib/dri";
        # Mesa's lavapipe (software Vulkan), for headless Forward+ runs: capture/run.sh --vulkan.
        PORT_VULKAN_ICD = "${pkgs.mesa}/share/vulkan/icd.d/lvp_icd.x86_64.json";
        # godot-cpp at the shared pin (localbuild/gdext -DGODOT_CPP_DIR=$PORT_GODOT_CPP).
        PORT_GODOT_CPP = "${godotCpp}";
        PORT_GODOT_CPP_COMMIT = godotCppCommit;
        # Inside `nix develop`, stdenv adds "-rpath $out/lib" to every link, and $out is a folder under the current
        # one: the player's checkout path would end up in every library's RUNPATH (derive.py leaks found it).
        NIX_NO_SELF_RPATH = "1";
      };

      # mkShell { packages ? [ ], env ? { }, fixtures ? false }: a port's development shell.
      # packages and env are added to the shared ones; fixtures = true starts from the minimal CI set.
      mkShell = { packages ? [ ], env ? { }, fixtures ? false }:
        pkgs.mkShellNoCC ({ packages = (if fixtures then fixturePackages else basePackages) ++ packages; }
          // baseEnv // env);

      tests = pkgs.runCommand "loom-tests" { nativeBuildInputs = [ pkgs.python3 pkgs.git clang llvm.llvm ]; } ''
        cp -r ${root}/fidelity ${root}/pack ${root}/capture ${root}/ci ${root}/localbuild ${root}/lift ${root}/docs ${root}/samples ${root}/sandbox \
          ${root}/nix ${root}/addons ${root}/trace ${root}/VERSION ${root}/CHANGELOG.md .
        chmod -R u+w .
        python3 -W error::ResourceWarning -m unittest discover -s fidelity
        python3 -W error::ResourceWarning -m unittest discover -s pack/inputs
        python3 -W error::ResourceWarning -m unittest discover -s capture
        python3 -W error::ResourceWarning -m unittest discover -s capture/test
        python3 -W error::ResourceWarning -m unittest discover -s ci/titles
        python3 -W error::ResourceWarning -m unittest discover -s ci/runner
        python3 -W error::ResourceWarning -m unittest discover -s ci/guards
        python3 -W error::ResourceWarning -m unittest discover -s localbuild/derive
        python3 -W error::ResourceWarning -m unittest discover -s localbuild/doctor
        python3 -W error::ResourceWarning -m unittest discover -s localbuild/repro
        python3 -W error::ResourceWarning -m unittest discover -s localbuild/repin
        python3 -W error::ResourceWarning -m unittest discover -s localbuild/switches
        python3 -W error::ResourceWarning -m unittest discover -s localbuild/gdext/test
        python3 -W error::ResourceWarning -m unittest discover -s ci/goals
        python3 -W error::ResourceWarning -m unittest discover -s pack/psarc
        python3 -W error::ResourceWarning -m unittest discover -s pack/gltf
        python3 -W error::ResourceWarning -m unittest discover -s pack/store
        python3 -W error::ResourceWarning -m unittest discover -s fidelity/scene
        python3 -W error::ResourceWarning -m unittest discover -s fidelity/placement/test
        python3 -W error -m unittest discover -s lift/spu
        python3 -W error -m unittest discover -s lift/diff
        python3 -W error -m unittest discover -s lift/ppu
        python3 -W error -m unittest discover -s lift/upstream
        # The carried lifters are the recorded pin and patch series.
        python3 -I lift/ppu/pinned.py
        python3 -I lift/spu/pinned.py
        python3 -W error -m unittest discover -s lift/imports
        python3 -W error -m unittest discover -s trace/service
        python3 -W error -m unittest discover -s addons/port_kit/native/devjobs
        python3 -W error -m unittest discover -s addons/port_kit/native/bcheck
        python3 -W error -m unittest discover -s samples/weft/test
        python3 -W error -m unittest discover -s localbuild/toolchain/test
        python3 -W error -m unittest discover -s localbuild/use/test
        python3 -W error -m unittest discover -s ci/check
        python3 -W error::ResourceWarning -m unittest discover -s ci/export
        # The repository passes its own key scrub gate. The --public wording rule needs a private-word list from outside
        # the tree, which this sandbox has not: it is run by hand on every export (ci/export/README.md, step 4).
        python3 -I ci/guards/scrub.py --root ${root} --walk --allow ${root}/ci/guards/scrub.allow
        # CREDITS.md agrees with every file's copyright header.
        python3 -I ci/guards/credits.py --root ${root}
        # No private, game-derived or generated paths; every relative Markdown link resolves.
        python3 -I ci/guards/paths.py --root ${root} --walk --allow ${root}/ci/guards/paths.allow
        python3 -I ci/guards/links.py --root ${root} $(find ${root} -name '*.md' -not -path '*/.git/*')
        python3 -I ci/guards/endcodes.py --root ${root} --allow ${root}/ci/guards/endcodes.allow
        touch $out
      '';
      # A check named in mayNotRun can say that this machine cannot run it (exit 77, one line with the reason): its output
      # is then "NOT RUN: <reason>", which CI names in its result (ci/check/may_not_run.sh, ci/runner/result.py). Any
      # other check that skips itself fails.
      mayNotRun = [ "sandbox" ];
      # The Godot-running suites as checks of their own, in the Nix sandbox: the same scripts the README gives, with
      # the full shell's packages and variables, a private HOME and every core. Synthetic data only.
      godotCheck = name: script: pkgs.runCommand "loom-${name}" ({
        nativeBuildInputs = basePackages ++ [ pkgs.git pkgs.which ];
      } // builtins.removeAttrs baseEnv [ "shellHook" ]) ''
        cp -r ${root}/. src
        chmod -R u+w src
        cd src
        patchShebangs --build . >/dev/null
        export HOME=$TMPDIR/home XDG_CACHE_HOME=$TMPDIR/cache XDG_DATA_HOME=$TMPDIR/data XDG_CONFIG_HOME=$TMPDIR/config
        mkdir -p "$HOME"
        export CC=clang CXX=clang++ PORT_GDEXT_JOBS=$NIX_BUILD_CORES TMPDIR
        ${if builtins.elem name mayNotRun
          then "bash ci/check/may_not_run.sh $out ${name} ${pkgs.lib.escapeShellArg script}" else script}
        touch $out
      '';
    in {
      lib.${system} = { inherit mkShell godotVersion godotCppCommit clangMajor; };
      packages.${system} = { inherit godot clang; godot-cpp = godotCpp; default = godot; };
      devShells.${system} = {
        default = mkShell { };
        fixtures = mkShell { fixtures = true; };
      };
      checks.${system} = {
        inherit tests;
        # Hidden display, frame dumps and image checks on llvmpipe (GL) and lavapipe (Vulkan Forward+).
        capture = godotCheck "capture" "capture/test/run_test.sh";
        # GDExtension template: C probe, godot-cpp at the pin, lifted code, clang only, refusals.
        gdext = godotCheck "gdext" "localbuild/gdext/test/run_test.sh";
        # gdext's optional compiler cache: a second clean Weft build in another folder compiles nothing.
        ccache = godotCheck "ccache" "localbuild/gdext/test/weft_ccache.sh";
        # Remote kit against a fake runner: booking gate, staging, hold and gdext end to end.
        remote = godotCheck "remote" "localbuild/remote/test/run_test.sh";
        # Converter transforms (C ABI): built with clang, warnings as errors, and loaded through ctypes.
        geometry = godotCheck "geometry" "pack/geometry/test/run_test.sh";
        # port_kit installed in a temporary project: viewer checks headless, the demo yard on Forward+, a refusal.
        port_kit = godotCheck "port_kit" "addons/port_kit/test/run_test.sh";
        # The private namespace: isolation, .git masks, local/ and its external store, sections, reference binds.
        sandbox = godotCheck "sandbox" "sandbox/test/run_test.sh";
        # port_pad.gd against an independent C pad player, poll by poll, at 30 and 60 Hz.
        pad = godotCheck "pad" "python3 -W error::ResourceWarning -m unittest discover -s fidelity/pad/test -v";
        # The native job ABI and the bit-exact gate harness, on synthetic job bodies with planted faults.
        devjobs = godotCheck "devjobs" "addons/port_kit/native/test/devjobs/run_test.sh";
        # The job bench on the demo bodies: stats, baselines and per-port bars on a deterministic tick clock, refusals.
        devjobs_bench = godotCheck "devjobs_bench" "addons/port_kit/native/test/devjobs/bench_test.sh";
        # The behaviour check of native PPU rewrites: synthetic lifted functions against an independent reference runner.
        bcheck = godotCheck "bcheck" "addons/port_kit/native/test/bcheck/run_test.sh";
        # The native LZMA decoder: bit-exact against liblzma, must-fail streams and a fuzz pass, under ASan and UBSan.
        lzma = godotCheck "lzma" "addons/port_kit/native/test/lzma/run_test.sh";
        # NULL_ZERO placeholder bodies: declared outputs zeroed, completion once, refusals, plant, ASan and UBSan.
        nullzero = godotCheck "nullzero" "addons/port_kit/native/test/nullzero/run_test.sh";
        # The HLE dispatch table and service registry: refusals, typed misses, the listing through import_status,
        # ASan, UBSan and TSan, and planted faults.
        hle = godotCheck "hle" "addons/port_kit/native/test/hle/run_test.sh";
        # The job profiler: per-key, per-frame counts, history, threads, plant, ASan, UBSan, TSan, and the reader.
        jobprof = godotCheck "jobprof" "addons/port_kit/native/test/jobprof/run_test.sh";
        # Record capture from a synthetic replay run, the gate on every record, and shrinking of failing records.
        jobcapture = godotCheck "jobcapture" "addons/port_kit/native/test/capture/run_test.sh";
        # Lifted string ops (lswi/stswi) built with clang and run against a PowerISA model, with a planted fault.
        # Then every lfs and stfs form against PowerPC Book I: a NaN keeps every bit, with the C conversions planted back.
        lifter = godotCheck "lifter" ''
          python3 -I -B lift/ppu/exec_string_ops.py
          python3 -I -B lift/ppu/exec_single_moves.py
        '';
        # A synthetic SPU program lifted by the carried SPU lifter, built with clang and run with direct hops and
        # through the drain; frsqest/fi against port_kit's model; a planted expectation and a planted helper fault.
        spu_lifter = godotCheck "spu_lifter" "python3 -I -B lift/spu/exec_spu_lift.py";
        # The carried spu_fesd on edge-case singles with x86 DAZ off and on, each doubleword against its own input's
        # recorded result: MXCSR read-back and must-agree controls, a planted skipped DAZ, planted helper faults.
        spu_fesd_daz = godotCheck "spu_fesd_daz" "python3 -I -B lift/spu/exec_spu_fesd.py";
        # Loom's SPU estimates (frsqest, frest, fi) against the carried SPU lifter's own helpers, as black boxes: the
        # table entries, every 2^32 input of each, fi on random and edge operands, and the recorded sweep hashes.
        estimates_oracle = godotCheck "estimates_oracle" "addons/port_kit/native/test/devjobs/estimates_oracle.sh lift/spu/ps3recomp";
        # The SPU stopgap adapter: synchronous copies, decision 18's decrementer, lock-line stores under the line
        # stripes and print port, every refusal, contention; plants, ASan, UBSan and TSan; on synthetic bodies.
        stopgap = godotCheck "stopgap" "addons/port_kit/native/test/stopgap/run_test.sh";
        # Weft, the sample title: synthetic disc, input check, derive, lift, clang build, probe, refusals, Forward+.
        sample = godotCheck "sample" "samples/weft/test/run_test.sh";
        # Weft replay's 120-tick fixture: the pad's poll boundaries on the C player and port_pad.gd, and the test-only
        # extension variant's replay step against the model, absent from the player's build; with plants.
        replay = godotCheck "replay" "samples/weft/test/replay_test.sh";
        # Weft built twice in different folders: the lift, the level and the library must be byte-identical.
        repro = godotCheck "repro" "localbuild/repro/test/weft_twice.sh";
        # Weft relifted with the same output: the rebuild compiles nothing; an edited chunk recompiles alone.
        relift = godotCheck "relift" "localbuild/derive/test/weft_relift.sh";
        # Repeated scene loads at a reference camera, headless and as a Forward+ frame on lavapipe; placement identity
        # (keys, parents, worlds and mesh sharing) raw and after port_kit's viewer loads each GLB.
        scene = godotCheck "scene" ''
          python3 -W error::ResourceWarning -m unittest discover -s fidelity/scene -v
          python3 -W error::ResourceWarning -m unittest discover -s fidelity/placement/test -v
          capture/run.sh --vulkan -- python3 -W error::ResourceWarning -m unittest -v fidelity/scene/test_render_visibility.py
        '';
        # glTF Separate exports packed into GLBs and verified by Godot through port_kit's viewer.
        gltf = godotCheck "gltf" ''
          python3 -W error::ResourceWarning -m unittest discover -s pack/gltf -v
          python3 -W error::ResourceWarning -m unittest discover -s localbuild/launch -v
        '';
      };
    };
}
