#!/usr/bin/env python3
"""Time and size a GDExtension build in phases: configure, the lifted library's compile, and the link.

    python3 localbuild/gdext/measure.py BUILD_DIR [--json OUT.json] [--jobs N] -- CMAKE_CONFIGURE_ARGS...

Runs `cmake -G Ninja -S <this folder> -B BUILD_DIR ARGS`, then builds `<PORT_NAME>_lift` (the lifted chunks, see
lifted.cmake) and then the extension itself, which at that point is little more than the link. For each phase it
reports the wall time, the peak memory of the whole process tree (the sum over every compiler and linker running at
once) and the largest single process, sampled from /proc every 0.1 s. Linux only; standard library only.
Exit status: the first failing phase's, or 0.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _tree(root_pid):
    """PIDs of root_pid and all its descendants, from /proc."""
    children = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as stream:
                fields = stream.read().rsplit(")", 1)[1].split()
            children.setdefault(int(fields[1]), []).append(int(name))
        except (OSError, IndexError, ValueError):
            continue
    out, todo = [], [root_pid]
    while todo:
        pid = todo.pop()
        out.append(pid)
        todo.extend(children.get(pid, []))
    return out


def _rss_kb(pid):
    try:
        with open(f"/proc/{pid}/status") as stream:
            for line in stream:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0


def run_phase(name, cmd, log):
    """Run cmd, sampling the process tree's memory. Returns a result dict."""
    start = time.monotonic()
    with open(log, "w") as stream:
        proc = subprocess.Popen(cmd, stdout=stream, stderr=subprocess.STDOUT)
        peak_total = peak_single = 0
        while proc.poll() is None:
            sizes = [_rss_kb(pid) for pid in _tree(proc.pid)]
            peak_total = max(peak_total, sum(sizes))
            peak_single = max([peak_single] + sizes)
            time.sleep(0.1)
    return {"phase": name, "status": proc.returncode, "seconds": round(time.monotonic() - start, 2),
            "peak_total_mb": round(peak_total / 1024, 1), "peak_single_mb": round(peak_single / 1024, 1),
            "log": log}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("measure: put the cmake configure arguments after --", file=sys.stderr)
        return 2
    split = argv.index("--")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("build")
    ap.add_argument("--json")
    ap.add_argument("--jobs", type=int, help="ninja -j for the build phases (default: ninja's own)")
    args = ap.parse_args(argv[:split])
    configure_args = argv[split + 1:]
    names = [a.split("=", 1)[1] for a in configure_args if a.startswith("-DPORT_NAME=")]
    if not names:
        print("measure: -DPORT_NAME=... is required", file=sys.stderr)
        return 2
    name = names[-1]
    os.makedirs(args.build, exist_ok=True)
    jobs = ["-j", str(args.jobs)] if args.jobs else []
    phases = [
        ("configure", ["cmake", "-G", "Ninja", "-S", HERE, "-B", args.build] + configure_args),
        ("compile lift", ["cmake", "--build", args.build, "--target", f"{name}_lift"] + jobs),
        ("compile rest and link", ["cmake", "--build", args.build, "--target", name] + jobs),
    ]
    results = []
    for phase, cmd in phases:
        log = os.path.join(args.build, "measure-" + re.sub(r"\W+", "-", phase) + ".log")
        result = run_phase(phase, cmd, log)
        results.append(result)
        if result["status"]:
            break
    library = os.path.join(args.build, f"lib{name}.so")
    report = {"name": name, "phases": results,
              "library_mb": round(os.path.getsize(library) / 2**20, 1) if os.path.isfile(library) else None}
    print(f"{'phase':24} {'status':>6} {'seconds':>9} {'peak total MB':>14} {'peak single MB':>15}")
    for r in results:
        print(f"{r['phase']:24} {r['status']:>6} {r['seconds']:>9} {r['peak_total_mb']:>14} {r['peak_single_mb']:>15}")
    print(f"library: {report['library_mb']} MB")
    if args.json:
        with open(args.json, "w") as stream:
            json.dump(report, stream, indent=1)
            stream.write("\n")
    failed = [r for r in results if r["status"]]
    if failed:
        print(f"measure: {failed[0]['phase']} failed; see {failed[0]['log']}", file=sys.stderr)
        return failed[0]["status"]
    return 0


if __name__ == "__main__":
    sys.exit(main())
