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
  REL is under --inputs. "step:ID/REL" is an earlier step's output: one it declares, or a path inside a declared
  folder. Steps run in dependency order; a cycle or unknown reference is refused. An input may itself be a link
  (the player's choice); links inside an input folder (to a file or a folder) are refused, never skipped, and so are
  links inside a tool's folder. A link left in a step's own folder (an earlier derive skipped linked folders) blocks
  the step until run --force replaces its outputs; the old folder is removed without following links.
- tools: programs the build fetched at a pinned version (Spindle, Blender, a lifter), named by the step and given
  with --tool NAME=PATH. {tool:NAME} is the tool's real path, and PORT_TOOL_<NAME> is set for each declared tool.
  The tool's content hash is recorded (a folder skips .git, __pycache__ and *.pyc), so a new pin reruns the step.
- cmd is an argv list, never a shell line. {in:NAME} is an input's absolute path, {out} the step's output folder,
  {repo} the title repository. The tool runs in --repo with PORT_DERIVE_STEP and PORT_DERIVE_OUT set.
- outputs: files or folders the tool must leave in {out}. A step writes into a fresh staging folder of its own
  (WORK/.ID.running-*, never reused) that replaces WORK/ID only when the tool succeeded and every output exists, so
  a failed run never looks done.
- WORK/ID is replaced only when it is absent, empty, or a step folder this runner wrote for ID (its .port-derived
  marker and a record naming ID). Anything else there stops run and adopt before any tool runs or file moves. The
  work folder may not overlap --inputs or an input role, and the repository may not sit inside it.
- Publishing never loses the last good result: WORK/ID is renamed to WORK/.ID.previous, the staged folder to
  WORK/ID, and only then is the old one removed. A failed rename puts the old folder back; after a crash between
  the two, the next plan, run or adopt restores it (or, when the new one was already in place, removes the old).
  adopt --move links the files into the staged folder and removes the originals only once they are published.
- Each finished step records WORK/ID/.derive.json: the step's version and argv, the sha256 of each input, tool file
  and named tool, each input's reference and the file name the tool is given (a renamed copy of an input file reruns
  the step; a record written before the names were kept reruns once, except that an adopted one keeps its output
  and run only writes the names into it), and the sha256 of every output file. Hashes are cached in
  WORK/.derive-hashes.json by path, size, inode, mtime and ctime, so an unchanged 10 GB archive is hashed once, not on
  every plan; --rehash ignores the cache. `plan` lists what would run and why, without running anything; `run`
  reruns a step only when its record no longer matches (or with --force), and then every step after it that uses it.
  Before any step starts, every input, tool file and tool is checked; only an input an earlier step in this run makes
  may be missing then, and it is checked again after that step, before the step that uses it.
- adopt takes outputs that already exist (for example a lift made earlier by the same tool) as the step's result
  instead of running it: the outputs are copied (or moved with --move) into WORK/ID and recorded against the current
  inputs and tool files, marked "adopted" with where they came from. That is the operator's word that they match;
  plan then reports the step up to date until an input, tool file or version changes.
- Everything a step writes is derived from the player's game and is never shipped or committed. `guard` fails when a
  tree (an offline bundle, a repository, an exported project) holds a derived file: one whose sha256 matches a
  recorded output, or a folder marked with .port-derived. --work must hold at least one step record with outputs;
  --marker-only checks for marked folders alone and says so.
- guard and leaks take folders or single files. A TREE, --work or --path that does not exist, a folder that cannot
  be read and a scan that finds no files are refused (exit 2), never passed; the result line counts what was read.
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
import tempfile
import time

SCHEMA = "port-derive/1"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,47}")
ROLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,47}")
PLACEHOLDER = re.compile(r"\{(in:[A-Za-z_][A-Za-z0-9_]*|tool:[A-Za-z_][A-Za-z0-9_]*|out|repo)\}")
RECORD = ".derive.json"
MARK = ".port-derived"
CACHE = ".derive-hashes.json"
NAMES_TMP = ".derive-names.tmp"
ADOPTED_NAMES = "up to date; adopted before input names were recorded: run records them without rerunning"
KEYS = {"id", "version", "cmd", "tool_files", "tools", "inputs", "outputs", "timeout"}
TOOL_SKIP_DIRS = {".git", "__pycache__"}
RACY_NS = 2_000_000_000  # a file changed this recently is hashed but not cached


class Refused(Exception):
    pass


class Linked(Refused):
    """A link inside a folder derive hashes. The message says what to do, which depends on whose folder it is."""

    def __init__(self, path, folder, what, sid=None):
        kind = "linked folder" if os.path.isdir(path) else "link"
        self.path, self.what = path, what
        if what == "input":
            advice = (f"is a {kind} inside an input folder; derive never follows it: link the folder itself as a "
                      f"top-level input instead" if kind == "linked folder" else f"is a link inside an input folder")
        elif what == "tool":
            advice = (f"is a {kind} inside a tool folder; derive never follows it: copy its files into the tool "
                      f"folder, or declare it as an input of the step instead")
        elif what == "output":
            advice = (f"is a {kind} in step {sid}'s outputs; derive never follows it: run --force to rerun the step "
                      f"(the link itself is removed, never what it points to)")
        else:
            advice = f"is a {kind} among the files for step {sid}; nothing kept: write the files themselves"
        super().__init__(f"{path} {advice}")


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
    steps, seen, made = [], set(), {}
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
                sub = relative(sub, f"{sid}.inputs.{name}")
                if not any(sub == o or sub.startswith(o + "/") for o in made[dep]):
                    raise Refused(f"{sid}.inputs.{name}: {ref!r} names no output of {dep} "
                                  f"({', '.join(made[dep])})")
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
        made[sid] = step["outputs"]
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

    def path(self, path, follow=False, skip=False, what="input"):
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
            for rel, digest in sorted(self.tree(path, skip, what).items()):
                whole.update(f"{rel}\0{digest}\n".encode())
            return "dir:" + whole.hexdigest()
        return None

    def tree(self, folder, skip=False, what="input", sid=None):
        """{relative path: sha256} of every file under folder. what (input, tool, output: an existing step folder,
        staged: a step's new files) only picks the advice when a link is found."""
        out = {}
        for base, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not (skip and d in TOOL_SKIP_DIRS))
            for name in dirs:  # os.walk lists a linked folder but never enters it: refuse it rather than skip it
                path = os.path.join(base, name)
                if os.path.islink(path):
                    raise Linked(path, folder, what, sid)
            for name in files:
                if name in (RECORD, MARK, CACHE) or (skip and name.endswith(".pyc")):
                    continue
                path = os.path.join(base, name)
                if os.path.islink(path):
                    raise Linked(path, folder, what, sid)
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


def file_hashes(folder, hasher, what="output", sid=None):
    return hasher.tree(folder, what=what, sid=sid)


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


def wanted_record(step, ctx, held=None):
    """held, if given, collects the inputs an earlier step made whose folder holds a link: their hash is None, like
    a missing input, so a step that a forced rerun of that earlier step replaces waits for it instead of failing."""
    paths = resolve(step, ctx)
    record = {"step": step["id"], "version": step["version"], "cmd": step["cmd"], "inputs": {}, "input_names": {},
              "tool_files": {}, "tools": {}, "tool_paths": {}}
    for name, path in sorted(paths.items()):
        try:
            record["inputs"][name] = ctx.hasher.path(path, follow=True) if path else None
        except Linked:
            if held is None or not step["inputs"][name].startswith("step:"):
                raise
            record["inputs"][name] = None
            held[name] = step["inputs"][name].partition(":")[2].partition("/")[0]
        # A converter may name its result after the file it is given (a scene called after its source), so the
        # reference and that file name are part of the key: a renamed copy with the same bytes reruns the step.
        # A folder's own name is not (a role folder can move); the names inside it are in its hash.
        record["input_names"][name] = {"ref": step["inputs"][name],
                                       "file": os.path.basename(os.path.abspath(path))
                                       if path and os.path.isfile(path) else None}
    for rel in step["tool_files"]:
        record["tool_files"][rel] = ctx.hasher.path(os.path.join(ctx.repo, rel), what="tool")
    for name in step["tools"]:
        where = ctx.tools.get(name)
        record["tools"][name] = ctx.hasher.path(where, follow=True, skip=True, what="tool") if where else None
        record["tool_paths"][name] = where
    return record, paths


def status(step, ctx, changed, force=False):
    """(state, reason): state is "ok", "run" or "blocked"."""
    work = ctx.work
    held = {}
    record, paths = wanted_record(step, ctx, held)
    pending, missing = {}, []    # pending: made by an earlier step that runs first, rechecked before this one runs
    for name, digest in record["inputs"].items():
        if digest is None:
            kind, _, rest = step["inputs"][name].partition(":")
            dep = rest.partition("/")[0]
            if kind == "step" and dep in changed:
                pending[name] = dep
            else:
                missing.append(f"{name} (step {held[name]}'s outputs hold a link)" if name in held else name)
    problems = []                # every independent file and tool is checked before any step starts
    if missing:
        problems.append(f"missing input {', '.join(missing)}")
    missing_files = [t for t, h in record["tool_files"].items() if h is None]
    if missing_files:
        problems.append(f"missing tool file {', '.join(missing_files)}")
    missing_tools = [t for t, h in record["tools"].items() if h is None]
    if missing_tools:
        problems.append("missing tool " + ", ".join(f"{t} (give --tool {t}=PATH)" for t in missing_tools))
    if problems:
        return "blocked", "; ".join(problems)
    if pending:
        return "run", f"after {', '.join(sorted(set(pending.values())))}"
    uses = {r.partition(":")[2].partition("/")[0] for r in step["inputs"].values() if r.startswith("step:")}
    if uses & changed:
        return "run", f"uses {', '.join(sorted(uses & changed))}, which runs first"
    path = os.path.join(work, step["id"], RECORD)
    if not os.path.isfile(path):
        return "run", "never run"
    try:
        with open(path) as stream:
            done = json.load(stream)
    except (OSError, ValueError):
        done = None
    if not isinstance(done, dict):
        return "run", "record unreadable"
    for key, label in (("version", "tool version"), ("cmd", "command")):
        if done.get(key) != record[key]:
            return "run", f"{label} changed"
    # A step adopted before input names were recorded keeps its adopted output: its inputs still hash the same, and
    # the operator vouched for the output. run writes the names into its record instead of rerunning it. Any other
    # record without names reruns once.
    unnamed = "input_names" not in done and isinstance(done.get("adopted"), dict)
    for group, label in (("inputs", "input"), ("input_names", "input name"), ("tool_files", "tool file"),
                         ("tools", "tool")):
        if group == "input_names" and unnamed:
            continue
        diff = sorted(k for k in set(record[group]) | set(done.get(group, {}))
                      if record[group].get(k) != done.get(group, {}).get(k))
        if diff:
            return "run", f"{label} {', '.join(diff)} changed"
    outputs = done.get("outputs", {})
    for rel in step["outputs"]:
        if not os.path.exists(os.path.join(work, step["id"], rel)):
            return "run", f"output {rel} missing"
    try:
        current = file_hashes(os.path.join(work, step["id"]), ctx.hasher, "output", step["id"])
    except Linked as exc:        # left by an earlier derive, which skipped links: only a forced rerun replaces it
        if force:
            return "run", f"forced; {exc.path} is removed as a link, never followed"
        return "blocked", str(exc)
    if current != outputs:
        return "run", "outputs changed since the run"
    return "ok", ADOPTED_NAMES if unnamed else "up to date"


def record_names(step, ctx):
    """Write the current input names into an adopted step's older record, leaving everything else as it was."""
    path = os.path.join(ctx.work, step["id"], RECORD)
    with open(path) as stream:
        done = json.load(stream)
    done["input_names"] = wanted_record(step, ctx)[0]["input_names"]
    temp = os.path.join(ctx.work, NAMES_TMP)        # beside the step folders, so a crash leaves no file in one
    with open(temp, "w") as stream:
        json.dump(done, stream, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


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
        state, reason = status(step, ctx, changed, force)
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


def owned(folder, sid):
    """True when folder may be replaced by step sid: absent, empty, or a step folder this runner wrote for sid."""
    if not os.path.lexists(folder):
        return True
    if os.path.islink(folder) or not os.path.isdir(folder):
        return False
    names = os.listdir(folder)
    if not names:
        return True
    if MARK not in names or RECORD not in names:
        return False
    try:
        with open(os.path.join(folder, RECORD)) as stream:
            record = json.load(stream)
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and record.get("step") == sid


def claim(step, ctx):
    """The step's folder, refused when it holds anything this runner did not write for the step."""
    final = os.path.join(ctx.work, step["id"])
    if not owned(final, step["id"]):
        raise Refused(f"{final} is not a folder this runner wrote for {step['id']} (no {MARK} marker and matching "
                      f"{RECORD}); move it away or choose another --work")
    return final


def inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def check_overlap(ctx):
    """The work folder holds only derived data: it may not overlap the player's inputs, nor hold the repository."""
    sources = ([("--inputs", ctx.inputs)] if ctx.inputs else []) + \
        [(f"input role {role}", path) for role, path in sorted(ctx.roles.items())]
    for label, path in sources:
        if inside(ctx.work, path) or inside(path, ctx.work):
            raise Refused(f"--work overlaps {label}: a step folder could replace the player's files")
    if inside(ctx.repo, ctx.work):
        raise Refused("--work overlaps the repository (--repo is inside it)")


def staging(work, sid, kind):
    """A new staging folder for one run: never an earlier run's, never someone else's."""
    return tempfile.mkdtemp(prefix=f".{sid}.{kind}-", dir=work)


def previous(work, sid):
    return os.path.join(work, f".{sid}.previous")


def recover(work, sid):
    """Finish a publish that was interrupted: restore WORK/.ID.previous when WORK/ID is gone, else drop it."""
    backup, final = previous(work, sid), os.path.join(work, sid)
    if not os.path.lexists(backup):
        return None
    if not owned(backup, sid):
        raise Refused(f"{backup} is not a folder this runner wrote for {sid}; move it away")
    if not os.listdir(backup):
        os.rmdir(backup)                      # an empty WORK/ID set aside: nothing to restore
        return None
    if os.path.isdir(final) and not os.path.islink(final) and not os.listdir(final):
        os.rmdir(final)                       # an empty folder is nothing to keep
    if not os.path.lexists(final):
        os.rename(backup, final)
        return "restored"
    if not owned(final, sid):
        raise Refused(f"{final} is not a folder this runner wrote for {sid}; move it away")
    shutil.rmtree(backup)                     # the new result was published before the interruption
    return "dropped"


def publish(temp, final, sid, hasher):
    """Put the verified staged folder in place of WORK/ID so that a failure at any point keeps a good result."""
    backup = previous(os.path.dirname(final), sid)
    if os.path.lexists(backup):
        raise Refused(f"{backup} is in the way; run plan to recover it first")
    had = os.path.lexists(final)
    real_temp = os.path.realpath(temp)
    try:
        if had:
            os.rename(final, backup)
        os.rename(temp, final)
    except BaseException:
        if had and not os.path.lexists(final) and os.path.lexists(backup):
            os.rename(backup, final)          # if this fails too, the next start restores it
        raise
    hasher.moved(real_temp, final)
    if had:
        shutil.rmtree(backup)                 # if this fails, the next start removes it


def absent(step, record):
    """What the step needs and does not have: inputs (with their reference), tool files and tools."""
    gone = [f"input {n} ({step['inputs'][n]})" for n, h in record["inputs"].items() if h is None]
    gone += [f"tool file {t}" for t, h in record["tool_files"].items() if h is None]
    gone += [f"tool {t}" for t, h in record["tools"].items() if h is None]
    return gone


def run_step(step, ctx):
    work, repo = ctx.work, ctx.repo
    record, paths = wanted_record(step, ctx)
    gone = absent(step, record)              # rechecked now that every producer has run
    if gone:
        raise Refused(f"step {step['id']} not run: missing {', '.join(gone)}")
    final = claim(step, ctx)
    temp = staging(work, step["id"], "running")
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
    try:
        record["outputs"] = file_hashes(temp, ctx.hasher, "staged", step["id"])
    except Linked:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    record["unchanged"] = keep_times(temp, final, record["outputs"], ctx.hasher)
    record["seconds"] = round(time.monotonic() - start, 2)
    record["finished"] = time.strftime("%Y-%m-%d %H:%M %Z")
    with open(os.path.join(temp, RECORD), "w") as stream:
        json.dump(record, stream, indent=1)
    with open(os.path.join(temp, MARK), "w") as stream:
        stream.write("Derived from the player's own game files by a local build step. Never ship or commit.\n")
    try:
        publish(temp, final, step["id"], ctx.hasher)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return record


def adopt(step, ctx, source, move=False):
    work = ctx.work
    if os.path.islink(source) or not os.path.isdir(source):
        raise Refused(f"--from {source} is not a folder")
    final = claim(step, ctx)
    if inside(source, final) or inside(final, source):
        raise Refused(f"--from {source} overlaps the step's folder {final}")
    missing = [o for o in step["outputs"] if not os.path.exists(os.path.join(source, o))]
    if missing:
        raise Refused(f"--from {source} lacks {', '.join(missing)}")
    record, paths = wanted_record(step, ctx)
    absent = [n for group in ("inputs", "tool_files", "tools") for n, h in record[group].items() if h is None]
    if absent:
        raise Refused(f"cannot record {step['id']}: missing {', '.join(absent)}")
    temp = staging(work, step["id"], "adopting")
    try:
        for rel in step["outputs"]:          # --move links: the originals stay until the result is published
            src, dst = os.path.join(source, rel), os.path.join(temp, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isdir(src):
                shutil.copytree(src, dst, symlinks=True, copy_function=link_or_copy if move else shutil.copy2)
            elif move:
                link_or_copy(src, dst)
            else:
                shutil.copyfile(src, dst)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    try:
        record["outputs"] = file_hashes(temp, ctx.hasher, "staged", step["id"])
    except Linked:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    record["unchanged"] = keep_times(temp, final, record["outputs"], ctx.hasher)
    record["adopted"] = {"from": os.path.abspath(source), "moved": move}
    record["finished"] = time.strftime("%Y-%m-%d %H:%M %Z")
    with open(os.path.join(temp, RECORD), "w") as stream:
        json.dump(record, stream, indent=1)
    with open(os.path.join(temp, MARK), "w") as stream:
        stream.write("Derived from the player's own game files by a local build step. Never ship or commit.\n")
    try:
        publish(temp, final, step["id"], ctx.hasher)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    if move:                                 # published: now the originals go
        for rel in step["outputs"]:
            src = os.path.join(source, rel)
            if os.path.isdir(src) and not os.path.islink(src):
                shutil.rmtree(src)
            else:
                os.remove(src)
    return record


def link_or_copy(src, dst):
    try:
        os.link(src, dst, follow_symlinks=False)
    except OSError:                          # another filesystem, or links not allowed: copy instead
        shutil.copy2(src, dst, follow_symlinks=False)


def walk_error(error):
    raise error


def scan_roots(trees):
    """Refuse a root that does not exist; a root may be a folder or a single file."""
    for tree in trees:
        if not os.path.exists(tree):
            raise Refused(f"{tree}: no such file or folder")


def scan_files(tree, skip_dir=None):
    """(base, files) for a folder root, walked without .git, sorted, stopping on any read error; a file root alone."""
    if not os.path.isdir(tree):
        yield os.path.dirname(tree), [os.path.basename(tree)]
        return
    for base, dirs, files in os.walk(tree, onerror=walk_error):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        if skip_dir and skip_dir(base, files):
            dirs[:] = []
            continue
        yield base, sorted(files)


def guard(work, trees, marker_only=False):
    """(problems, stats): derived files in the trees, and how many files, records and outputs were compared."""
    if not os.path.isdir(work):
        raise Refused(f"--work {work}: not a folder")
    scan_roots(trees)
    hasher = Hasher(os.path.join(work, CACHE))
    derived, records, outputs = set(), 0, 0
    if not marker_only:
        for base, files in scan_files(work):
            if RECORD in files:
                with open(os.path.join(base, RECORD)) as stream:
                    hashes = [h for h in json.load(stream).get("outputs", {}).values() if h]
                records += 1 if hashes else 0
                outputs += len(hashes)
                derived |= set(hashes)
        if not derived:
            raise Refused(f"--work {work}: no step records with outputs to compare against; run the steps first, or "
                          f"give --marker-only to check only for {MARK} folders")
    problems, checked = [], 0

    def marked(base, files):
        if MARK in files:
            problems.append(f"{base}: a derived-data folder ({MARK})")
            return True
        return False

    for tree in trees:
        for base, files in scan_files(tree, marked):
            for name in files:
                path = os.path.join(base, name)
                if os.path.islink(path) and path != tree or not os.path.isfile(path):
                    continue
                checked += 1
                if not marker_only and hasher.file(path) in derived:
                    problems.append(f"{path}: identical to a derived output")
    if not checked and not problems:
        raise Refused("no files to check in " + ", ".join(trees))
    return problems, {"checked": checked, "records": records, "outputs": outputs}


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
    for flag, path in [("--work", work)] + [("--path", p) for p in paths]:
        if not os.path.exists(path):
            raise Refused(f"{flag} {path}: no such file or folder")
    scan_roots(trees)
    needles = leak_needles(work, paths)
    problems, scanned = [], 0
    for tree in trees:
        name = os.path.basename(os.path.normpath(tree))
        for base, files in scan_files(tree):
            for file in files:
                path = os.path.join(base, file)
                if file in (RECORD, CACHE) or os.path.islink(path) and path != tree or not os.path.isfile(path):
                    continue
                scanned += 1
                label = holds(path, needles) if needles else None
                if label:
                    rel = os.path.relpath(path, tree).replace(os.sep, "/")
                    problems.append(f"{name}/{rel}: holds {label}'s path" if rel != "." else
                                    f"{name}: holds {label}'s path")
    if not scanned:
        raise Refused("no files to scan in " + ", ".join(trees))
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
    p.add_argument("--work", required=True, help="the derived-data folder whose step records are compared")
    p.add_argument("--marker-only", action="store_true",
                   help=f"check only for {MARK} folders, without a record inventory to compare against")
    p.add_argument("trees", nargs="+", metavar="TREE", help="a folder or a single file to check")
    p = sub.add_parser("leaks")
    p.add_argument("--work", required=True)
    p.add_argument("--path", action="append", default=[], help="another private folder, such as the game folder")
    p.add_argument("trees", nargs="+", metavar="TREE", help="a folder or a single file to scan")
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
            problems, stats = guard(args.work, args.trees, args.marker_only)
            for line in problems:
                print(f"DERIVED {line}")
            against = (f"for {MARK} folders only, --marker-only" if args.marker_only else
                       f"against {stats['outputs']} outputs from {stats['records']} step records")
            print(f"derive guard: {'FAIL' if problems else 'PASS'} ({len(problems)} derived files; "
                  f"{stats['checked']} files checked {against})")
            return 1 if problems else 0
        roles = pairs(args.input, args.input_map, "role")
        if not args.inputs and not roles:
            raise Refused("give --inputs DIR, --input ROLE=PATH or --input-map FILE")
        repo = args.repo or os.path.dirname(os.path.abspath(args.steps))
        os.makedirs(args.work, exist_ok=True)
        ctx = Context(args.work, repo, args.inputs, roles, pairs(args.tool, args.tool_map, "tool"), args.rehash)
        if args.action != "plan":
            check_overlap(ctx)
        try:
            for step in load(args.steps):    # finish any publish a crash interrupted, before anything reads WORK/ID
                if recover(args.work, step["id"]) == "restored":
                    print(f"restored {step['id']:16} the last good result from an interrupted publish")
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
            for step, state, _ in rows:           # every folder a step will replace is the runner's own, first
                if state == "run":
                    claim(step, ctx)
            for step, state, reason in rows:
                if state == "ok" and reason == ADOPTED_NAMES:
                    record_names(step, ctx)
                    print(f"named    {step['id']:16} input names recorded for the adopted step; not rerun")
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
