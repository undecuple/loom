#!/usr/bin/env python3
"""Setup doctor: one command that checks a player's setup for a port's local build and prints a short report they can
share when asking for help. The report never holds their paths, user or machine names, or hashes of their files.

    python3 localbuild/doctor/doctor.py --config PORT-doctor.json --input game=FOLDER [--input NAME=FOLDER ...]
                                        [--work DIR] [--toolchain-root DIR] [--json FILE]

The port supplies the config (schema loom.doctor/1), next to its manifests:

    {"schema": "loom.doctor/1", "title": "Weft", "disk_gib": 20,
     "inputs": [{"name": "game", "manifest": "manifests/game.json", "about": "the disc dump"},
                {"name": "update", "manifest": "manifests/update.json", "about": "the 1.01 update"},
                {"name": "dlc1", "manifest": "manifests/dlc1.json", "required": false, "about": "DLC pack 1"}]}

Manifest paths are relative to the config. Inputs are required unless "required" is false. Two optional keys name the
port's lifter pin records, also relative to the config:

    "loom": "third_party/loom",                                  the port's copy of Loom (default: this one)
    "overrides": [{"table": "lift/overrides.txt", "lifter": "ppu"}]   typed-override tables ("table" alone: ppu)

Each override row records the lifter pin it was reviewed against as the first word of its comment:
`0001A2B0  # ppu-pin=<id> why` (spu-pin= in a lift/spu table), where <id> is the lifter pin id of
lift/<lifter>/PINNED.txt (`lift/ppu/pinned.py --print-pin`; lift/ppu/pinned.py defines it). A `# require-pinned` line
makes a row without a pin an error.

Sections, each line marked ok, note, WARN or FAIL:
  inputs     every input folder against its manifest (pack/inputs/check.py): the disc identity, then names, sizes and
             SHA-256. A failure names the title's own file path from the manifest and what was wrong (missing, size
             or hash differs, still encrypted and what to supply instead); never the player's folder.
  toolchain  Godot, clang, CMake and Ninja against the pins (localbuild/toolchain): the toolchain's own copy, then PATH.
  pins       with "loom" or "overrides" in the config: each carried lifter (lift/ppu, lift/spu) against its PINNED.txt,
             through that tree's own pinned.py, and each override row's pin against the lifter's pin, with
             lift/ppu/override_check.py's reader, as the build checks them. A row at an older pin, a newer one or one
             Loom doesn't know is a FAIL (the build refuses it), and so is a carried file that differs; a row with
             no pin is a WARN (a FAIL in a require-pinned table). Older and newer come from the git history of
             lift/<lifter>/PINNED.txt (this Loom's and the copy's); without git only the current pin is known. Rows
             are named by address, pins by their 12 hex digits.
  graphics   the Vulkan devices `vulkaninfo --summary` reports (a CPU-only device such as llvmpipe is a WARN: it runs,
             very slowly); without vulkaninfo, the Vulkan driver manifests found (Linux), vulkan-1.dll (Windows), or
             Metal (macOS), as a note.
  disk       free space where the build writes (--work, default the current folder) against the port's disk_gib.
  machine    system, architecture, CPUs, RAM.

Every line passes through a redaction step before it is printed or written: the input and work folders, the home
folder, the user and host names, and any 64-hex-digit string are replaced by <input:NAME>, <work>, <home>, <user>,
<host> and <hash>; the port's copy of Loom and the config's folder by <loom> and <port>. Prints "DOCTOR OK", or
"DOCTOR FAIL <n> problems" (one per FAIL line; WARN lines don't fail). Exit 0, 1 on a FAIL, 2 on bad usage. Standard
library only; the player's files are only read.
"""
import argparse
import getpass
import glob
import importlib.util
import io
import contextlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "pack", "inputs"))
sys.path.insert(0, os.path.join(ROOT, "localbuild", "toolchain"))
import check as inputs_check  # noqa: E402
import toolchain  # noqa: E402
import toolprobe  # noqa: E402

SCHEMA = "loom.doctor/1"
ICD_DIRS = ("/usr/share/vulkan/icd.d", "/usr/local/share/vulkan/icd.d", "/etc/vulkan/icd.d")
CPU_DEVICE = re.compile(r"llvmpipe|lavapipe|swiftshader|software", re.I)
LIFTERS = ("ppu", "spu")
MAX_ROWS = 20


class UsageError(Exception):
    pass


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict) or cfg.get("schema") != SCHEMA:
        raise UsageError(f"{path}: not a {SCHEMA} file")
    names = set()
    for item in cfg.get("inputs", []):
        if not isinstance(item, dict) or not item.get("name") or not item.get("manifest"):
            raise UsageError(f"{path}: every input needs a name and a manifest")
        if item["name"] in names:
            raise UsageError(f"{path}: input {item['name']!r} listed twice")
        names.add(item["name"])
        item["manifest"] = os.path.join(os.path.dirname(os.path.abspath(path)), item["manifest"])
    base = os.path.dirname(os.path.abspath(path))
    if "loom" in cfg:
        if not isinstance(cfg["loom"], str) or not cfg["loom"]:
            raise UsageError(f"{path}: \"loom\" is the path of the port's copy of Loom")
        cfg["loom"] = os.path.join(base, cfg["loom"])
    tables = cfg.get("overrides", [])
    if isinstance(tables, str):
        tables = [tables]
    if not isinstance(tables, list):
        raise UsageError(f"{path}: \"overrides\" is a table path or a list of tables")
    out = []
    for t in tables:
        t = {"table": t} if isinstance(t, str) else t
        if not isinstance(t, dict) or not isinstance(t.get("table"), str) or not t["table"]:
            raise UsageError(f"{path}: every override table needs a \"table\" path")
        lifter = t.get("lifter", "ppu")
        if lifter not in LIFTERS:
            raise UsageError(f"{path}: override table {t['table']}: \"lifter\" is one of {', '.join(LIFTERS)}")
        out.append({"table": t["table"], "path": os.path.join(base, t["table"]), "lifter": lifter})
    cfg["overrides"] = out
    return cfg


def parse_inputs(pairs, cfg):
    known = {i["name"] for i in cfg.get("inputs", [])}
    out = {}
    for pair in pairs:
        name, sep, folder = pair.partition("=")
        if not sep or not folder:
            raise UsageError(f"--input {pair!r}: use NAME=FOLDER")
        if name not in known:
            raise UsageError(f"--input {name}: the config lists {', '.join(sorted(known)) or 'no inputs'}")
        out[name] = folder
    return out


# ---- sections: each returns [(mark, text)] ----

def section_inputs(cfg, folders):
    lines = []
    for item in cfg.get("inputs", []):
        name, required = item["name"], item.get("required", True)
        about = f" ({item['about']})" if item.get("about") else ""
        folder = folders.get(name)
        if folder is None:
            lines.append(("FAIL" if required else "note", f"{name}{about}: not supplied"
                          + ("" if required else "; optional")))
            continue
        if not os.path.isdir(folder):
            lines.append(("FAIL" if required else "WARN", f"{name}{about}: the folder given does not exist"))
            continue
        try:
            manifest = inputs_check.load_manifest(item["manifest"])
        except inputs_check.ManifestError as e:
            lines.append(("FAIL", f"{name}: the port's manifest is not valid ({e})"))
            continue
        report = inputs_check.check(manifest, folder)
        ident = report.get("identity")
        if ident and ident["status"] != "ok":
            if ident["status"] == "differs":
                found = ", ".join(f"{k} {ident['found'].get(k)} (need {v})" for k, v in ident["expected"].items()
                                  if ident["found"].get(k) != v)
                lines.append(("FAIL", f"{name}{about}: a different title or version: {found}"))
            else:
                lines.append(("FAIL", f"{name}{about}: {ident['path']}: {ident['status']}"))
            continue
        rows = report["files"]
        ok = sum(r["status"] == "ok" for r in rows)
        bad = [r for r in rows if r["fails"]]
        skipped = [r for r in rows if not r["fails"] and r["status"] != "ok"]
        mark = "ok" if not bad else ("FAIL" if required else "WARN")
        lines.append((mark, f"{name}{about}: {ok} of {len(rows)} files match"
                      + (f", {len(skipped)} optional missing" if skipped else "")))
        for r in bad[:8]:
            why = r["status"]
            if why == "encrypted":
                why = f"still an {r['container']}; supply {r['supply']}"
            elif why == "size differs":
                why = f"size differs ({r['size']} bytes, need {r['expected_size']})"
            lines.append(("", f"  {r['path']}: {why}"))
        if len(bad) > 8:
            lines.append(("", f"  ... and {len(bad) - 8} more"))
        if report["extras"]:
            lines.append(("note", f"  {len(report['extras'])} file(s) the manifest doesn't list (ignored)"))
    return lines


def section_toolchain(root=None, probe=None):
    try:
        pins = toolchain.load_pins()
        plat = toolchain.host_platform()
        entry = toolchain.platform_entry(pins, plat)
    except (OSError, ValueError, KeyError, toolchain.Usage) as e:
        return [("WARN", f"no pinned toolchain for this machine ({e})")], None
    root = root or toolchain.default_root(plat)
    report = (probe or toolprobe.probe)(toolchain.probe_spec(pins, entry), toolchain.bin_dirs(entry, root),
                                        existing_parent(root))
    lines = []
    for name, r in report["tools"].items():
        need = r["need"] + "x" if r["need"].endswith(".") else r["need"]   # an exact major pin, "21." -> "21.x"
        if r["ok"]:
            lines.append(("ok", f"{name} {r.get('version')} (need {need})"))
        else:
            lines.append(("FAIL", f"{name}: {r['problem']} (need {need}); `toolchain.py fetch --missing` "
                                  f"installs the pinned one"))
    return lines, report


def load_module(name, path):
    """A module from a file, without writing __pycache__ next to it (Loom's lifter trees stay as carried)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    keep = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


def carried_check(folder, kind, pin_of):
    """(lifter pin id, [(mark, text)]) for one carried lifter, from that tree's own pinned.py check."""
    rel = f"lift/{kind}"
    try:
        pinned = load_module(f"loom_pinned_{kind}_{abs(hash(folder))}", os.path.join(folder, "pinned.py"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = pinned.main([], root=folder)
        pin = pin_of(os.path.join(folder, "PINNED.txt"))
    except Exception as e:  # noqa: BLE001  (a locally edited pinned.py may not even load)
        return None, [("FAIL", f"{rel}: the carried lifter can't be checked ({type(e).__name__}); it differs from "
                               f"Loom's")]
    text = out.getvalue()
    for p in {os.path.abspath(folder), os.path.realpath(folder)}:
        text = text.replace(p, rel)
    if rc == 0:
        m = re.search(r"PINNED OK \((\d+) entries\)", text)
        return pin, [("ok", f"{rel}: the carried lifter matches its record, lifter pin {pin}"
                            + (f" ({m.group(1)} patches and files)" if m else ""))]
    if rc != 1:
        why = text.strip().splitlines()[-1] if text.strip() else f"exit {rc}"
        return pin, [("FAIL", f"{rel}: the carried lifter can't be checked ({why.removeprefix('pinned: ')})")]
    differs = []
    for line in text.splitlines():
        m = re.match(r"PINNED differs: (?:now|recorded) (toolkit|patch|file) (\S+)", line)
        if not m:
            continue
        name = {"toolkit": f"{rel}/PINNED.txt (the pinned commit)", "patch": f"{rel}/patches/{m.group(2)}",
                "file": f"{rel}/ps3recomp/{m.group(2)}"}[m.group(1)]
        if name not in differs:
            differs.append(name)
    lines = [("FAIL", f"the carried lifter differs from its pin: {name}") for name in differs[:8]]
    if len(differs) > 8:
        lines.append(("FAIL", f"the carried lifter differs from its pin: {len(differs) - 8} more files in {rel}"))
    return pin, lines or [("FAIL", f"{rel}: the carried lifter differs from its pin")]


def section_pins(cfg):
    tables = cfg.get("overrides") or []
    if "loom" not in cfg and not tables:
        return [("note", "no pin records named in the config (\"overrides\", \"loom\"); not checked")]
    try:   # this Loom's table reader and lifter pin id, the ones the build uses
        oc = load_module("loom_override_check", os.path.join(ROOT, "lift", "ppu", "override_check.py"))
    except Exception as e:  # noqa: BLE001
        return [("FAIL", f"lift/ppu/override_check.py can't be loaded ({type(e).__name__})")]
    loom = cfg.get("loom") or ROOT
    lines, current = [], {}
    for kind in LIFTERS:
        folder = os.path.join(loom, "lift", kind)
        if not os.path.isfile(os.path.join(folder, "pinned.py")):
            need = any(t["lifter"] == kind for t in tables)
            lines.append(("FAIL" if need else "note", f"lift/{kind}: not carried by this copy of Loom"))
            continue
        pin, got = carried_check(folder, kind, oc.lifter_pins.lifter_pin)
        lines += got
        if pin:
            current[kind] = pin
    if not tables:
        return lines + [("note", "no override tables named in the config")]
    for t in tables:
        name, kind = t["table"], t["lifter"]
        if kind not in current:
            continue                      # its lifter's FAIL is above
        record = os.path.join(loom, "lift", kind, "PINNED.txt")
        cur, history = oc.lifter_history(record, os.path.join(ROOT, "lift", kind, "PINNED.txt"))
        try:
            rows = oc.read_table(t["path"])
            pins, bad, require = oc.read_row_pins(t["path"], kind)
        except (OSError, ValueError, oc.UsageError) as e:
            why = "not found" if isinstance(e, FileNotFoundError) else str(e).replace(t["path"], name)
            lines.append(("FAIL", f"overrides {name}: can't be read ({why})"))
            continue
        good, bad_lines = 0, []
        refuse = f"the build will refuse this; re-review the row at {cur} and set {kind}-pin={cur}"
        for addr, rkind in sorted(rows.items()):
            row = f"overrides {name}: " + (f"0x{addr:08X}" if rkind == "override" else f"{rkind} 0x{addr:08X}")
            pin = pins.get(addr)
            if addr in bad:
                bad_lines.append(("FAIL", f"{row}: {bad[addr]}"))
            elif pin is None:
                bad_lines.append(("FAIL", f"{row}: no {kind}-pin=, and the table requires one: {refuse}") if require
                                 else ("WARN", f"{row}: no {kind}-pin= (the lifter pin it was reviewed against); "
                                               f"review it at {cur} and set {kind}-pin={cur}"))
            else:
                state = oc.lifter_pins.pin_state(pin, cur, history)
                if state == "ok":
                    good += 1
                else:
                    age = {"older": f"older than lift/{kind}'s pin {cur}",
                           "newer": f"newer than lift/{kind}'s pin {cur} (is the port's Loom behind?)",
                           "unknown": f"a pin this Loom doesn't know (lift/{kind} is at {cur})"}[state]
                    bad_lines.append(("FAIL", f"{row}: reviewed against lifter pin {pin}, {age}: {refuse}"))
        if good or not bad_lines:
            lines.append(("ok", f"overrides {name}: {good} of {len(rows)} rows reviewed at lift/{kind}'s pin {cur}"
                          + (" (pins required)" if require else "")))
        lines += bad_lines[:MAX_ROWS]
        if len(bad_lines) > MAX_ROWS:
            rest = bad_lines[MAX_ROWS:]
            lines.append(("FAIL" if any(m == "FAIL" for m, _ in rest) else "WARN",
                          f"overrides {name}: {len(rest)} more rows like these"))
    return lines


def existing_parent(path):
    path = os.path.abspath(path)
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return path


def parse_vulkaninfo(text):
    """[{name, type, api, driver}] from `vulkaninfo --summary`."""
    devices, cur = [], None
    for line in text.splitlines():
        m = re.match(r"\s*(deviceName|deviceType|apiVersion|driverName)\s*=\s*(.+?)\s*$", line)
        if not m:
            if re.match(r"\s*GPU\d+:\s*$", line):
                cur = {}
                devices.append(cur)
            continue
        if cur is None:
            cur = {}
            devices.append(cur)
        key = {"deviceName": "name", "deviceType": "type", "apiVersion": "api", "driverName": "driver"}[m.group(1)]
        cur[key] = m.group(2)
    return [d for d in devices if d.get("name")]


def section_graphics(run=subprocess.run, which=shutil.which, system=None, icd_dirs=ICD_DIRS):
    system = system or platform.system()
    exe = which("vulkaninfo")
    if exe:
        try:
            r = run([exe, "--summary"], capture_output=True, text=True, timeout=60)
            devices = parse_vulkaninfo(r.stdout) if r.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            devices = []
        if not devices:
            return [("FAIL", "Vulkan: vulkaninfo found no device; install or update the GPU driver")]
        lines = []
        for d in devices:
            cpu = bool(CPU_DEVICE.search(d["name"])) or "CPU" in d.get("type", "")
            lines.append(("note" if cpu else "ok", f"Vulkan device: {d['name']} ({d.get('type', '?')}, API "
                          f"{d.get('api', '?')}, driver {d.get('driver', '?')})"))
        if all(m == "note" for m, _ in lines):
            lines.append(("WARN", "Vulkan: only a CPU device; the game will run very slowly. Install the GPU's "
                                  "Vulkan driver"))
        return lines
    if system == "Darwin":
        return [("note", "graphics: macOS uses Metal; not probed")]
    if system == "Windows":
        dll = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "vulkan-1.dll")
        return [("note" if os.path.isfile(dll) else "WARN",
                 "Vulkan loader " + ("found" if os.path.isfile(dll) else "not found: install the GPU driver")
                 + "; vulkaninfo (Vulkan SDK) not found, so no device was listed")]
    icds = sorted({os.path.basename(p) for d in icd_dirs for p in glob.glob(os.path.join(d, "*.json"))})
    if not icds:
        return [("WARN", "Vulkan: no driver manifests found and no vulkaninfo; install the GPU's Vulkan driver "
                         "(and vulkan-tools to list devices)")]
    gpu = [i for i in icds if not CPU_DEVICE.search(i) and not i.startswith("lvp_")]
    return [("note", f"Vulkan driver manifests: {', '.join(icds)}; install vulkan-tools (vulkaninfo) to list the "
                     f"devices")] + ([] if gpu else [("WARN", "Vulkan: only a CPU driver (lavapipe) found")])


def section_disk(work, need_gib, usage=shutil.disk_usage):
    free = usage(existing_parent(work)).free / 2**30
    if need_gib and free < need_gib:
        return [("FAIL", f"disk: {free:.1f} GiB free where the build writes, the port needs {need_gib} GiB")]
    return [("ok", f"disk: {free:.1f} GiB free where the build writes" + (f" (need {need_gib})" if need_gib else ""))]


def section_machine(probe_report):
    line = f"{platform.system()} {platform.release()} {platform.machine()}"
    if probe_report:
        line += (f", {probe_report['cpus']} CPUs, {probe_report['mem_total_gib']} GiB RAM "
                 f"({probe_report['mem_avail_gib']} free), {probe_report['jobs']} compile jobs")
    return [("note", line)]


# ---- redaction ----

def redactor(folders, work, named=()):
    subs = []
    for path, tag in named:
        for p in {os.path.abspath(path), os.path.realpath(path)}:
            subs.append((p, tag))
    for name, folder in folders.items():
        for p in {os.path.abspath(folder), os.path.realpath(folder)}:
            subs.append((p, f"<input:{name}>"))
    for p in {os.path.abspath(work), os.path.realpath(work)}:
        subs.append((p, "<work>"))
    home = os.path.expanduser("~")
    if home and home not in ("/", "~"):
        subs.append((home, "<home>"))
    subs.sort(key=lambda s: -len(s[0]))   # the longest path first, so a folder under home keeps its own tag
    words = []
    for value, tag in ((safe(getpass.getuser), "<user>"), (safe(socket.gethostname), "<host>")):
        if value and len(value) >= 2:
            words.append((re.compile(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])", re.I), tag))

    def redact(text):
        for p, tag in subs:
            text = text.replace(p, tag)
        text = re.sub(r"\b[0-9a-fA-F]{64}\b", "<hash>", text)
        for pat, tag in words:
            text = pat.sub(tag, text)
        return text
    return redact


def safe(fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001  (no user or host name is fine)
        return ""


def main(argv=None, probe=None, graphics=None, usage=shutil.disk_usage):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="the port's doctor config (loom.doctor/1)")
    ap.add_argument("--input", action="append", default=[], metavar="NAME=FOLDER")
    ap.add_argument("--work", default=".", help="where the build writes (default: the current folder)")
    ap.add_argument("--toolchain-root", help="the toolchain folder (default: the user's cache folder)")
    ap.add_argument("--json", help="also write the report as JSON")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
        folders = parse_inputs(a.input, cfg)
    except (OSError, ValueError, UsageError) as e:
        print(f"doctor: {e}", file=sys.stderr)
        return 2
    named = [(os.path.dirname(os.path.abspath(a.config)), "<port>")] + ([(cfg["loom"], "<loom>")] if "loom" in cfg
                                                                         else [])
    redact = redactor(folders, a.work, named)
    tool_lines, probe_report = section_toolchain(a.toolchain_root, probe)
    sections = [("inputs", section_inputs(cfg, folders)), ("toolchain", tool_lines), ("pins", section_pins(cfg)),
                ("graphics", (graphics or section_graphics)()),
                ("disk", section_disk(a.work, cfg.get("disk_gib"), usage)), ("machine", section_machine(probe_report))]
    problems = sum(1 for _, lines in sections for mark, _t in lines if mark == "FAIL")
    out = [f"Loom setup doctor: {cfg.get('title', 'port')}"]
    for title, lines in sections:
        out.append(f"{title}:")
        out += [f"  {mark:4} {text}" for mark, text in lines]
    out.append(f"DOCTOR FAIL {problems} problem{'' if problems == 1 else 's'}" if problems else "DOCTOR OK")
    text = redact("\n".join(out))
    print(text)
    if a.json:
        doc = {"schema": "loom.doctor-report/1", "title": cfg.get("title", ""), "problems": problems,
               "sections": {t: [{"mark": m, "text": redact(x)} for m, x in lines] for t, lines in sections}}
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1)
            f.write("\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
