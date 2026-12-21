#!/usr/bin/env python3
"""Build and run Weft, Loom's sample title, from a game folder: the whole route B player path in one command.

    python3 samples/weft/build.py GAME_FOLDER --work DIR [--probe FILE] [--no-run] [--jobs N]

1. inputs:  pack/inputs/check.py checks GAME_FOLDER against manifest.json (identity first, then sizes and hashes).
            Nothing else runs if it fails.
2. derive:  localbuild/derive runs steps.json: the lifter turns the executable into C++ (DIR/derived/lift), and the
            level is unpacked from the archive (DIR/derived/level). Steps whose inputs and tools are unchanged
            are skipped.
3. build:   localbuild/gdext builds the extension with clang, the lift included, against the pinned godot-cpp
            ($PORT_GODOT_CPP), into a copy of the project at DIR/project.
4. guard:   derive's guard checks that nothing derived from the game sits in samples/weft (the repository side),
            and derive's leaks that the built project holds none of the player's folder paths (work, game, home).
5. run:     Godot opens DIR/project with the derived level. With --probe FILE it runs headless instead, writes a
            report of every lifted function and the level, and quits.

Everything built from the game stays under DIR, never in the repository. Exit codes: 0 done, 1 a step refused or
failed (its own report says why), 2 bad usage or a missing tool. Run inside the Loom shell (nix develop ./nix),
which provides Godot, clang, CMake, Ninja and godot-cpp, or after loading the
toolchain without Nix: eval "$(python3 localbuild/toolchain/toolchain.py env)".
"""
import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LOOM = os.path.dirname(os.path.dirname(HERE))


def step(title, argv, **kw):
    print(f"== {title}", flush=True)
    return subprocess.run(argv, **kw).returncode


def sync_project(dest):
    """Copy the project's own files into DIR/project, keeping what the build put there (bin/, .godot/)."""
    os.makedirs(dest, exist_ok=True)
    for name in os.listdir(os.path.join(HERE, "project")):
        shutil.copy2(os.path.join(HERE, "project", name), os.path.join(dest, name))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build and run Weft from a game folder.")
    ap.add_argument("game", help="the game folder (for Weft: the output of make_disc.py)")
    ap.add_argument("--work", required=True, help="where derived data, the build and the project go")
    ap.add_argument("--probe", help="run headless, write the probe report here, and quit")
    ap.add_argument("--no-run", action="store_true", help="stop after the build")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--godot-cpp", default=os.environ.get("PORT_GODOT_CPP"), help="godot-cpp at the pin")
    args = ap.parse_args(argv)
    cc = os.environ.get("CC") or ("clang-cl" if os.name == "nt" else "clang")
    cxx = os.environ.get("CXX") or ("clang-cl" if os.name == "nt" else "clang++")
    for tool in ("cmake", "ninja", "godot", cxx):
        if shutil.which(tool) is None:
            print(f"weft build: {tool} is not on PATH; run inside `nix develop ./nix`, or fetch the toolchain "
                  "(localbuild/toolchain) and load its env", file=sys.stderr)
            return 2
    if not args.godot_cpp:
        print("weft build: no godot-cpp; set PORT_GODOT_CPP (the Loom shell does) or pass --godot-cpp", file=sys.stderr)
        return 2
    work = os.path.abspath(args.work)
    game = os.path.abspath(args.game)
    derived, build, project = (os.path.join(work, d) for d in ("derived", "build", "project"))
    py = [sys.executable, "-I"]
    derive = py + [os.path.join(LOOM, "localbuild", "derive", "derive.py")]

    if step("inputs", py + [os.path.join(LOOM, "pack", "inputs", "check.py"), "check",
                            os.path.join(HERE, "manifest.json"), game]):
        print("weft build: the game folder did not pass the input check; nothing was built", file=sys.stderr)
        return 1
    if step("derive", derive + ["run", "--steps", os.path.join(HERE, "steps.json"), "--inputs", game,
                                "--work", derived, "--repo", HERE]):
        return 1
    sync_project(project)
    env = dict(os.environ, CC=cc, CXX=cxx)
    configure = ["cmake", "-G", "Ninja", "-S", os.path.join(LOOM, "localbuild", "gdext"), "-B", build,
                 "-DPORT_NAME=weft", f"-DPORT_SOURCE_ROOT={os.path.join(HERE, 'extension', 'src')}",
                 f"-DPORT_SOURCES={os.path.join(HERE, 'extension', 'sources.txt')}",
                 f"-DGODOT_CPP_DIR={args.godot_cpp}",
                 f"-DGODOT_CPP_PROFILE={os.path.join(HERE, 'extension', 'profile.json')}",
                 f"-DPORT_PROJECT_DIR={project}", f"-DPORT_LIFT_DIR={os.path.join(derived, 'lift')}"]
    if step("build: configure", configure, env=env, stdout=subprocess.DEVNULL) or \
            step("build: compile and link", ["cmake", "--build", build, "-j", str(args.jobs)], env=env,
                 stdout=subprocess.DEVNULL):
        print(f"weft build: the build failed; rerun `cmake --build {build}` to see the compiler's output",
              file=sys.stderr)
        return 1
    if step("guard", derive + ["guard", "--work", derived, HERE]):
        print("weft build: a file derived from the game is inside the repository; remove it", file=sys.stderr)
        return 1
    if step("leaks", derive + ["leaks", "--work", work, "--path", game, project]):
        print("weft build: the built project holds one of your folder paths; it must not be shared like this",
              file=sys.stderr)
        return 1
    if args.no_run:
        print(f"weft build: built; run it with: godot --path {project} -- --data {os.path.join(derived, 'level')}")
        return 0
    run = ["godot", "--path", project]
    if args.probe:
        run.insert(1, "--headless")
    run += ["--", "--data", os.path.join(derived, "level")]
    if args.probe:
        run += ["--probe", os.path.abspath(args.probe)]
    return 1 if step("run", run) else 0


if __name__ == "__main__":
    sys.exit(main())
