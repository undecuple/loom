"""Toolchain and machine probe for a local build (standard library only).

Moved from kz3-godot port_kit/toolprobe.py (21aeaee) under MIT. Change: where /proc/meminfo doesn't exist (Windows,
macOS) the memory is reported unknown and the compile jobs come from the CPU count alone.

probe(spec, search_dirs, build_dir) looks up each tool (first in search_dirs, the build's own fetched toolchain,
then PATH), runs its version command, compares the version with the spec and measures the machine: CPUs usable by
this process, total and available RAM (capped by a cgroup memory limit), free disk at the build folder, and a compile job count from RAM.

spec: {name: {"cmd": ["clang", "--version"], "regex": "version (\\d+\\.\\d+(?:\\.\\d+)?)",
              "min": "19.0", "exact": None, "about": "C/C++ compiler"}}
"""
import os
import re
import shutil
import subprocess

GIB = 1 << 30


def vtuple(text):
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


def find(exe, search_dirs=()):
    for d in search_dirs:
        p = os.path.join(d, exe)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which(exe)


def tool_version(path, args, regex, timeout=60):
    try:
        res = subprocess.run([path] + list(args), capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"cannot run: {e}"
    text = (res.stdout or "") + (res.stderr or "")
    m = re.search(regex, text)
    return (m.group(1) if m else None), text.strip().splitlines()[0] if text.strip() else ""


def meminfo():
    out = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                out[k] = int(v.split()[0]) * 1024
    except (OSError, ValueError):
        pass
    return out


def cgroup_headroom():
    """Bytes this process's cgroup (v2) and its ancestors still allow (memory.max - memory.current, the
    tightest level), or None without a limit. Inside `systemd-run --scope -p MemoryMax=...` this is what the
    compile jobs may use, whatever /proc/meminfo says."""
    try:
        with open("/proc/self/cgroup") as f:
            rel = next((ln[3:].strip() for ln in f if ln.startswith("0::")), None)
    except OSError:
        return None
    if rel is None:
        return None
    best = None
    path = "/sys/fs/cgroup" + rel
    while path.startswith("/sys/fs/cgroup"):
        try:
            with open(os.path.join(path, "memory.max")) as f:
                lim = f.read().strip()
            if lim != "max":
                with open(os.path.join(path, "memory.current")) as f:
                    cur = int(f.read().strip())
                room = max(0, int(lim) - cur)
                best = room if best is None else min(best, room)
        except (OSError, ValueError):
            pass
        if path == "/sys/fs/cgroup":
            break
        path = os.path.dirname(path)
    return best


def cpus():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def jobs_for(avail_bytes, ncpu, per_job_gib=1.0, reserve_gib=3.0):
    """Compile jobs that fit: at most one per CPU and one per per_job_gib of RAM above reserve_gib."""
    by_ram = int((avail_bytes / GIB - reserve_gib) // per_job_gib)
    return max(1, min(ncpu, by_ram))


def probe(spec, search_dirs=(), build_dir=".", per_job_gib=1.0, reserve_gib=3.0):
    tools, ok = {}, True
    for name, s in spec.items():
        path = find(s["cmd"][0], search_dirs)
        row = {"about": s.get("about", ""), "path": path, "need": s.get("exact") or (">= " + s["min"] if
                                                                                       s.get("min") else "any")}
        if not path:
            row.update(ok=False, problem="not found")
        else:
            ver, first = tool_version(path, s["cmd"][1:], s.get("regex", r"(\d+\.\d+(?:\.\d+)?)"))
            row["version"], row["banner"] = ver, first
            if ver is None:
                row.update(ok=False, problem="version not recognised")
            elif s.get("exact") and not ver.startswith(s["exact"]):
                row.update(ok=False, problem=f"version {ver}, need {s['exact']}")
            elif s.get("min") and vtuple(ver) < vtuple(s["min"]):
                row.update(ok=False, problem=f"version {ver}, need {s['min']} or newer")
            else:
                row["ok"] = True
        ok = ok and row["ok"]
        tools[name] = row
    mem = meminfo()
    os.makedirs(build_dir, exist_ok=True)
    du = shutil.disk_usage(build_dir)
    n = cpus()
    avail = mem.get("MemAvailable", 0)
    room = cgroup_headroom()
    if room is not None:
        avail = min(avail, room)
    jobs = jobs_for(avail, n, per_job_gib, reserve_gib) if mem else max(1, n // 2)
    return {"ok": ok, "tools": tools, "cpus": n, "mem_total_gib": round(mem.get("MemTotal", 0) / GIB, 1),
            "mem_avail_gib": round(avail / GIB, 1), "mem_limited": room is not None, "mem_known": bool(mem),
            "disk_free_gib": round(du.free / GIB, 1), "jobs": jobs}


def text(report):
    lines = []
    for name, r in report["tools"].items():
        mark = "ok  " if r["ok"] else "MISS"
        where = r.get("path") or "-"
        lines.append(f"  {mark} {name:8} {r.get('version') or '-':10} need {r['need']:10} {where}"
                     + (f"  ({r['problem']})" if not r["ok"] else ""))
    if report.get("mem_known", True):
        ram = (f"{report['mem_total_gib']} GiB RAM ({report['mem_avail_gib']} GiB free"
               f"{' under the memory limit' if report.get('mem_limited') else ''})")
    else:
        ram = "RAM unknown"
    lines.append(f"  machine: {report['cpus']} CPUs, {ram}, {report['disk_free_gib']} GiB free disk, "
                 f"{report['jobs']} compile jobs")
    return "\n".join(lines)
