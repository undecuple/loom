#!/usr/bin/env python3
"""Build-server side of the remote kit: the commands the build server's runner runs (see port.commands).

    build.py hold  NAME --jobs N    keep an uploaded lift on the server for later builds (checks it, writes a receipt)
    build.py gdext NAME --jobs N    build a GDExtension (localbuild/gdext) through measure.py, as remote.json asks

The runner gives RUNNER_SRC (/work/src/NAME, the uploaded tree, read-only by convention) and RUNNER_BUILD
(/work/build/NAME, what the client fetches: at most 512 MiB and 10,000 entries). The build tree itself goes beside it,
in /work/build/.tree-NAME, and is removed afterwards unless remote.json keeps it. Standard library only.

remote.json (in the uploaded tree; every path is relative to it):
    {"name": "myport",                 extension name (PORT_NAME)
     "source_root": "src",             hand-written sources (PORT_SOURCE_ROOT)
     "sources": "sources.txt",         their allow-list (PORT_SOURCES)
     "entry": "myport_init",           optional (PORT_ENTRY)
     "godot_cpp": true,                optional: build against the pinned godot-cpp (else the dumped C interface)
     "godot_cpp_profile": "p.json",    optional
     "lift": "lift",                   optional: a lift folder inside this tree, or
     "lift_ref": "<hold request id>",  a lift kept earlier by `hold`
     "lift_kind": "OBJECT", "lift_unity": 0, "lift_jobs": 0, "lift_job_mb": 1024, "lift_flags": "-O2",
     "cmake": {"CMAKE_BUILD_TYPE": "Release", "PORT_...": "..."},   optional extra cache values
     "keep_tree": false}
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")              # the runner's request ids and build names
PORT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
LIFT_FILE = re.compile(r"ppu_recomp(_[0-9]+|_table)?\.(cpp|h)|ppu_recomp\.h")
EXTRA_KEY = re.compile(r"CMAKE_BUILD_TYPE|PORT_[A-Z0-9_]{1,60}|GODOT_CPP_[A-Z0-9_]{1,40}")
RESERVED = {"PORT_LIFT_RUNTIME_DIR", "PORT_NAME", "PORT_SOURCE_ROOT", "PORT_SOURCES", "PORT_ENTRY", "PORT_PROJECT_DIR", "PORT_LIFT_DIR",
            "PORT_LIFT_KIND", "PORT_LIFT_UNITY", "PORT_LIFT_JOBS", "PORT_LIFT_JOB_MB", "PORT_LIFT_FLAGS",
            "GODOT_CPP_DIR", "GODOT_CPP_PROFILE", "GODOT_INTERFACE_DIR"}
FLAGS = re.compile(r"[A-Za-z0-9=_.,:+/ -]{0,400}")
KEYS = {"name", "source_root", "sources", "entry", "godot_cpp", "godot_cpp_profile", "lift", "lift_ref", "lift_kind",
        "lift_unity", "lift_jobs", "lift_job_mb", "lift_flags", "cmake", "keep_tree"}
FETCH_LIBRARY_MB = 400


class Refused(Exception):
    pass


def inside(root, rel, kind):
    """rel resolved inside root, with no link anywhere along it."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        raise Refused(f"{kind}: expected a relative path, got {rel!r}")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise Refused(f"{kind}: {rel!r} has an empty, . or .. part")
    path = root
    for part in parts:
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise Refused(f"{kind}: {rel!r} goes through a link")
    if not os.path.exists(path):
        raise Refused(f"{kind}: {rel!r} does not exist")
    return path


def lift_files(folder):
    """The lift's files, checked: only regular, unlinked lift files, no sub-folders."""
    names = sorted(os.listdir(folder))
    bad = [n for n in names if not LIFT_FILE.fullmatch(n)]
    if bad:
        raise Refused(f"lift: unexpected entries {bad[:5]} (only ppu_recomp*.cpp/.h)")
    for n in names:
        p = os.path.join(folder, n)
        st = os.lstat(p)
        if not os.path.isfile(p) or os.path.islink(p) or st.st_nlink != 1:
            raise Refused(f"lift: {n} is not a plain file")
    if not any(n.endswith(".cpp") and n != "ppu_recomp_table.cpp" for n in names):
        raise Refused("lift: no ppu_recomp_*.cpp chunks")
    return names


def digest(folder, names):
    whole = hashlib.sha256()
    total = 0
    for n in names:
        h = hashlib.sha256()
        with open(os.path.join(folder, n), "rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                h.update(block)
                total += len(block)
        whole.update(f"{n}\0{h.hexdigest()}\n".encode())
    return whole.hexdigest(), total


def hold(src, out):
    names = lift_files(src)
    sha, total = digest(src, names)
    receipt = {"kind": "lift", "files": len(names), "bytes": total, "sha256": sha, "held": time.strftime("%Y-%m-%d %H:%M %Z")}
    with open(os.path.join(out, "receipt.json"), "w") as stream:
        json.dump(receipt, stream, indent=1)
    print(f"hold: {len(names)} lift files, {total / 2**20:.1f} MiB, sha256 {sha}")
    return 0


def number(manifest, key, default, low, high):
    value = manifest.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise Refused(f"{key}: expected a whole number {low}..{high}, got {value!r}")
    return value


def cgroup_memory_mb():
    """Memory left to this process's cgroup (the container's limit), or None."""
    try:
        with open("/proc/self/cgroup") as stream:
            path = next(line[3:].strip() for line in stream if line.startswith("0::"))
    except (OSError, StopIteration):
        return None
    best = None
    while True:
        folder = "/sys/fs/cgroup" + (path if path != "/" else "")
        try:
            limit = open(os.path.join(folder, "memory.max")).read().strip()
            used = int(open(os.path.join(folder, "memory.current")).read().strip())
            if limit.isdigit():
                left = (int(limit) - used) // 2**20
                best = left if best is None else min(best, left)
        except (OSError, ValueError):
            pass
        if path in ("/", ""):
            return best
        path = os.path.dirname(path)


def gdext(name, src, out, work, jobs, kit):
    manifest_path = inside(src, "remote.json", "manifest")
    with open(manifest_path) as stream:
        manifest = json.load(stream)
    if not isinstance(manifest, dict):
        raise Refused("remote.json: expected an object")
    unknown = sorted(set(manifest) - KEYS)
    if unknown:
        raise Refused(f"remote.json: unknown keys {unknown}")
    port = manifest.get("name")
    if not isinstance(port, str) or not PORT_NAME.fullmatch(port):
        raise Refused(f"name: expected a C identifier, got {port!r}")
    args = [f"-DPORT_NAME={port}",
            f"-DPORT_SOURCE_ROOT={inside(src, manifest.get('source_root'), 'source_root')}",
            f"-DPORT_SOURCES={inside(src, manifest.get('sources'), 'sources')}"]
    if "entry" in manifest:
        if not isinstance(manifest["entry"], str) or not PORT_NAME.fullmatch(manifest["entry"]):
            raise Refused("entry: expected a C identifier")
        args.append(f"-DPORT_ENTRY={manifest['entry']}")

    tree = os.path.join(work, "build", f".tree-{name}")
    if os.path.lexists(tree):
        raise Refused(f"{tree} already exists")
    os.mkdir(tree, 0o700)
    if manifest.get("godot_cpp", False) is True:
        cpp = os.environ.get("PORT_GODOT_CPP", "")
        if not os.path.isdir(cpp):
            raise Refused("godot_cpp: the image has no PORT_GODOT_CPP")
        args.append(f"-DGODOT_CPP_DIR={cpp}")
        if "godot_cpp_profile" in manifest:
            args.append(f"-DGODOT_CPP_PROFILE={inside(src, manifest['godot_cpp_profile'], 'godot_cpp_profile')}")
    elif "godot_cpp" in manifest and manifest["godot_cpp"] is not False:
        raise Refused("godot_cpp: expected true or false")
    else:
        iface = os.path.join(tree, "iface")
        os.mkdir(iface)
        subprocess.run(["godot", "--headless", "--dump-gdextension-interface"], cwd=iface, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
        args.append(f"-DGODOT_INTERFACE_DIR={iface}")

    lift = None
    ninja_jobs = jobs
    if "lift" in manifest and "lift_ref" in manifest:
        raise Refused("give lift or lift_ref, not both")
    if "lift" in manifest:
        lift = inside(src, manifest["lift"], "lift")
        lift_files(lift)
    elif "lift_ref" in manifest:
        ref = manifest["lift_ref"]
        if not isinstance(ref, str) or not NAME.fullmatch(ref) or ref == name:
            raise Refused(f"lift_ref: expected a hold request id, got {ref!r}")
        lift = os.path.join(work, "src", ref)
        receipt_path = os.path.join(work, "build", ref, "receipt.json")
        if os.path.islink(lift) or not os.path.isdir(lift) or not os.path.isfile(receipt_path):
            raise Refused(f"lift_ref: no lift kept by a hold request {ref}")
        with open(receipt_path) as stream:
            receipt = json.load(stream)
        names = lift_files(lift)
        if receipt.get("kind") != "lift" or receipt.get("files") != len(names):
            raise Refused(f"lift_ref: {ref} no longer matches its receipt")
    if lift:
        kind = manifest.get("lift_kind", "OBJECT")
        if kind not in ("OBJECT", "STATIC"):
            raise Refused("lift_kind: OBJECT or STATIC")
        flags = manifest.get("lift_flags", "-O2")
        if not isinstance(flags, str) or not FLAGS.fullmatch(flags):
            raise Refused("lift_flags: plain compiler options only")
        lift_jobs = number(manifest, 'lift_jobs', jobs, 0, 256)
        # The runner's --jobs is 1-4; a bigger lift pool must not be capped by ninja -j, so the pool bounds the lift
        # (0: sized from the container's memory limit) and ninja runs at the larger of the two, or its own default.
        ninja_jobs = None if lift_jobs == 0 else max(jobs, lift_jobs)
        args += [f"-DPORT_LIFT_DIR={lift}", f"-DPORT_LIFT_KIND={kind}",
                 f"-DPORT_LIFT_UNITY={number(manifest, 'lift_unity', 0, 0, 4096)}",
                 f"-DPORT_LIFT_JOBS={lift_jobs}",
                 f"-DPORT_LIFT_JOB_MB={number(manifest, 'lift_job_mb', 1024, 64, 65536)}",
                 f"-DPORT_LIFT_FLAGS={flags}"]
    extra = manifest.get("cmake", {})
    if not isinstance(extra, dict):
        raise Refused("cmake: expected an object")
    for key, value in sorted(extra.items()):
        if not EXTRA_KEY.fullmatch(key) or key in RESERVED:
            raise Refused(f"cmake: {key} is not allowed here")
        if not isinstance(value, str) or not FLAGS.fullmatch(value):
            raise Refused(f"cmake: {key} must be a plain string")
        args.append(f"-D{key}={value}")

    toolchain = {"cgroup_memory_mb": cgroup_memory_mb(), "cpus": len(os.sched_getaffinity(0)), "jobs": jobs,
                 "ninja_jobs": ninja_jobs,
                 "godot_cpp_commit": os.environ.get("PORT_GODOT_CPP_COMMIT")}
    for tool, cmd in (("clang", ["clang", "--version"]), ("cmake", ["cmake", "--version"]),
                      ("godot", ["godot", "--version"])):
        try:
            toolchain[tool] = subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout.splitlines()[0]
        except (OSError, IndexError, subprocess.SubprocessError):
            toolchain[tool] = None
    with open(os.path.join(out, "toolchain.json"), "w") as stream:
        json.dump(toolchain, stream, indent=1)
    with open(os.path.join(out, "configure-args.json"), "w") as stream:
        json.dump(args, stream, indent=1)

    gdext_dir = os.path.join(kit, "localbuild", "gdext")
    measure = [sys.executable, os.path.join(gdext_dir, "measure.py"), os.path.join(tree, "build"),
               "--json", os.path.join(out, "measure.json")]
    if ninja_jobs:
        measure += ["--jobs", str(ninja_jobs)]
    rc = subprocess.run([*measure, "--", "-S", gdext_dir, *args]).returncode
    build = os.path.join(tree, "build")
    for entry in sorted(os.listdir(build)) if os.path.isdir(build) else []:
        if entry.startswith("measure-") and entry.endswith(".log"):
            shutil.copyfile(os.path.join(build, entry), os.path.join(out, entry))
    library = os.path.join(build, f"lib{port}.so")
    if rc == 0 and os.path.isfile(library):
        size = os.path.getsize(library) / 2**20
        if size <= FETCH_LIBRARY_MB:
            shutil.copyfile(library, os.path.join(out, f"lib{port}.so"))
        else:
            print(f"gdext: lib{port}.so is {size:.0f} MiB, over the {FETCH_LIBRARY_MB} MiB fetch budget; not copied")
    if manifest.get("keep_tree", False) is not True:
        shutil.rmtree(tree, ignore_errors=True)
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=("hold", "gdext"))
    ap.add_argument("name")
    ap.add_argument("--jobs", type=int, choices=range(1, 5), default=4)
    args = ap.parse_args(argv)
    src, out = os.environ.get("RUNNER_SRC", ""), os.environ.get("RUNNER_BUILD", "")
    try:
        if not NAME.fullmatch(args.name):
            raise Refused("invalid build name")
        for var, path, sub in (("RUNNER_SRC", src, "src"), ("RUNNER_BUILD", out, "build")):
            if os.path.basename(path) != args.name or os.path.basename(os.path.dirname(path)) != sub \
                    or os.path.islink(path) or not os.path.isdir(path):
                raise Refused(f"{var} is not .../{sub}/{args.name}")
        work = os.environ.get("PORT_REMOTE_WORK", os.path.dirname(os.path.dirname(src)))
        kit = os.environ.get("LOOM_ROOT") or os.environ.get("PORT_KIT", "/port/kit")
        if args.action == "hold":
            return hold(src, out)
        return gdext(args.name, src, out, work, args.jobs, kit)
    except Refused as exc:
        print(f"remote: refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
