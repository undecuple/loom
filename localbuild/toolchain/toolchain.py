#!/usr/bin/env python3
"""Loom's toolchain without Nix: the same pinned Godot, clang, CMake, Ninja and godot-cpp as nix/flake.nix, fetched
with hash checks after one confirmation, or installed from an offline bundle (standard library only).

    python3 localbuild/toolchain/toolchain.py probe   [--root DIR] [--compile] [--with blender]
    python3 localbuild/toolchain/toolchain.py fetch   [--root DIR] [--yes] [--offline DIR] [--only NAME,...] [--missing]
                                                      [--with blender]
    python3 localbuild/toolchain/toolchain.py bundle  DIR [--platform P] [--yes] [--with blender]
    python3 localbuild/toolchain/toolchain.py env     [--root DIR] [--shell sh|fish|powershell|cmd]
    python3 localbuild/toolchain/toolchain.py verify-pins [--platform P ...]      (maintainers: streams every archive)

Platforms: linux-x86_64, linux-arm64, windows-x86_64, macos-arm64 (pins.json). ROOT defaults to the user's cache
folder (Linux $XDG_CACHE_HOME/loom/toolchain, macOS ~/Library/Caches/loom/toolchain, Windows
%LOCALAPPDATA%\\loom\\toolchain).

- probe: each tool's version against the pins (the toolchain's own copy first, then PATH), godot-cpp in ROOT (its
  source layout, and its revision from a git checkout's HEAD or the fetch's install stamp: a tree with neither is
  reported unverified), the machine (CPUs, RAM, disk, compile jobs), and with --compile a C++ test compile with the
  found clang (the compiler only; godot-cpp is compiled by the port's build). Exit 1 when something is missing,
  unverified or at another revision.
- Optional components (Blender, for ports that run Spindle headless) are left out unless --with names them, or
  --only does.
- fetch: installs every component that isn't installed yet (--missing: only those whose tool probe doesn't find at
  the pinned version on PATH; --only: by name). Downloads only after one confirmation (--yes answers it), or from
  --offline DIR, where nothing is downloaded. Every archive is hash-checked before it is unpacked.
- bundle: downloads the platform's archives into DIR (hash-checked) for an offline machine, with pins.json.
- env: prints the shell lines that put the toolchain first on PATH and set CC, CXX, PORT_GODOT_CPP,
  PORT_GODOT_CPP_COMMIT and PORT_CLANG_MAJOR, as `nix develop ./nix` does: eval "$(python3 ... env)".
- verify-pins: downloads each archive as a stream (nothing is kept), checks its hash and that every pinned tool path
  and the single top folder (strip_top) are inside it.

Exit codes: 0 done, 1 a check or a download failed (the message says which), 2 bad usage.
"""
import argparse
import hashlib
import io
import json
import ntpath
import os
import posixpath
import platform
import shlex
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch  # noqa: E402
import toolprobe  # noqa: E402

PINS = os.path.join(HERE, "pins.json")


class Usage(Exception):
    pass


def load_pins(path=PINS):
    with open(path, encoding="utf-8") as f:
        pins = json.load(f)
    if pins.get("format") != "loom-toolchain/1" or not isinstance(pins.get("platforms"), dict):
        raise Usage(f"{path}: not a loom-toolchain/1 file")
    return pins


def host_platform():
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    name = {"linux": "linux", "windows": "windows", "darwin": "macos"}.get(system, system)
    return f"{name}-{arch}"


def platform_entry(pins, plat):
    if plat not in pins["platforms"]:
        raise Usage(f"no pins for {plat}; pinned platforms: {', '.join(sorted(pins['platforms']))}")
    return pins["platforms"][plat]


def default_root(plat):
    if plat.startswith("windows"):
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    elif plat.startswith("macos"):
        base = os.path.join(os.path.expanduser("~"), "Library", "Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "loom", "toolchain")


def _paths(entry):
    """The path module for the entry's platform (Windows paths when printing another platform's env)."""
    if entry.get("cc") == "clang-cl":
        return ntpath
    return os.path if os.name != "nt" else posixpath


def bin_dirs(entry, root):
    """The folders to put on PATH: ROOT/bin (the linked tools) and each component's own bin folders."""
    pm = _paths(entry)
    dirs = [pm.join(root, "bin")]
    for c in entry["components"]:
        for rel in c.get("bin", {}).values():
            d = pm.dirname(pm.join(root, c["dest"], *rel.split("/")))
            if d not in dirs:
                dirs.append(d)
    return dirs


def optional_names(entry):
    return [c["name"] for c in entry["components"] if c.get("optional")]


def chosen(entry, only=None, with_=()):
    """The components to act on: the required ones plus the optional ones named in with_, or exactly those in
    only. Unknown names are a usage error."""
    names = {c["name"] for c in entry["components"]}
    asked = set(only or ()) | set(with_ or ())
    unknown = asked - names
    if unknown:
        raise Usage(f"no such component here: {', '.join(sorted(unknown))}; this platform has {', '.join(sorted(names))}")
    if only:
        return [c for c in entry["components"] if c["name"] in set(only)]
    return [c for c in entry["components"] if not c.get("optional") or c["name"] in set(with_ or ())]


def probe_spec(pins, entry, with_=()):
    exe = ".exe" if os.name == "nt" else ""
    cxx = entry.get("cxx", "clang++")
    extra = {}
    if "blender" in with_:
        extra["blender"] = {"cmd": ["blender" + exe, "--version"], "regex": r"Blender (\d+\.\d+(?:\.\d+)?)",
                            "exact": pins["blender_version"], "about": "Blender, for Spindle"}
    return extra | {
        "godot": {"cmd": ["godot" + exe, "--version"], "regex": r"(\d+\.\d+(?:\.\d+)?)\.stable",
                  "exact": pins["godot_version"], "about": "Godot"},
        "clang": {"cmd": [cxx + exe, "--version"], "regex": r"version (\d+\.\d+(?:\.\d+)?)",
                  "exact": pins["clang_major"] + ".", "about": "C/C++ compiler"},
        "cmake": {"cmd": ["cmake" + exe, "--version"], "regex": r"version (\d+\.\d+(?:\.\d+)?)", "min": "3.20",
                  "about": "build files"},
        "ninja": {"cmd": ["ninja" + exe, "--version"], "regex": r"(\d+\.\d+(?:\.\d+)?)", "min": "1.10",
                  "about": "builds"},
    }


def godot_cpp_dir(root, entry=None):
    return (_paths(entry) if entry else os.path).join(root, "godot-cpp")


# What a godot-cpp source tree holds at the pin (and has for many releases): the build files, the binding generator,
# the headers and sources, and the API description the bindings are generated from.
CPP_FILES = ("CMakeLists.txt", "binding_generator.py")
CPP_FOLDERS = ("include/godot_cpp", "src", "gdextension")


def godot_cpp_status(folder, commit, component=None, root=None):
    """(state, detail) of the godot-cpp tree in folder: "missing" (absent, or not a godot-cpp source tree), "wrong"
    (a recorded revision other than commit), "unverified" (no revision record) or "verified". The revision comes
    from a git checkout's HEAD or from the stamp localbuild/toolchain's fetch writes, as gdext's CMake reads them."""
    if not os.path.isfile(os.path.join(folder, "CMakeLists.txt")):
        return "missing", "no CMakeLists.txt; fetch it with: toolchain.py fetch --only godot-cpp"
    absent = [rel for rel in CPP_FILES if not os.path.isfile(os.path.join(folder, *rel.split("/")))]
    absent += [rel + "/" for rel in CPP_FOLDERS if not os.path.isdir(os.path.join(folder, *rel.split("/")))]
    gdext = os.path.join(folder, "gdextension")
    if os.path.isdir(gdext) and not any(n.startswith("extension_api") and n.endswith(".json") for n in os.listdir(gdext)):
        absent.append("gdextension/extension_api*.json")
    if absent:
        return "missing", "not a godot-cpp source tree (no " + ", ".join(absent) + ")"
    if os.path.exists(os.path.join(folder, ".git")):
        try:
            res = subprocess.run(["git", "-C", folder, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            return "unverified", f"revision unverified: a git checkout, but git didn't run ({e})"
        head = res.stdout.strip()
        if res.returncode != 0 or not head:
            return "unverified", "revision unverified: a git checkout without a readable HEAD"
        if head != commit:
            return "wrong", f"revision {head}, not the pin {commit} (git checkout)"
        return "verified", "revision verified (git checkout)"
    try:
        with open(os.path.join(folder, fetch.STAMP), encoding="utf-8") as f:
            stamp = json.load(f)
    except FileNotFoundError:
        return "unverified", ("revision unverified: neither a git checkout nor an install stamp; fetch it with: "
                              "toolchain.py fetch --only godot-cpp")
    except (OSError, ValueError):
        return "unverified", "revision unverified: the install stamp is unreadable"
    version = stamp.get("version") if isinstance(stamp, dict) else None
    if version != commit:
        return "wrong", f"revision {version}, not the pin {commit} (install stamp)"
    if component is not None and root is not None and not fetch.installed(component, root):
        return "wrong", "the install stamp's archive hash is not the pinned one"
    return "verified", "revision verified (install stamp)"


MESA_DRI = ("/usr/lib/x86_64-linux-gnu/dri", "/usr/lib/aarch64-linux-gnu/dri", "/usr/lib64/dri", "/usr/lib/dri")
LAVAPIPE = ("/usr/share/vulkan/icd.d/lvp_icd.x86_64.json", "/usr/share/vulkan/icd.d/lvp_icd.aarch64.json",
            "/usr/share/vulkan/icd.d/lvp_icd.json")


def system_mesa(dri=MESA_DRI, icd=LAVAPIPE):
    """The system's Mesa dri folder (llvmpipe GL) and lavapipe Vulkan ICD for headless runs, where they exist.
    The Nix shell sets the same two variables to the pinned Mesa; without Nix the distribution's Mesa is used."""
    out = {}
    found = next((d for d in dri if os.path.isfile(os.path.join(d, "swrast_dri.so"))), None)
    if found:
        out["PORT_MESA"] = found
    found = next((f for f in icd if os.path.isfile(f)), None)
    if found:
        out["PORT_VULKAN_ICD"] = found
    return out


def env_lines(pins, entry, root, shell, extra=None):
    path_dirs = bin_dirs(entry, root)
    values = {"CC": entry.get("cc", "clang"), "CXX": entry.get("cxx", "clang++"),
              "PORT_GODOT_CPP": godot_cpp_dir(root, entry), "PORT_GODOT_CPP_COMMIT": pins["godot_cpp_commit"],
              "PORT_CLANG_MAJOR": pins["clang_major"], "PORT_GODOT_VERSION": pins["godot_version"],
              "PORT_TOOLCHAIN": root, "CMAKE_GENERATOR": "Ninja"}
    values.update(extra or {})
    sep = ";" if shell in ("powershell", "cmd") else ":"
    lines = []
    if shell == "sh":
        lines.append(f"export PATH={shlex.quote(sep.join(path_dirs))}:\"$PATH\"")
        lines += [f"export {k}={shlex.quote(v)}" for k, v in values.items()]
    elif shell == "fish":
        lines.append("set -gx PATH " + " ".join(shlex.quote(d) for d in path_dirs) + " $PATH")
        lines += [f"set -gx {k} {shlex.quote(v)}" for k, v in values.items()]
    elif shell == "powershell":
        lines.append(f"$env:PATH = \"{sep.join(path_dirs)};$env:PATH\"")
        lines += [f"$env:{k} = \"{v}\"" for k, v in values.items()]
    elif shell == "cmd":
        lines.append(f"set \"PATH={sep.join(path_dirs)};%PATH%\"")
        lines += [f"set \"{k}={v}\"" for k, v in values.items()]
    else:
        raise Usage(f"unknown shell {shell!r}: sh, fish, powershell or cmd")
    return lines


def confirm_tty(text):
    print(text)
    try:
        return input("Download these now? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def compile_check(entry, root):
    """Compile and link a one-line C++ program with the found compiler: proves the system headers, libraries and
    linker the fetched clang needs (glibc, libstdc++ and binutils' ld on Linux, as the Nix shell's clang uses; the
    macOS SDK; the MSVC libraries and Windows SDK)."""
    cxx = toolprobe.find(entry.get("cxx", "clang++") + (".exe" if os.name == "nt" else ""), bin_dirs(entry, root))
    if not cxx:
        return False, "no C++ compiler found"
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "t.cpp")
        with open(src, "w") as f:
            f.write("#include <cstdio>\n#include <string>\nint main() { std::string s = \"ok\"; std::puts(s.c_str()); }\n")
        out = os.path.join(tmp, "t.exe" if os.name == "nt" else "t")
        cmd = [cxx, src, ("/Fe" + out) if entry.get("cxx") == "clang-cl" else "-o", *([] if entry.get("cxx") == "clang-cl" else [out])]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=tmp)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"the compiler didn't run: {e}"
        if res.returncode != 0:
            first = (res.stderr or res.stdout).strip().splitlines()[:3]
            return False, "a test compile failed: " + " | ".join(first) + (f"; {entry['needs']}" if entry.get("needs") else "")
        run = subprocess.run([out], capture_output=True, text=True, timeout=60)
        return (run.stdout.strip() == "ok"), "a C++ test program compiled, linked and ran" if run.stdout.strip() == "ok" else "the test program didn't run"


# ------------------------------------------------------------------------------------------------ verify-pins
class _HttpRange(io.RawIOBase):
    """A seekable read-only view of a URL through HTTP range requests (for a zip's central directory)."""

    def __init__(self, url, size):
        self.url, self.size, self.pos = url, size, 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def readinto(self, b):
        if self.pos >= self.size:
            return 0
        end = min(self.size, self.pos + len(b)) - 1
        req = urllib.request.Request(self.url, headers={"Range": f"bytes={self.pos}-{end}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)


def _names_and_hash(c):
    """(member names, hex digest) of a component's archive, streamed: nothing is written to disk."""
    algo, _want = fetch.pin(c)
    h = hashlib.new(algo)
    names = []
    with urllib.request.urlopen(c["url"], timeout=120) as r:
        size = int(r.headers.get("Content-Length") or 0)
        if c.get("archive") == "tar":
            class Tee(io.RawIOBase):
                def readable(self):
                    return True

                def readinto(self, b):
                    data = r.read(len(b))
                    h.update(data)
                    b[:len(data)] = data
                    return len(data)
            with tarfile.open(fileobj=io.BufferedReader(Tee(), 1 << 20), mode="r|*") as t:
                for m in t:
                    names.append(m.name)
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
        else:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
    if c.get("archive") == "zip":
        with zipfile.ZipFile(io.BufferedReader(_HttpRange(c["url"], size), 1 << 16)) as z:
            names = z.namelist()
    return names, h.hexdigest()


def verify_component(c):
    problems = []
    algo, want = fetch.pin(c)
    if c.get("archive") == "dmg":  # a disk image can't be listed without macOS: the hash only
        h = hashlib.new(algo)
        with urllib.request.urlopen(c["url"], timeout=120) as r:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
        return [] if h.hexdigest() == want else [f"{algo} is {h.hexdigest()}, pinned {want}"]
    names, got = _names_and_hash(c)
    if got != want:
        problems.append(f"{algo} is {got}, pinned {want}")
    names = [n.rstrip("/") for n in names if n.rstrip("/")]
    if c.get("strip_top"):
        tops = {n.split("/")[0] for n in names}
        if len(tops) != 1:
            problems.append(f"strip_top, but {len(tops)} top-level entries")
        names = ["/".join(n.split("/")[1:]) for n in names]
    have = set(names)
    for tool, rel in c.get("bin", {}).items():
        if rel not in have:
            problems.append(f"{tool}: {rel} is not in the archive")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pins", default=PINS, help=argparse.SUPPRESS)  # tests: another pins file
    sub = ap.add_subparsers(dest="action", required=True)
    for name in ("probe", "fetch", "env"):
        p = sub.add_parser(name)
        p.add_argument("--root")
        p.add_argument("--platform", default=None)
    sub.choices["probe"].add_argument("--compile", action="store_true")
    for name in ("probe", "fetch"):
        sub.choices[name].add_argument("--with", dest="with_", default="",
                                       help="optional components too, comma-separated (blender)")
    f = sub.choices["fetch"]
    f.add_argument("--yes", action="store_true", help="answer the download confirmation")
    f.add_argument("--offline", help="install from this bundle folder; nothing is downloaded")
    f.add_argument("--only", help="comma-separated component names")
    f.add_argument("--missing", action="store_true", help="only what isn't already on PATH at the pinned version")
    sub.choices["env"].add_argument("--shell", default="powershell" if os.name == "nt" else "sh")
    b = sub.add_parser("bundle")
    b.add_argument("dest")
    b.add_argument("--platform", default=None)
    b.add_argument("--yes", action="store_true")
    b.add_argument("--with", dest="with_", default="", help="optional components too, comma-separated (blender)")
    v = sub.add_parser("verify-pins")
    v.add_argument("--platform", action="append")
    args = ap.parse_args(argv)
    try:
        pins = load_pins(args.pins)
        plat = getattr(args, "platform", None) or host_platform()
        if args.action == "verify-pins":
            bad = 0
            for p in args.platform or sorted(pins["platforms"]):
                for c in platform_entry(pins, p)["components"]:
                    problems = verify_component(c)
                    print(f"{'ok  ' if not problems else 'FAIL'} {p:15} {c['name']:9} {c['url'].rsplit('/', 1)[1]}"
                          + ("".join(f"\n       {x}" for x in problems)))
                    bad += bool(problems)
            print(f"verify-pins: {'FAIL' if bad else 'PASS'} ({bad} components with problems)")
            return 1 if bad else 0
        entry = platform_entry(pins, plat)
        if args.action == "bundle":
            comps = chosen(entry, with_=[w for w in args.with_.split(",") if w])
            fetch.make_bundle(comps, args.dest, args.pins, confirm=None if args.yes else confirm_tty)
            print(f"bundle: {len(comps)} archives for {plat} in {args.dest}")
            return 0
        native = plat == host_platform()
        root = args.root or default_root(plat)
        root = os.path.abspath(root) if native else root  # another platform's paths are printed as given
        if args.action == "env":
            extra = system_mesa() if native and plat.startswith("linux") else {}
            print("\n".join(env_lines(pins, entry, root, args.shell, extra)))
            return 0
        if args.action == "probe":
            with_ = [w for w in args.with_.split(",") if w]
            chosen(entry, with_=with_)
            report = toolprobe.probe(probe_spec(pins, entry, with_), bin_dirs(entry, root), root)
            print(f"toolchain probe ({plat}, root {root}):")
            print(toolprobe.text(report))
            ok = report["ok"]
            component = next((c for c in entry["components"] if c["name"] == "godot-cpp"), None)
            state, detail = godot_cpp_status(godot_cpp_dir(root), pins["godot_cpp_commit"], component, root)
            tag = {"verified": "ok  ", "missing": "MISS"}.get(state, "FAIL")
            print(f"  {tag} godot-cpp {pins['godot_cpp_commit'][:12]} at {godot_cpp_dir(root)}: {detail}")
            ok = ok and state == "verified"
            if args.compile:
                good, why = compile_check(entry, root)
                print(f"  {'ok  ' if good else 'FAIL'} compile: {why} (the compiler only; godot-cpp itself is "
                      "compiled by the port's build)")
                ok = ok and good
            return 0 if ok else 1
        with_ = [w for w in args.with_.split(",") if w]
        comps = chosen(entry, only=[o for o in (args.only or "").split(",") if o], with_=with_)
        if args.missing:
            report = toolprobe.probe(probe_spec(pins, entry, [c["name"] for c in comps]), bin_dirs(entry, root), root)
            by_tool = {"godot": "godot", "clang": "llvm", "cmake": "cmake", "ninja": "ninja", "blender": "blender"}
            need = {by_tool[t] for t, r in report["tools"].items() if not r["ok"]} | {"godot-cpp"}
            comps = [c for c in comps if c["name"] in need]
        done = fetch.fetch(comps, root, offline=args.offline, confirm=(lambda t: True) if args.yes else confirm_tty)
        print(f"fetch: {len(done)} installed ({', '.join(done) or 'nothing new'}) in {root}")
        print(f"next: eval \"$(python3 {os.path.relpath(__file__)} env)\"" if os.name != "nt" else
              f"next: python {os.path.relpath(__file__)} env | Invoke-Expression")
        return 0
    except Usage as e:
        print(f"toolchain: {e}", file=sys.stderr)
        return 2
    except (fetch.FetchError, OSError) as e:
        print(f"toolchain: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
