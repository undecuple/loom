#!/usr/bin/env python3
"""Weft replay, part 2: a test-only variant of Weft's extension, kept out of the player's build.

    python3 samples/weft/test/replay_variant.py [--work DIR] [--jobs N] [--godot-cpp DIR] [--godot GODOT]

The variant adds one class, WeftReplayProbe (test/replay/), whose replay_step runs one tick of the shared integer
transition (test/replay/weft_step.h) through the production WeftLift.call_function. It is built from a second
source root that this script assembles: the production allow-list (extension/sources.txt) without the player's
entry unit, plus the adapter and a test registration unit, which registers the production classes through the
common weft_register_classes() in its own, single initializer. It goes through the same localbuild/gdext template
with the strict source check on, under another name (weft_replay), into its own build, cache and project folders,
reusing the player build's lift output. Each Godot process loads one variant only.

In order, each step in a fresh process:
1. player: samples/weft/build.py, unchanged, from a fresh synthetic disc;
2. absence: the player's project loads normally and answers a public call, and holds no WeftReplayProbe and no
   replay_step; the player's compile and link inputs, header dependencies and packaged files are audited;
3. test: the variant is built, and its inputs are audited too (the audit must see the adapter there);
4. positive: in the variant's project, WeftLift with eight functions, a callable replay_step and the model's first
   record, then the 120-tick controls (test/replay/replay_probe.gd); its records must match the model
   (check_replay.py), and one flipped bit in tick 47's signal must be named exactly while the final state and
   every even tick still agree;
5. player again, in the same work folder and build configuration: the same library bytes, and step 2 again;
6. plants, each of which must fail: the adapter planted into a player build (registered), a player project
   without its extension, and test files packaged into the player's project.
Exit 0 when every step behaves. Without --work, everything goes to a temporary folder that is removed afterwards;
with --work, DIR must be new or empty. Needs the Loom shell (nix develop ./nix): Godot, clang, CMake, Ninja and
godot-cpp ($PORT_GODOT_CPP).
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEFT = HERE.parent
LOOM = WEFT.parent.parent
REPLAY = HERE/"replay"
SRC = WEFT/"extension"/"src"
SOURCES = WEFT/"extension"/"sources.txt"
PROFILE = WEFT/"extension"/"profile.json"
GDEXT = LOOM/"localbuild"/"gdext"
PAD = LOOM/"addons"/"port_kit"/"input"/"port_pad.gd"
ENTRY_UNIT = "register_types.cpp"            # the player's entry and initializer; the variant has its own
ADAPTER = ("weft_replay_probe.cpp", "weft_replay_probe.h", "weft_step.h")
TEST_UNIT = "test_register_types.cpp"
TEST_NAMES = {"weft_replay_probe.cpp", "weft_replay_probe.h", "weft_step.h", TEST_UNIT, "replay_probe.gd",
              "absence_probe.gd", "weft_replay.gdextension", "libweft_replay.so"}
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(WEFT))
import check_replay  # noqa: E402
import make_disc  # noqa: E402
import replay_model as rm  # noqa: E402

PROBE_X = 0x7B


class Failed(Exception):
    pass


def listed(path):
    """The allow-list's entries, as localbuild/gdext reads them."""
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Run:
    def __init__(self, work, jobs, godot_cpp, godot):
        self.work, self.jobs, self.godot_cpp, self.godot = work, jobs, godot_cpp, godot
        self.env = dict(os.environ, CC=os.environ.get("CC", "clang"), CXX=os.environ.get("CXX", "clang++"),
                        PORT_COMPILER_CACHE="", XDG_DATA_HOME=str(work/"xdg"/"data"),
                        XDG_CONFIG_HOME=str(work/"xdg"/"config"), XDG_CACHE_HOME=str(work/"xdg"/"cache"))
        self.failures = 0

    def report(self, ok, what):
        self.failures += not ok
        print(f"{'ok' if ok else 'FAIL'}: {what}", flush=True)

    def sh(self, argv, log, env=None, check=True):
        with open(log, "w") as f:
            rc = subprocess.run([str(a) for a in argv], stdout=f, stderr=subprocess.STDOUT, env=env or self.env,
                                timeout=1800).returncode
        if check and rc:
            raise Failed(f"{Path(str(argv[0])).name} failed (exit {rc}); see {log}\n{Path(log).read_text()[-3000:]}")
        return rc, Path(log).read_text()

    # -- builds -----------------------------------------------------------------------------------------------------

    def player(self, tag):
        """samples/weft/build.py as a player runs it, into WORK/player (reused on the second run)."""
        self.sh([sys.executable, WEFT/"build.py", self.work/"disc", "--work", self.work/"player", "--no-run",
                 "--jobs", self.jobs, "--godot-cpp", self.godot_cpp], self.work/f"{tag}.log")
        return self.work/"player"

    def gdext(self, name, root, sources, folder, project, lift):
        build = folder/"build"
        env = dict(self.env, CCACHE_DIR=str(folder/"ccache"))
        self.sh(["cmake", "-G", "Ninja", "-S", GDEXT, "-B", build, f"-DPORT_NAME={name}",
                 f"-DPORT_SOURCE_ROOT={root}", f"-DPORT_SOURCES={sources}", f"-DGODOT_CPP_DIR={self.godot_cpp}",
                 f"-DGODOT_CPP_PROFILE={PROFILE}", f"-DPORT_PROJECT_DIR={project}", f"-DPORT_LIFT_DIR={lift}",
                 "-DPORT_STRICT_SOURCES=ON", "-DPORT_COMPILER_CACHE=OFF"], folder/"configure.log", env=env)
        self.sh(["cmake", "--build", build, "-j", self.jobs], folder/"build.log", env=env)
        cache = (build/"CMakeCache.txt").read_text()
        if "PORT_STRICT_SOURCES:BOOL=ON" not in cache:
            raise Failed(f"{name}: the strict source check is off")
        return build

    def stage_root(self, folder, extra, entry):
        """A source root: the production allow-list's files and headers, with or without the player's entry unit,
        plus `extra` (name -> source file); returns (root, allow-list file)."""
        root = folder/"src"
        root.mkdir(parents=True)
        names = [n for n in listed(SOURCES) if entry or n != ENTRY_UNIT]
        if ENTRY_UNIT not in listed(SOURCES):
            raise Failed(f"{ENTRY_UNIT} is not in {SOURCES}")
        for header in SRC.glob("*.h"):
            shutil.copyfile(header, root/header.name)
        for n in names:
            shutil.copyfile(SRC/n, root/n)
        for n, path in extra.items():
            shutil.copyfile(path, root/n)
        allow = folder/"sources.txt"
        allow.write_text("".join(f"{n}\n" for n in names + [n for n in extra if not n.endswith(".h")]))
        return root, allow

    def project(self, folder, files=None):
        project = folder/"project"
        project.mkdir(parents=True)
        for name in files or [p.name for p in (WEFT/"project").iterdir()]:
            shutil.copyfile(WEFT/"project"/name, project/name)
        return project

    def test_variant(self):
        folder = self.work/"test"
        root, allow = self.stage_root(folder, {n: REPLAY/n for n in ADAPTER + (TEST_UNIT,)}, entry=False)
        project = self.project(folder, ["project.godot"])
        (project/"addons"/"port_kit"/"input").mkdir(parents=True)
        shutil.copyfile(PAD, project/"addons"/"port_kit"/"input"/"port_pad.gd")
        shutil.copyfile(REPLAY/"replay_probe.gd", project/"replay_probe.gd")
        build = self.gdext("weft_replay", root, allow, folder, project, self.work/"player"/"derived"/"lift")
        return root, build, project

    # -- audits -----------------------------------------------------------------------------------------------------

    def audit_inputs(self, build, target, root, lift):
        """Findings in a build's compile and link inputs and header dependencies: a source outside the production
        allow-list, the lift or godot-cpp, or any test file."""
        roots_ok = [str(Path(lift)), str(Path(self.godot_cpp)), str(build)]
        allowed = {str(Path(root)/n) for n in listed(SOURCES)}
        findings = []
        _, commands = self.sh(["ninja", "-C", build, "-t", "commands", target], build.parent/"commands.txt")
        _, deps = self.sh(["ninja", "-C", build, "-t", "deps"], build.parent/"deps.txt")

        def bad(path):
            if Path(path).name in TEST_NAMES or str(REPLAY) in path:
                return "a test file"
            if path in allowed or any(path.startswith(r + "/") for r in roots_ok):
                return None
            return "not in the production allow-list"

        for line in commands.splitlines():
            words = line.split()
            if "-c" in words and words[words.index("-c") + 1].rsplit(".", 1)[-1] in ("c", "cc", "cpp", "cxx"):
                src = words[words.index("-c") + 1]
                why = bad(src)
                if why:
                    findings.append(f"compiled {Path(src).name}: {why}")
            if f"lib{target}.so" in words and "-o" in words:
                for w in words:
                    if w.endswith(".o"):
                        src = re.sub(r"^CMakeFiles/[^/]+\.dir", "", w)[:-2]
                        why = bad(src)
                        if why:
                            findings.append(f"linked {Path(src).name}.o: {why}")
                    elif w.endswith(".a") and not w.startswith("-") and not re.search(rf"(libgodot-cpp[^/]*|lib{target}_lift)\.a$", w):
                        findings.append(f"linked {Path(w).name}: an unexpected archive")
        for line in deps.splitlines():
            path = line.strip()
            if line.startswith(" ") and (Path(path).name in TEST_NAMES or str(REPLAY) in path):
                findings.append(f"header dependency {Path(path).name}: a test file")
        return sorted(set(findings))

    def audit_package(self, project, name="weft"):
        """Findings in a player project: anything but the project's own files, the library and its descriptor, and
        an extension list naming the player's extension only."""
        want = {p.name for p in (WEFT/"project").iterdir()} | {f"bin/lib{name}.so", f"{name}.gdextension"}
        have = set()
        findings = []
        for path in project.rglob("*"):
            rel = path.relative_to(project).as_posix()
            if path.is_dir():
                continue
            if rel.startswith(".godot/"):
                if rel != ".godot/extension_list.cfg" and path.name in TEST_NAMES:
                    findings.append(f"packaged {rel}: a test file")
                continue
            have.add(rel)
            if path.name in TEST_NAMES:
                findings.append(f"packaged {rel}: a test file")
        findings += [f"packaged {rel}: not in the player's package" for rel in sorted(have - want)
                     if Path(rel).name not in TEST_NAMES]
        findings += [f"missing {rel}" for rel in sorted(want - have)]
        listing = project/".godot"/"extension_list.cfg"
        if not listing.exists() or listing.read_text().split() != [f"res://{name}.gdextension"]:
            findings.append(".godot/extension_list.cfg: not exactly the player's extension")
        descriptor = project/f"{name}.gdextension"
        if descriptor.exists() and re.findall(r'"res://[^"]*"', descriptor.read_text()) != [f'"res://bin/lib{name}.so"']:
            findings.append(f"{name}.gdextension: names another library")
        return findings

    # -- probes -----------------------------------------------------------------------------------------------------

    def absence(self, project, tag):
        expected = f"{make_disc.model(make_disc.program()[0], PROBE_X):x}"
        rc, out = self.sh([self.godot, "--headless", "--audio-driver", "Dummy", "--path", project, "--script",
                           REPLAY/"absence_probe.gd", "--", f"{PROBE_X:x}", expected], self.work/f"{tag}.log",
                          check=False)
        line = next((l for l in out.splitlines() if l.startswith("weft absence: ")), "weft absence: no report")
        return rc == 0 and line.startswith("weft absence: PASS"), line

    def check_player(self, player, tag):
        ok, line = self.absence(player/"project", f"{tag}-absence")
        self.report(ok, f"{tag}: {line}")
        findings = self.audit_inputs(player/"build", "weft", SRC, player/"derived"/"lift")
        self.report(not findings, f"{tag}: compile, link and header inputs: "
                                  f"{'; '.join(findings) or 'production allow-list, lift and godot-cpp only'}")
        findings = self.audit_package(player/"project")
        self.report(not findings, f"{tag}: packaged files: {'; '.join(findings) or 'the player package only'}")

    def positive(self, project):
        out, schedule = self.work/"test"/"trace.txt", self.work/"test"/"schedule.txt"
        schedule.write_text(rm.SCHEDULE)
        first = rm.trace()[0]
        rc, log = self.sh([self.godot, "--headless", "--audio-driver", "Dummy", "--path", project, "--script",
                           "res://replay_probe.gd", "--", schedule, out, first], self.work/"positive.log", check=False)
        line = next((l for l in log.splitlines() if l.startswith("weft replay probe: ")), "weft replay probe: no report")
        self.report(rc == 0 and line.startswith("weft replay probe: PASS") and "SCRIPT ERROR" not in log,
                    f"positive: {line}")
        if not out.exists():
            raise Failed("the positive probe wrote no records")
        text = out.read_text()
        error = check_replay.check_trace(text)
        self.report(error is None, f"positive: the records against the model: {error or 'all 120 match'}")
        rows = text.splitlines()
        fields = rows[47].split(" ")
        fields[5] = f"{int(fields[5], 16) ^ 1:04x}"
        flipped = rows[:47] + [" ".join(fields)] + rows[48:]
        error = check_replay.check_trace("".join(r + "\n" for r in flipped)) or ""
        blind = flipped[-1] == rows[-1] and flipped[0::2] == rows[0::2]
        self.report(error.startswith("record mismatch: tick 47 field signal: ") and blind,
                    f"tick 47 control: {error or 'not caught'}; final state and even ticks "
                    f"{'agree' if blind else 'differ'}")

    # -- the run ----------------------------------------------------------------------------------------------------

    def run(self):
        with open(os.devnull, "w") as quiet:
            subprocess.run([sys.executable, "-I", WEFT/"make_disc.py", self.work/"disc"], stdout=quiet, check=True)
        player = self.player("player-1")
        first = sha(player/"project"/"bin"/"libweft.so")
        self.report(True, "player: built by build.py")
        self.check_player(player, "player")

        root, build, project = self.test_variant()
        findings = self.audit_inputs(build, "weft_replay", root, player/"derived"/"lift")
        names = {f.split(":")[0] for f in findings}
        need = {f"{verb} {n}" for n in ("weft_replay_probe.cpp", TEST_UNIT) for verb in ("compiled", "linked")}
        need = {n + ".o" if n.startswith("linked") else n for n in need} | {"header dependency weft_step.h"}
        self.report(need <= names and all(f.endswith(": a test file") for f in findings) and
                    not (root/ENTRY_UNIT).exists(),
                    f"test: built as weft_replay with strict sources, without the player's entry unit; the audit "
                    f"flags its {len(findings)} test inputs (adapter and test unit compiled, linked and included)")
        self.positive(project)

        player = self.player("player-2")
        self.report(sha(player/"project"/"bin"/"libweft.so") == first,
                    "player again: same build configuration, same library bytes")
        self.check_player(player, "player again")
        self.plants(player)

    def plants(self, player):
        # The adapter planted into a player build, and registered by the production registration function.
        folder = self.work/"plant-adapter"
        planted = folder/"weft_classes.cpp"
        folder.mkdir()
        text = (SRC/"weft_classes.cpp").read_text()
        old = "void weft_register_classes() { GDREGISTER_CLASS(WeftLift); }"
        if text.count(old) != 1:
            raise Failed("the adapter plant no longer applies to weft_classes.cpp")
        planted.write_text('#include "weft_replay_probe.h"\n' + text.replace(
            old, "void weft_register_classes() {\n  GDREGISTER_CLASS(WeftLift);\n  GDREGISTER_CLASS(WeftReplayProbe);\n}"))
        extra = {n: REPLAY/n for n in ADAPTER}
        root, allow = self.stage_root(folder, extra, entry=True)
        shutil.copyfile(planted, root/"weft_classes.cpp")
        project = self.project(folder)
        build = self.gdext("weft", root, allow, folder, project, player/"derived"/"lift")
        ok, line = self.absence(project, "plant-adapter-absence")
        self.report(not ok and "WeftReplayProbe is registered" in line, f"plant, adapter in the player: {line}")
        findings = self.audit_inputs(build, "weft", root, player/"derived"/"lift")
        self.report(any(f.startswith("compiled weft_replay_probe.cpp") for f in findings),
                    f"plant, adapter in the player: the input audit finds {'; '.join(findings) or 'nothing'}")
        # The extension removed entirely: the absence probe, and the positive probe in a test project without it.
        bare = self.project(self.work/"plant-bare")
        ok, line = self.absence(bare, "plant-bare-absence")
        self.report(not ok and "not loaded" in line, f"plant, no extension: {line}")
        unbuilt = self.project(self.work/"plant-unbuilt", ["project.godot"])
        (unbuilt/"addons"/"port_kit"/"input").mkdir(parents=True)
        shutil.copyfile(PAD, unbuilt/"addons"/"port_kit"/"input"/"port_pad.gd")
        shutil.copyfile(REPLAY/"replay_probe.gd", unbuilt/"replay_probe.gd")
        rc, log = self.sh([self.godot, "--headless", "--audio-driver", "Dummy", "--path", unbuilt, "--script",
                           "res://replay_probe.gd", "--", self.work/"test"/"schedule.txt", self.work/"unbuilt.txt",
                           rm.trace()[0]], self.work/"plant-unbuilt.log", check=False)
        line = next((l for l in log.splitlines() if l.startswith("weft replay probe: ")), "weft replay probe: no report")
        self.report(rc != 0 and "expected only the test variant loaded" in line and
                    not (self.work/"unbuilt.txt").exists(), f"plant, test project without its extension: {line}")
        # Test files packaged into the player's project.
        packaged = self.work/"plant-package"/"project"
        shutil.copytree(player/"project", packaged)
        shutil.copyfile(REPLAY/"replay_probe.gd", packaged/"replay_probe.gd")
        shutil.copyfile(self.work/"test"/"project"/"weft_replay.gdextension", packaged/"weft_replay.gdextension")
        findings = self.audit_package(packaged)
        self.report(len(findings) == 2 and all(": a test file" in f for f in findings),
                    f"plant, test files in the player's package: {'; '.join(findings) or 'not caught'}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", type=Path, help="keep everything here (new or empty); default: a temporary folder")
    ap.add_argument("--jobs", default=os.environ.get("PORT_GDEXT_JOBS", "4"))
    ap.add_argument("--godot-cpp", default=os.environ.get("PORT_GODOT_CPP"))
    ap.add_argument("--godot", default=shutil.which("godot") or "godot")
    args = ap.parse_args(argv)
    if args.work and args.work.exists() and (not args.work.is_dir() or any(args.work.iterdir())):
        print(f"weft replay variant: {args.work} holds a previous run's output; give a new folder", file=sys.stderr)
        return 2
    for tool in ("cmake", "ninja", args.godot, os.environ.get("CXX", "clang++")):
        if shutil.which(tool) is None:
            print(f"weft replay variant: {tool} is not on PATH; run inside `nix develop ./nix`", file=sys.stderr)
            return 2
    if not args.godot_cpp:
        print("weft replay variant: no godot-cpp; set PORT_GODOT_CPP or pass --godot-cpp", file=sys.stderr)
        return 2
    try:
        if args.work:
            work = args.work.resolve()
            work.mkdir(parents=True, exist_ok=True)
            run = Run(work, args.jobs, args.godot_cpp, args.godot)
            run.run()
        else:
            with tempfile.TemporaryDirectory(prefix="weft-replay-") as tmp:
                run = Run(Path(tmp), args.jobs, args.godot_cpp, args.godot)
                run.run()
    except (Failed, OSError, subprocess.SubprocessError) as error:
        print(f"weft replay variant: FAIL: {error}")
        return 1
    print(f"weft replay variant: {'PASS' if not run.failures else f'FAIL ({run.failures} steps)'}")
    return 1 if run.failures else 0


if __name__ == "__main__":
    sys.exit(main())
