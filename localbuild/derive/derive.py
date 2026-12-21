#!/usr/bin/env python3
"""Derived-data steps for a port's local build: title tools run on the player's own files, outputs stay private.

    derive.py plan  --steps steps.json INPUTS --work DIR [TOOLS] [--repo DIR] [--only ID ...] [--rehash]
    derive.py run   --steps steps.json INPUTS --work DIR [TOOLS] [--repo DIR] [--only ID ...] [--force] [--rehash]
    derive.py adopt --steps steps.json INPUTS --work DIR [TOOLS] --step ID --from DIR [--move] [--repo DIR]
    derive.py guard --work DIR TREE [TREE ...]
    derive.py leaks --work DIR [--path PATH ...] TREE [TREE ...]

    INPUTS: --inputs DIR, and/or --input ROLE=PATH (repeatable) or --input-map FILE (a JSON object ROLE -> PATH)
    TOOLS:  --tool NAME=PATH (repeatable) or --tool-map FILE (a JSON object NAME -> PATH)

A title declares its steps in steps.json (in its own repository); the tools themselves stay in that repository:

    {"schema": "port-derive/1",
     "steps": [
       {"id": "rtti", "version": "rtti_dump 1",
        "cmd": ["python3", "tools/rtti_dump.py", "{in:eboot}", "{out}/rtti.json"],
        "tool_files": ["tools/rtti_dump.py"],
        "inputs": {"eboot": "input:game/USRDIR/EBOOT.ELF"},
        "outputs": ["rtti.json"]},
       {"id": "levels", "version": "1", "tools": ["spindle", "blender"],
        "cmd": ["{tool:blender}", "-b", "-P", "{tool:spindle}/spindle/core/cli.py", "--", "..."],
        "inputs": {"rtti": "step:rtti/rtti.json", "disc": "input:disc/data_ps3.psarc"},
        "outputs": ["scenes"]}]}

- inputs: "input:REL" is one of the player's files or folders (checked first by pack/inputs). When REL's first
  part is a role given with --input ROLE=PATH, the rest is under that PATH ("input:disc" is PATH itself); otherwise
  REL is under --inputs. "step:ID/REL" is an earlier step's output. Steps run in dependency order; a cycle or unknown
  reference is refused. An input may itself be a link (the player's choice); links inside an input folder are not.
- tools: programs the build fetched at a pinned version (Spindle, Blender, a lifter), named by the step and given
  with --tool NAME=PATH. {tool:NAME} is the tool's real path, and PORT_TOOL_<NAME> is set for each declared tool.
  The tool's content hash is recorded (a folder skips .git, __pycache__ and *.pyc), so a new pin reruns the step.
- cmd is an argv list, never a shell line. {in:NAME} is an input's absolute path, {out} the step's output folder,
  {repo} the title repository. The tool runs in --repo with PORT_DERIVE_STEP and PORT_DERIVE_OUT set.
- outputs: files or folders the tool must leave in {out}. A step writes into a fresh folder that replaces
  WORK/ID only when the tool succeeded and every output exists, so a failed run never looks done.
- Each finished step records WORK/ID/.derive.json: the step's version and argv, the sha256 of each input, tool file
  and named tool, and the sha256 of every output file. Hashes are cached in WORK/.derive-hashes.json by path, size,
  inode, mtime and ctime, so an unchanged 10 GB archive is hashed once, not on every plan; --rehash ignores the cache. `plan` lists what would run and why, without running anything; `run`
  reruns a step only when its record no longer matches (or with --force), and then every step after it that uses it.
- adopt takes outputs that already exist (for example a lift made earlier by the same tool) as the step's result
  instead of running it: the outputs are copied (or moved with --move) into WORK/ID and recorded against the current
  inputs and tool files, marked "adopted" with where they came from. That is the operator's word that they match;
  plan then reports the step up to date until an input, tool file or version changes.
- Everything a step writes is derived from the player's game and is never shipped or committed. `guard` fails when a
  tree (an offline bundle, a repository, an exported project) holds a derived file: one whose sha256 matches a
  recorded output, or a folder marked with .port-derived.
- `leaks` fails when a file in a tree (the built project and library, a bundle, a crash report) holds one of the
  player's own folder paths: the work folder, the home folder, or any --path (the game folder). Each is looked for
  as given and resolved, with either slash, in UTF-8 and UTF-16. It names the file inside its tree and which folder
  it holds, never the path itself, so the report can be shared. derive's own records, which name the folders on
  purpose, are skipped. Standard library only.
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

SCHEMA = "port-derive/1"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,47}")
ROLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,47}")
PLACEHOLDER = re.compile(r"\{(in:[A-Za-z_][A-Za-z0-9_]*|tool:[A-Za-z_][A-Za-z0-9_]*|out|repo)\}")
RECORD = ".derive.json"
MARK = ".port-derived"
CACHE = ".derive-hashes.json"
KEYS = {"id", "version", "cmd", "tool_files", "tools", "inputs", "outputs", "timeout"}
TOOL_SKIP_DIRS = {".git", "__pycache__"}
RACY_NS = 2_000_000_000  # a file changed this recently is hashed but not cached


class Refused(Exception):
    pass


def relative(rel, what):
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        raise Refused(f"{what}: expected a relative path, got {rel!r}")
    parts = rel.rstrip("/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise Refused(f"{what}: {rel!r} has an empty, . or .. part")
    return "/".join(parts)


def load(path):
    with open(path) as stream:
        doc = json.load(stream)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("steps"), list):
        raise Refused(f"{path}: expected {{\"schema\": \"{SCHEMA}\", \"steps\": [...]}}")
    steps, seen = [], set()
    for n, step in enumerate(doc["steps"]):
        where = f"steps[{n}]"
        if not isinstance(step, dict) or set(step) - KEYS:
            raise Refused(f"{where}: unknown keys {sorted(set(step) - KEYS) if isinstance(step, dict) else step}")
        sid = step.get("id")
        if not isinstance(sid, str) or not ID.fullmatch(sid) or sid in seen:
            raise Refused(f"{where}.id: expected a new lowercase id, got {sid!r}")
        seen.add(sid)
        if not isinstance(step.get("version"), str) or not step["version"]:
            raise Refused(f"{sid}.version: expected the tool's version string")
        cmd = step.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd):
            raise Refused(f"{sid}.cmd: expected a list of strings (argv, no shell)")
        inputs = step.get("inputs", {})
        if not isinstance(inputs, dict):
            raise Refused(f"{sid}.inputs: expected an object")
        for name, ref in inputs.items():
            if not NAME.fullmatch(name) or not isinstance(ref, str):
                raise Refused(f"{sid}.inputs.{name}: bad name or reference")
            kind, _, rest = ref.partition(":")
            if kind == "input":
                relative(rest, f"{sid}.inputs.{name}")
            elif kind == "step":
                dep, _, sub = rest.partition("/")
                if dep not in seen or dep == sid:
                    raise Refused(f"{sid}.inputs.{name}: {ref!r} names no earlier step")
                relative(sub, f"{sid}.inputs.{name}")
            else:
                raise Refused(f"{sid}.inputs.{name}: expected input:PATH or step:ID/PATH, got {ref!r}")
        tools = step.get("tools", [])
        if not isinstance(tools, list) or not all(isinstance(t, str) and NAME.fullmatch(t) for t in tools) \
                or len(set(tools)) != len(tools):
            raise Refused(f"{sid}.tools: expected a list of distinct tool names")
        for arg in cmd:
            for ph in PLACEHOLDER.findall(arg):
                if ph.startswith("in:") and ph[3:] not in inputs:
                    raise Refused(f"{sid}.cmd: {{{ph}}} names no input")
                if ph.startswith("tool:") and ph[5:] not in tools:
                    raise Refused(f"{sid}.cmd: {{{ph}}} names no tool in {sid}.tools")
            if re.search(r"\{(?!in:|tool:|out\}|repo\})", arg):
                raise Refused(f"{sid}.cmd: unknown placeholder in {arg!r}")
        outputs = step.get("outputs")
        if not isinstance(outputs, list) or not outputs:
            raise Refused(f"{sid}.outputs: expected at least one output")
        step = dict(step, outputs=[relative(o, f"{sid}.outputs") for o in outputs],
                    tool_files=[relative(t, f"{sid}.tool_files") for t in step.get("tool_files", [])], inputs=inputs,
                    tools=tools)
        if step["outputs"] and any(o in (RECORD, MARK) for o in step["outputs"]):
            raise Refused(f"{sid}.outputs: {RECORD} and {MARK} are the runner's")
        timeout = step.get("timeout", 0)
        if type(timeout) is not int or timeout < 0:
            raise Refused(f"{sid}.timeout: expected whole seconds")
        steps.append(step)
    return steps


class Hasher:
    """sha256 of files and folders, cached by (size, inode, device, mtime, ctime) in WORK/.derive-hashes.json."""

    def __init__(self, cache_path=None, rehash=False):
        self.cache_path, self.rehash, self.seen, self.old = cache_path, rehash, {}, {}
        if cache_path and os.path.isfile(cache_path):
            try:
                with open(cache_path) as stream:
                    self.old = json.load(stream)
            except ValueError:
                self.old = {}

    def file(self, path):
        real = os.path.realpath(path)
        st = os.stat(real)
        key = [st.st_size, st.st_ino, st.st_dev, st.st_mtime_ns, st.st_ctime_ns]
        hit = self.seen.get(real) or (None if self.rehash else self.old.get(real))
        if hit and hit[:5] == key:
            self.seen[real] = hit
            return hit[5]
        h = hashlib.sha256()
        with open(real, "rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                h.update(block)
        digest = h.hexdigest()
        if time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns) > RACY_NS:  # not while it may still be changing
            self.seen[real] = key + [digest]
        return digest

    def path(self, path, follow=False, skip=False):
        """A file's sha256, or "dir:" + the hash of a folder's sorted file list; None when missing.

        follow: the path itself may be a link (an input the player pointed at). Links inside a folder are refused.
        skip: leave out .git, __pycache__ and *.pyc (for a tool's folder)."""
        if os.path.islink(path):
            if not follow:
                raise Refused(f"{path} is a link")
            path = os.path.realpath(path)
        if os.path.isfile(path):
            return self.file(path)
        if os.path.isdir(path):
            whole = hashlib.sha256()
            for rel, digest in sorted(self.tree(path, skip).items()):
                whole.update(f"{rel}\0{digest}\n".encode())
            return "dir:" + whole.hexdigest()
        return None

    def tree(self, folder, skip=False):
        out = {}
        for base, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not (skip and d in TOOL_SKIP_DIRS))
            for name in files:
                if name in (RECORD, MARK, CACHE) or (skip and name.endswith(".pyc")):
                    continue
                path = os.path.join(base, name)
                if os.path.islink(path):
                    raise Refused(f"{path} is a link")
                out[os.path.relpath(path, folder).replace(os.sep, "/")] = self.file(path)
        return out

    def moved(self, old, new):
        """A folder was renamed: its files keep their cached hashes under the new path."""
        old, new = os.path.realpath(old), os.path.realpath(new)
        for key in [k for k in self.seen if k.startswith(old + os.sep)]:
            self.seen[new + key[len(old):]] = self.seen.pop(key)

    def save(self):
        if not self.cache_path:
            return
        keep = {k: v for k, v in self.old.items() if k not in self.seen and os.path.exists(k)}
        keep.update(self.seen)
        temp = self.cache_path + ".tmp"
        with open(temp, "w") as stream:
            json.dump(keep, stream)
        os.replace(temp, self.cache_path)


class Context:
    def __init__(self, work, repo, inputs=None, roles=None, tools=None, rehash=False):
        self.work, self.repo, self.inputs = work, repo, inputs
        self.roles = {k: os.path.abspath(v) for k, v in (roles or {}).items()}
        self.tools = {k: os.path.realpath(v) for k, v in (tools or {}).items()}
        self.hasher = Hasher(os.path.join(work, CACHE), rehash)

    def input_path(self, rel):
        role, _, rest = rel.partition("/")
        if role in self.roles:
            return os.path.join(self.roles[role], rest) if rest else self.roles[role]
        return os.path.join(self.inputs, rel) if self.inputs else None


def file_hashes(folder, hasher):
    return hasher.tree(folder)


def resolve(step, ctx):
    paths = {}
    for name, ref in step["inputs"].items():
        kind, _, rest = ref.partition(":")
        if kind == "input":
            paths[name] = ctx.input_path(rest)
        else:
            dep, _, sub = rest.partition("/")
            paths[name] = os.path.join(ctx.work, dep, sub)
    return paths


def wanted_record(step, ctx):
    paths = resolve(step, ctx)
    record = {"step": step["id"], "version": step["version"], "cmd": step["cmd"], "inputs": {}, "tool_files": {},
              "tools": {}, "tool_paths": {}}
    for name, path in sorted(paths.items()):
        record["inputs"][name] = ctx.hasher.path(path, follow=True) if path else None
    for rel in step["tool_files"]:
        record["tool_files"][rel] = ctx.hasher.path(os.path.join(ctx.repo, rel))
    for name in step["tools"]:
        where = ctx.tools.get(name)
        record["tools"][name] = ctx.hasher.path(where, follow=True, skip=True) if where else None
        record["tool_paths"][name] = where
    return record, paths


def status(step, ctx, changed):
    """(state, reason): state is "ok", "run" or "blocked"."""
    work = ctx.work
    record, paths = wanted_record(step, ctx)
    missing = [n for n, h in record["inputs"].items() if h is None]
    if missing:
        deps = {step["inputs"][n].partition(":")[2].partition("/")[0] for n in missing
                if step["inputs"][n].startswith("step:")}
        if deps and deps <= changed:
            return "run", f"after {', '.join(sorted(deps))}"
        return "blocked", f"missing input {', '.join(missing)}"
    missing_files = [t for t, h in record["tool_files"].items() if h is None]
    if missing_files:
        return "blocked", f"missing tool file {', '.join(missing_files)}"
    missing_tools = [t for t, h in record["tools"].items() if h is None]
    if missing_tools:
        return "blocked", "missing tool " + ", ".join(f"{t} (give --tool {t}=PATH)" for t in missing_tools)
    uses = {r.partition(":")[2].partition("/")[0] for r in step["inputs"].values() if r.startswith("step:")}
    if uses & changed:
        return "run", f"uses {', '.join(sorted(uses & changed))}, which runs first"
    path = os.path.join(work, step["id"], RECORD)
    if not os.path.isfile(path):
        return "run", "never run"
    with open(path) as stream:
        done = json.load(stream)
    for key, label in (("version", "tool version"), ("cmd", "command")):
        if done.get(key) != record[key]:
            return "run", f"{label} changed"
    for group, label in (("inputs", "input"), ("tool_files", "tool file"), ("tools", "tool")):
        diff = sorted(k for k in set(record[group]) | set(done.get(group, {}))
                      if record[group].get(k) != done.get(group, {}).get(k))
        if diff:
            return "run", f"{label} {', '.join(diff)} changed"
    outputs = done.get("outputs", {})
    for rel in step["outputs"]:
        if not os.path.exists(os.path.join(work, step["id"], rel)):
            return "run", f"output {rel} missing"
    current = file_hashes(os.path.join(work, step["id"]), ctx.hasher)
    if current != outputs:
        return "run", "outputs changed since the run"
    return "ok", "up to date"


def select(steps, only):
    if not only:
        return steps
    unknown = set(only) - {s["id"] for s in steps}
    if unknown:
        raise Refused(f"--only: unknown step {sorted(unknown)}")
    keep = set(only)
    for step in reversed(steps):  # and what they need
        if step["id"] in keep:
            keep |= {r.partition(":")[2].partition("/")[0] for r in step["inputs"].values() if r.startswith("step:")}
    return [s for s in steps if s["id"] in keep]


def plan(steps, ctx, force=False):
    rows, changed = [], set()
    for step in steps:
        state, reason = status(step, ctx, changed)
        if force and state == "ok":
            state, reason = "run", "forced"
        if state == "run":
            changed.add(step["id"])
        rows.append((step, state, reason))
    return rows


def expand(arg, paths, out, ctx):
    def sub(m):
        key = m.group(1)
        if key == "out":
            return out
        if key == "repo":
            return os.path.abspath(ctx.repo)
        if key.startswith("tool:"):
            return ctx.tools[key[5:]]
        return os.path.abspath(paths[key[3:]])
    return PLACEHOLDER.sub(sub, arg)


def keep_times(temp, final, outputs, hasher):
    """An output identical to the one it replaces keeps that file's times, so a build tool that compares times (Ninja,
    Make) recompiles only the outputs that changed: a relift that changes one chunk rebuilds one chunk. The old file
    must still match its record; one edited since keeps nothing, or a build would trust an object made from the edit."""
    try:
        with open(os.path.join(final, RECORD)) as stream:
            before = json.load(stream).get("outputs", {})
    except (OSError, ValueError):
        return 0
    kept = 0
    for rel, digest in outputs.items():
        prev = os.path.join(final, rel)
        if not digest or before.get(rel) != digest or os.path.islink(prev) or not os.path.isfile(prev):
            continue
        if hasher.file(prev) != digest:
            continue
        st = os.stat(prev)
        os.utime(os.path.join(temp, rel), ns=(st.st_atime_ns, st.st_mtime_ns))
        kept += 1
    return kept


def run_step(step, ctx):
    work, repo = ctx.work, ctx.repo
    record, paths = wanted_record(step, ctx)
    final = os.path.join(work, step["id"])
    temp = os.path.join(work, f".{step['id']}.running")
    shutil.rmtree(temp, ignore_errors=True)
    os.makedirs(temp)
    argv = [expand(a, paths, os.path.abspath(temp), ctx) for a in step["cmd"]]
    env = dict(os.environ, PORT_DERIVE_STEP=step["id"], PORT_DERIVE_OUT=os.path.abspath(temp))
    env.update({f"PORT_TOOL_{name.upper()}": ctx.tools[name] for name in step["tools"]})
    start = time.monotonic()
    try:
        rc = subprocess.run(argv, cwd=repo, env=env, timeout=step.get("timeout") or None).returncode
    except subprocess.TimeoutExpired:
        rc = "timeout"
    except OSError as exc:
        rc = f"could not start: {exc}"
    if rc != 0:
        shutil.rmtree(temp, ignore_errors=True)
        raise Refused(f"step {step['id']} failed ({rc}); nothing kept")
    missing = [o for o in step["outputs"] if not os.path.exists(os.path.join(temp, o))]
    if missing:
        shutil.rmtree(temp, ignore_errors=True)
        raise Refused(f"step {step['id']} left no {', '.join(missing)}; nothing kept")
    record["outputs"] = file_hashes(temp, ctx.hasher)
    record["unchanged"] = keep_times(temp, final, record["outputs"], ctx.hasher)
    record["seconds"] = round(time.monotonic() - start, 2)
    record["finished"] = time.strftime("%Y-%m-%d %H:%M %Z")
    with open(os.path.join(temp, RECORD), "w") as stream:
        json.dump(record, stream, indent=1)
    with open(os.path.join(temp, MARK), "w") as stream:
        stream.write("Derived from the player's own game files by a local build step. Never ship or commit.\n")
    shutil.rmtree(final, ignore_errors=True)
    real_temp = os.path.realpath(temp)
    os.rename(temp, final)
    ctx.hasher.moved(real_temp, final)
    return record


def adopt(step, ctx, source, move=False):
    work = ctx.work
    if os.path.islink(source) or not os.path.isdir(source):
        raise Refused(f"--from {source} is not a folder")
    missing = [o for o in step["outputs"] if not os.path.exists(os.path.join(source, o))]
    if missing:
        raise Refused(f"--from {source} lacks {', '.join(missing)}")
    record, paths = wanted_record(step, ctx)
    absent = [n for group in ("inputs", "tool_files", "tools") for n, h in record[group].items() if h is None]
    if absent:
        raise Refused(f"cannot record {step['id']}: missing {', '.join(absent)}")
    final = os.path.join(work, step["id"])
    temp = os.path.join(work, f".{step['id']}.adopting")
    shutil.rmtree(temp, ignore_errors=True)
    os.makedirs(temp)
    for rel in step["outputs"]:
        src, dst = os.path.join(source, rel), os.path.join(temp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if move:
            os.rename(src, dst)
        elif os.path.isdir(src):
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copyfile(src, dst)
    record["outputs"] = file_hashes(temp, ctx.hasher)
    record["unchanged"] = keep_times(temp, final, record["outputs"], ctx.hasher)
    record["adopted"] = {"from": os.path.abspath(source), "moved": move}
    record["finished"] = time.strftime("%Y-%m-%d %H:%M %Z")
    with open(os.path.join(temp, RECORD), "w") as stream:
        json.dump(record, stream, indent=1)
    with open(os.path.join(temp, MARK), "w") as stream:
        stream.write("Derived from the player's own game files by a local build step. Never ship or commit.\n")
    shutil.rmtree(final, ignore_errors=True)
    real_temp = os.path.realpath(temp)
    os.rename(temp, final)
    ctx.hasher.moved(real_temp, final)
    return record


def guard(work, trees):
    hasher = Hasher(os.path.join(work, CACHE))
    derived = set()
    for base, dirs, files in os.walk(work):
        if RECORD in files:
            with open(os.path.join(base, RECORD)) as stream:
                derived |= {h for h in json.load(stream).get("outputs", {}).values() if h}
    problems = []
    for tree in trees:
        for base, dirs, files in os.walk(tree):
            dirs[:] = [d for d in dirs if d != ".git"]
            if MARK in files:
                problems.append(f"{base}: a derived-data folder ({MARK})")
                dirs[:] = []
                continue
            for name in files:
                path = os.path.join(base, name)
                if os.path.isfile(path) and not os.path.islink(path) and hasher.file(path) in derived:
                    problems.append(f"{path}: identical to a derived output")
    return problems


LEAK_BLOCK = 1 << 23


def leak_needles(work, paths):
    """[(bytes, label)], longest first: each private folder as given and resolved, with either slash, UTF-8 and -16."""
    named = [("the work folder", work)] + [("a --path folder", p) for p in paths]
    home = os.path.expanduser("~")
    if home and home != "~":
        named.append(("the home folder", home))
    found = {}
    for label, path in named:
        for form in {os.path.abspath(path), os.path.realpath(path)}:
            form = form.rstrip("/\\")
            if len(form) < 5:          # "/", "/tmp", "C:\\": too short to mean anything private
                continue
            for text in {form, form.replace("\\", "/"), form.replace("/", "\\")}:
                for encoding in ("utf-8", "utf-16-le"):
                    found.setdefault(text.encode(encoding), label)
    return sorted(found.items(), key=lambda item: -len(item[0]))


def holds(path, needles):
    """The label of the first private folder this file holds, or None. Reads in blocks that overlap."""
    keep = max(len(n) for n, _ in needles) - 1
    tail = b""
    with open(path, "rb") as stream:
        while True:
            block = stream.read(LEAK_BLOCK)
            if not block:
                return None
            data = tail + block
            for needle, label in needles:
                if needle in data:
                    return label
            tail = data[-keep:] if keep else b""


def leaks(work, trees, paths=()):
    needles = leak_needles(work, paths)
    problems, scanned = [], 0
    for tree in trees:
        name = os.path.basename(os.path.normpath(tree))
        for base, dirs, files in os.walk(tree):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for file in sorted(files):
                path = os.path.join(base, file)
                if file in (RECORD, CACHE) or os.path.islink(path) or not os.path.isfile(path):
                    continue
                scanned += 1
                label = holds(path, needles) if needles else None
                if label:
                    rel = os.path.relpath(path, tree).replace(os.sep, "/")
                    problems.append(f"{name}/{rel}: holds {label}'s path")
    return problems, scanned


def pairs(items, maps, what):
    """NAME=PATH arguments plus JSON map files, into one dict; a name given twice is refused."""
    out = {}
    for path in maps:
        with open(path) as stream:
            doc = json.load(stream)
        if not isinstance(doc, dict) or not all(isinstance(v, str) for v in doc.values()):
            raise Refused(f"{path}: expected a JSON object of {what} -> path")
        items = [f"{k}={v}" for k, v in doc.items()] + items
    for item in items:
        name, sep, path = item.partition("=")
        pattern = ROLE if what == "role" else NAME
        if not sep or not path or not pattern.fullmatch(name):
            raise Refused(f"expected {what.upper()}=PATH, got {item!r}")
        if name in out:
            raise Refused(f"{what} {name} given twice")
        out[name] = os.path.expanduser(path)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="action", required=True)
    for action in ("plan", "run", "adopt"):
        p = sub.add_parser(action)
        p.add_argument("--steps", required=True)
        p.add_argument("--inputs", default=None, help="a folder of the player's files (checked by pack/inputs first)")
        p.add_argument("--input", action="append", default=[], metavar="ROLE=PATH",
                       help="a role's file or folder: input:ROLE/REL resolves under PATH")
        p.add_argument("--input-map", action="append", default=[], metavar="FILE", help="JSON object ROLE -> PATH")
        p.add_argument("--tool", action="append", default=[], metavar="NAME=PATH", help="a pinned program a step uses")
        p.add_argument("--tool-map", action="append", default=[], metavar="FILE", help="JSON object NAME -> PATH")
        p.add_argument("--work", required=True, help="the private derived-data folder, never shipped")
        p.add_argument("--repo", default=None, help="the title repository the tools run in (default: the steps file's)")
        p.add_argument("--rehash", action="store_true", help="hash everything again, ignoring the hash cache")
        if action == "adopt":
            p.add_argument("--step", required=True)
            p.add_argument("--from", dest="source", required=True, help="a folder holding the step's outputs")
            p.add_argument("--move", action="store_true", help="move instead of copy (same filesystem)")
        else:
            p.add_argument("--only", action="append", default=[])
            p.add_argument("--force", action="store_true")
    p = sub.add_parser("guard")
    p.add_argument("--work", required=True)
    p.add_argument("trees", nargs="+")
    p = sub.add_parser("leaks")
    p.add_argument("--work", required=True)
    p.add_argument("--path", action="append", default=[], help="another private folder, such as the game folder")
    p.add_argument("trees", nargs="+")
    args = ap.parse_args(argv)
    try:
        if args.action == "leaks":
            problems, scanned = leaks(args.work, args.trees, args.path)
            for line in problems:
                print(f"LEAK {line}")
            print(f"derive leaks: {'FAIL' if problems else 'PASS'} ({len(problems)} of {scanned} files hold a "
                  "private path)")
            return 1 if problems else 0
        if args.action == "guard":
            problems = guard(args.work, args.trees)
            for line in problems:
                print(f"DERIVED {line}")
            print(f"derive guard: {'FAIL' if problems else 'PASS'} ({len(problems)} derived files)")
            return 1 if problems else 0
        roles = pairs(args.input, args.input_map, "role")
        if not args.inputs and not roles:
            raise Refused("give --inputs DIR, --input ROLE=PATH or --input-map FILE")
        repo = args.repo or os.path.dirname(os.path.abspath(args.steps))
        os.makedirs(args.work, exist_ok=True)
        ctx = Context(args.work, repo, args.inputs, roles, pairs(args.tool, args.tool_map, "tool"), args.rehash)
        try:
            if args.action == "adopt":
                match = [s for s in load(args.steps) if s["id"] == args.step]
                if not match:
                    raise Refused(f"--step: no step {args.step!r}")
                record = adopt(match[0], ctx, args.source, args.move)
                print(f"adopted  {args.step:16} {len(record['outputs'])} files from {args.source}")
                return 0
            rows = plan(select(load(args.steps), args.only), ctx, args.force)
            for step, state, reason in rows:
                print(f"{state:8} {step['id']:16} {reason}")
            if args.action == "plan":
                return 0
            blocked = [s["id"] for s, state, _ in rows if state == "blocked"]
            if blocked:
                raise Refused(f"blocked: {', '.join(blocked)}; nothing run")
            for step, state, _ in rows:
                if state == "run":
                    record = run_step(step, ctx)
                    print(f"done     {step['id']:16} {len(record['outputs'])} files ({record['unchanged']} unchanged) in "
                          f"{record['seconds']} s")
            return 0
        finally:
            ctx.hasher.save()
    except (Refused, OSError, ValueError) as exc:
        print(f"derive: refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
