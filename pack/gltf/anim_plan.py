#!/usr/bin/env python3
"""Animation bake plan: choose one bake rate for a GLB's animations before Godot imports it.

    python3 pack/gltf/anim_plan.py SCENE.glb [--out PLAN.json] [--godot GODOT | --engine VERSION]
                                   [--anim-plan default|strict]

Godot's glTF import samples every animation on one regular grid from time 0 (GLTFDocument.generate_scene's bake rate,
30 Hz by default), so a key between two grid points is lost while the duration stays right. plan() reads the GLB's
own animation sampler inputs and picks the smallest rate whose grid holds every key time, within 1e-5 s or, where
float32 key times are coarser (from 64 s on), within two float32 steps at that time; a time where float32 cannot place a
grid point within a quarter step is on no grid. Candidates are 30, 60 and 120 Hz plus each animation's integral
extras.spindle_fps hint up to 120 (any other hint, such as a fraction or an oversized number, is ignored; of more than 8
distinct hints the 8 smallest count and the plan's reasons name the rest); a hint only adds a candidate, the key times
decide, so 25 and 50 fps clips plan only with their hint. That is policy linear-grid-v1. A scene without animation
channels gets bake rate 0 (the importer's current path) under the same policy.

The planner handles LINEAR translation, rotation and scale channels on float inputs inside the GLB's own chunk.
Anything else is a case the planner cannot settle: STEP, CUBICSPLINE, morph weights, a channel without a target
node such as KHR_animation_pointer, sparse, normalized-integer or external inputs, a file past one of the resource
limits, LINEAR keys that no candidate's grid holds, and malformed data (key times that are not finite,
non-negative and strictly increasing, an accessor, view or buffer out of bounds or of the wrong type, a container
or JSON chunk the planner cannot read). Sizes are bounded before anything is read: each sampler input is read and
scanned once however many channels share it, and a candidate's baked keys are counted before its scan.
- The default mode never refuses a file: the plan falls back to policy engine-default with bake rate 0, the
  engine's own call and today's behaviour, and lists the reasons (each unsupported track, the clip, target, time and
  distance of the first key off the 120 Hz grid, or what is malformed). Whatever Godot did with the file before, it
  still does.
- Strict mode (--anim-plan strict, for a port whose own animation tests pass) refuses the plan with the first
  reason.

The plan (schema loom.animation-plan/1) records the GLB's SHA-256, the policy, the rate, the import flags, the
key-time tolerance, the reasons and the Godot version (MAJOR.MINOR[.PATCH]) it is for. For a planned rate that is
the version the Godot that loads the GLB reports: import_scene, launch_scene and scene_check read `GODOT --version`
after planning, and only then (plan_for), in a process group stopped on a timeout, SIGINT, SIGTERM or SIGHUP. When it
cannot be read, the default mode falls back to engine-default with that reason and strict mode refuses. Other plans
name Loom's pin. This command line takes --godot GODOT (read the same way) or --engine VERSION, else Loom's pin.
port_kit's viewer accepts a linear-grid-v1 plan only for those bytes, that version (viewer.plan_rate; a missing patch
reads as 0) and this tolerance, and an engine-default plan for those bytes on any version, since the engine's own call
needs no particular one. Prints one line, ANIMATION PLAN PASS ... or ANIMATION PLAN FAIL: reason. Exit 0 pass, 1
refused, 2 usage. Standard library only.
"""
import argparse
import hashlib
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PINS = HERE.parent.parent/"localbuild"/"toolchain"/"pins.json"

SCHEMA = "loom.animation-plan/1"
POLICY = "linear-grid-v1"
FALLBACK = "engine-default"
MODES = ("default", "strict")
BASE_RATES = (30, 60, 120)
MAX_HZ = 120
TIME_TOLERANCE = 1e-5           # seconds a key time may sit from its grid point
TIME_ULPS = 2                   # or this many float32 steps at the key's time, when wider (from 64 s on)
CHANNEL_PATHS = {"translation": "VEC3", "rotation": "VEC4", "scale": "VEC3"}
COMPONENTS = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}
FLOAT = 5126
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:\.(0|[1-9][0-9]{0,5}))?")
# What `godot --version` prints: the version, then the status and build (4.7.2.stable.official.<hash>, 4.8.rc1.<...>).
GODOT_VERSION = re.compile(VERSION.pattern + r"(?:\.[A-Za-z][0-9A-Za-z_.-]*)?")
# Resource limits, checked before reading or allocating.
MAX_JSON = 64 << 20
MAX_ANIMATIONS = 4096
MAX_CHANNELS = 1 << 16
MAX_TIMES = 4_000_000            # source key times across all referenced inputs
MAX_BAKED_KEYS = 20_000_000      # keys Godot would bake at the chosen rate, across all channels
MAX_HINTS = 8                    # distinct rate hints, so at most 11 candidates each scan at most MAX_TIMES times
MAX_REASONS = 16                 # reasons listed in a fallback plan; the rest are counted


class Unsupported(ValueError):
    """A case the planner cannot settle: the default mode falls back to the engine's own call, strict refuses."""

    def __init__(self, reasons):
        self.reasons = list(reasons)
        more = len(self.reasons) - 1
        super().__init__("animation plan: " + self.reasons[0] + (" (and %d more)" % more if more else ""))


def check(condition, message):
    if not condition:
        raise ValueError("animation plan: " + message)


def engine_version(text):
    """(major, minor, patch) of a version MAJOR.MINOR[.PATCH], a missing patch read as 0; ValueError otherwise."""
    found = VERSION.fullmatch(text) if isinstance(text, str) else None
    check(found is not None, "malformed engine version %r (expected MAJOR.MINOR[.PATCH])" % (text,))
    return tuple(int(part or 0) for part in found.groups())


def pinned_engine():
    """The Godot version Loom pins (localbuild/toolchain/pins.json)."""
    return json.loads(PINS.read_text())["godot_version"]


class Held:
    """While a child exists, SIGINT, SIGTERM and SIGHUP to this script are only noted; on leaving, the child being gone,
    the first one is raised again with its own handler back in place. Entered before the child starts, so there is no
    moment at which a signal could leave it running. A signal the caller ignores stays ignored."""

    def __enter__(self):
        self.got, self.old = None, {}
        if threading.current_thread() is threading.main_thread():     # only it may set handlers, and only it gets them
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                sig = getattr(signal, name, None)
                if sig is not None and signal.getsignal(sig) not in (None, signal.SIG_IGN):
                    self.old[sig] = signal.signal(sig, self.note)
        return self

    def note(self, signum, frame):
        if self.got is None:
            self.got = signum

    def __exit__(self, kind, error, trace):
        for sig, handler in self.old.items():
            signal.signal(sig, handler)
        if self.got is not None:
            signal.raise_signal(self.got)


def wait_output(process, timeout, held):
    """communicate(), or None once the time limit has passed or a signal was noted."""
    end = time.monotonic() + timeout
    while held.got is None:
        left = end - time.monotonic()
        try:
            return process.communicate(timeout=max(0.0, min(0.2, left)))
        except subprocess.TimeoutExpired:
            if left <= 0.2:
                break
    return None


def stop_group(process):
    """End a process started in its own group, and everything it started: on POSIX the group (its PGID is the
    process's PID) gets SIGTERM, up to 2 s to exit, then SIGKILL. Called inside Held, so a second Ctrl-C cannot cut
    that short. On Windows, where the group comes from CREATE_NEW_PROCESS_GROUP, Popen.kill() ends the process only; a
    child it started can outlive it."""
    if os.name == "nt":
        process.kill()
    else:
        for sent in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sent)
            except ProcessLookupError:
                break                       # the whole group has ended
            if sent == signal.SIGTERM:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
    process.stdout.close()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass                                # in uninterruptible sleep: SIGKILL is sent, nothing more can be done


def godot_version(godot, timeout=60):
    """The MAJOR.MINOR[.PATCH] the Godot binary `godot` reports (4.7.2.stable.official.<hash> gives 4.7.2, 4.8.stable...
    gives 4.8): the engine a plan is for when that binary loads the GLB. Run as an argument list in a new process
    group (start_new_session on POSIX, CREATE_NEW_PROCESS_GROUP on Windows) with a timeout; past it, and on any
    exception while waiting, the group is stopped (stop_group), so a wrapper's own children and a child holding its
    output end too. A Ctrl-C in the terminal does not reach that group: on SIGINT, SIGTERM or SIGHUP to this script it
    is stopped here, and the signal is raised again. ValueError when it cannot run, fails, times out or prints no
    single version line."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    with Held() as held:
        try:
            process = subprocess.Popen([str(godot), "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, errors="replace", **group)
        except OSError as error:
            raise ValueError("animation plan: could not read the Godot version (%s)" % type(error).__name__) from None
        done = None
        try:
            done = wait_output(process, timeout, held)
        finally:
            if done is None:
                stop_group(process)
    if done is None:
        raise ValueError("animation plan: could not read the Godot version (%s)"
                         % ("TimeoutExpired" if held.got is None else signal.Signals(held.got).name))
    output = done[0]
    found = [m for m in (GODOT_VERSION.fullmatch(line.strip()) for line in output.splitlines()) if m]
    check(process.returncode == 0 and len(found) == 1, "could not read the Godot version (exit %d, %d version lines)"
          % (process.returncode, len(found)))
    return ".".join(part for part in found[0].groups() if part is not None)


def chunks(blob):
    """The GLB's JSON document and its binary chunk (b"" when there is none)."""
    check(len(blob) >= 20, "expected a GLB")
    magic, version, total, length, kind = struct.unpack_from("<4sIII4s", blob)
    check((magic, version, kind) == (b"glTF", 2, b"JSON") and total == len(blob), "expected a GLB 2.0 container")
    check(20 + length <= total, "JSON chunk out of bounds")
    if length > MAX_JSON:
        raise Unsupported(["JSON chunk larger than the planner's limit of %d bytes" % MAX_JSON])

    def refuse(name):
        raise ValueError("animation plan: non-finite JSON number " + name)

    try:
        # Integers longer than 20 digits (past any count or index) read as floats: a huge one is no conversion error.
        doc = json.loads(blob[20:20+length], parse_constant=refuse,
                         parse_int=lambda text: int(text) if len(text) <= 20 else float(text))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("animation plan: invalid JSON chunk") from None
    check(isinstance(doc, dict), "expected a glTF object")
    binary = b""
    at = 20 + length
    if at < total:
        check(at % 4 == 0 and at + 8 <= total, "BIN chunk out of bounds")
        size, kind = struct.unpack_from("<I4s", blob, at)
        check(kind == b"BIN\0" and at + 8 + size <= total, "BIN chunk out of bounds")
        binary = memoryview(blob)[at+8:at+8+size]
    return doc, binary


def records(doc, key):
    rows = doc.get(key, [])
    check(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), "invalid " + key)
    return rows


def index(value, rows, what):
    check(type(value) is int and 0 <= value < len(rows), "invalid " + what + " index")
    return value


def natural(value, what):
    check(type(value) is int and value >= 0, "invalid " + what)
    return value


def encoding(doc, number):
    """Why accessor `number` is an input the planner does not read (sparse, not plain float, outside the GLB's own
    chunk), or None."""
    accessors = records(doc, "accessors")
    accessor = accessors[index(number, accessors, "accessor")]
    if "sparse" in accessor:
        return "unsupported sparse accessor %d" % number
    if accessor.get("componentType") != FLOAT or accessor.get("normalized", False):
        return "unsupported accessor %d component type (float only)" % number
    views = records(doc, "bufferViews")
    view = views[index(accessor.get("bufferView"), views, "buffer view")]
    buffers = records(doc, "buffers")
    buffer = buffers[index(view.get("buffer"), buffers, "buffer")]
    if view["buffer"] != 0 or "uri" in buffer:
        return "unsupported external buffer (expected the GLB's own chunk)"
    return None


def span(doc, binary, number, kind):
    """(view memory, first byte, stride, count) of float accessor `number` of glTF type `kind`, all in bounds."""
    accessor = records(doc, "accessors")[number]
    check(accessor.get("type") == kind, "accessor %d: expected %s" % (number, kind))
    count = natural(accessor.get("count"), "accessor count")
    check(count > 0, "accessor %d is empty" % number)
    view = records(doc, "bufferViews")[accessor["bufferView"]]
    buffer = records(doc, "buffers")[0]
    check(natural(buffer.get("byteLength"), "buffer length") <= len(binary), "buffer longer than the BIN chunk")
    start = natural(view.get("byteOffset", 0), "view offset")
    length = natural(view.get("byteLength"), "view length")
    check(start + length <= buffer["byteLength"], "view outside its buffer")
    size = 4 * COMPONENTS[kind]
    stride = view.get("byteStride", size)
    check(type(stride) is int and size <= stride <= 252 and stride % 4 == 0, "invalid byte stride")
    offset = natural(accessor.get("byteOffset", 0), "accessor offset")
    check(offset % 4 == 0 and (start + offset) % 4 == 0, "misaligned accessor")
    check(offset + stride * (count - 1) + size <= length, "accessor %d outside its view" % number)
    return binary, start + offset, stride, count


def key_times(doc, binary, number):
    memory, first, stride, count = span(doc, binary, number, "SCALAR")
    times = [struct.unpack_from("<f", memory, first + i * stride)[0] for i in range(count)]
    for i, t in enumerate(times):
        check(math.isfinite(t) and t >= 0, "accessor %d key %d: time must be finite and non-negative" % (number, i))
        check(i == 0 or t > times[i-1], "accessor %d key %d: times must increase strictly" % (number, i))
    return times


def hint(animation):
    """The animation's integral extras.spindle_fps in 1..MAX_HZ, or None for anything else (a fraction, a non-finite
    or oversized number, another type). Only a candidate, never trusted."""
    extras = animation.get("extras")
    fps = extras.get("spindle_fps") if isinstance(extras, dict) else None
    if type(fps) is int and 1 <= fps <= MAX_HZ:
        return fps
    if type(fps) is float and math.isfinite(fps) and fps.is_integer() and 1 <= fps <= MAX_HZ:
        return int(fps)
    return None


def support(doc, sampler, target, path, name):
    """Why a channel is outside what the planner reads, or None."""
    if path not in CHANNEL_PATHS:
        return "unsupported channel path %r in %r (translation, rotation and scale only)" % (path, name)
    if "node" not in target:
        return "unsupported %s channel in %r without a target node" % (path, name)
    interpolation = sampler.get("interpolation", "LINEAR")
    if interpolation != "LINEAR":
        return "unsupported %s interpolation in %r (LINEAR only)" % (interpolation, name)
    accessors = records(doc, "accessors")
    for number in (sampler.get("input"), sampler.get("output")):
        why = encoding(doc, index(number, accessors, "accessor"))
        if why:
            return why + " in %r" % name
    return None


def channels(doc, binary):
    """[(animation index, name, target label, key times)] for every supported channel, the rate hints, the number of
    animations, and the reasons for every unsupported channel."""
    animations = records(doc, "animations")
    if len(animations) > MAX_ANIMATIONS:
        raise Unsupported(["more than %d animations" % MAX_ANIMATIONS])
    nodes = records(doc, "nodes")
    accessors = records(doc, "accessors")
    found, hints, inputs, reasons, seen, total = [], set(), {}, [], 0, 0
    for a, animation in enumerate(animations):
        name = animation.get("name")
        name = name if isinstance(name, str) and name else "animation %d" % a
        samplers = records(animation, "samplers")
        rows = records(animation, "channels")
        seen += len(rows)
        if seen > MAX_CHANNELS:
            raise Unsupported(["more than %d animation channels" % MAX_CHANNELS])
        if hint(animation) is not None:
            hints.add(hint(animation))           # at most MAX_HZ values; pruned to MAX_HINTS in bounded_hints()
        for c, channel in enumerate(rows):
            sampler = samplers[index(channel.get("sampler"), samplers, "sampler")]
            target = channel.get("target")
            check(isinstance(target, dict), "%s channel %d: invalid target" % (name, c))
            path = target.get("path")
            why = support(doc, sampler, target, path, name)
            if why:
                reasons.append(why)
                continue
            node = nodes[index(target["node"], nodes, "node")]
            number = sampler["input"]
            if number not in inputs:
                total += natural(accessors[number].get("count"), "accessor count")
                if total > MAX_TIMES:
                    raise Unsupported(["more than %d key times" % MAX_TIMES])
                inputs[number] = key_times(doc, binary, number)
            *_, values = span(doc, binary, sampler["output"], CHANNEL_PATHS[path])
            check(values == len(inputs[number]), "%s channel %d: output and input counts differ" % (name, c))
            label = node.get("name") if isinstance(node.get("name"), str) and node["name"] else "node %d" % target["node"]
            found.append((a, name, "%s %s" % (label, path), inputs[number]))
    return found, hints, len(animations), reasons


def tolerance(t):
    """How far key time t may sit from a grid point: TIME_TOLERANCE, or TIME_ULPS float32 steps at t when wider. A
    float32 step is float64's (math.ulp) times 2**29, float32 keeping 29 fewer mantissa bits."""
    return max(TIME_TOLERANCE, TIME_ULPS * math.ulp(t) * 2 ** 29)


def off_grid(times, hz):
    """(time, distance, tolerance) of the first time farther than its tolerance from the hz grid, or None. A time
    whose tolerance reaches a quarter of the grid step is off the grid: float32 cannot tell its grid point there."""
    step = 1 / hz
    for t in times:
        distance = abs(t - round(t * hz) / hz)
        allowed = tolerance(t)
        if distance > allowed or 4 * allowed >= step:
            return t, distance, allowed
    return None


def baked_keys(lengths, counts, hz):
    """Keys Godot bakes at hz: per channel, one per grid step over its animation's length (lengths and channel counts
    per animation)."""
    return sum(counts[a] * (math.floor(lengths[a] * hz + TIME_TOLERANCE) + 1) for a in lengths)


def bounded_hints(hints):
    """The hints that become candidates: the base rates among them and the MAX_HINTS smallest others, and a note naming
    the ignored rest (or None)."""
    extra = sorted(hints - set(BASE_RATES))
    kept, ignored = extra[:MAX_HINTS], extra[MAX_HINTS:]
    note = None
    if ignored:
        note = "ignored %d spindle_fps hint%s past the limit of %d distinct ones: %s Hz" % (
            len(ignored), "" if len(ignored) == 1 else "s", MAX_HINTS, ", ".join(map(str, ignored)))
    return (hints & set(BASE_RATES)) | set(kept), note


def choose(found, hints):
    """(rate, candidates, baked keys): the smallest candidate rate whose grid holds every key. Each sampler input is
    scanned once per candidate however many channels share it, and a candidate's baked keys are counted before its
    scan: past MAX_BAKED_KEYS the search ends (a larger rate bakes more). Unsupported then, or naming the first key
    off the cap's grid when no candidate fits."""
    candidates = sorted(set(BASE_RATES) | hints)
    lengths, counts, inputs = {}, {}, {}
    for a, name, target, times in found:
        lengths[a] = max(lengths.get(a, 0.0), times[-1])
        counts[a] = counts.get(a, 0) + 1
        inputs.setdefault(id(times), (name, target, times))       # channels sharing an input share its times list
    for hz in candidates:
        baked = baked_keys(lengths, counts, hz)
        if baked > MAX_BAKED_KEYS:
            raise Unsupported(["%d baked keys at %d Hz exceed the limit of %d" % (baked, hz, MAX_BAKED_KEYS)])
        if all(off_grid(times, hz) is None for _, _, times in inputs.values()):
            return hz, candidates, baked
    for name, target, times in inputs.values():
        miss = off_grid(times, MAX_HZ)
        if miss:
            raise Unsupported(["no bake rate up to %d Hz holds every key (candidates %s): animation %r, %s, first key "
                               "off the %d Hz grid at t=%.6g s (%.3g s away; tolerance %.3g s)"
                               % (MAX_HZ, ", ".join(map(str, candidates)), name, target, MAX_HZ, *miss)])
    raise AssertionError("unreachable: the cap is a candidate")


# What malformed data can raise while it is read; every case the checks name is a ValueError, the rest is a guard.
UNREADABLE = (ValueError, KeyError, TypeError, IndexError, OverflowError, struct.error)


def plan(blob, engine, mode="default"):
    """The animation plan for a GLB's bytes. In strict mode, ValueError when the planner cannot settle the file
    (unsupported, past a limit, no fitting rate or malformed); the default mode then falls back to engine-default
    with the reasons. Both modes refuse an unknown mode or a malformed engine version (caller errors)."""
    check(mode in MODES, "unknown mode %r (default or strict)" % (mode,))
    engine_version(engine)
    record = {"schema": SCHEMA, "glb_sha256": hashlib.sha256(blob).hexdigest(), "policy": POLICY, "bake_hz": 0,
              "max_hz": MAX_HZ, "candidates": [], "trim": False, "remove_immutable_tracks": True,
              "time_tolerance_s": TIME_TOLERANCE, "time_tolerance_ulps": TIME_ULPS, "engine": engine, "animations": 0,
              "channels": 0, "source_keys": 0, "baked_keys": 0, "reasons": []}
    notes = []
    try:
        doc, binary = chunks(blob)
        found, hints, record["animations"], reasons = channels(doc, binary)
        hints, note = bounded_hints(hints)
        notes = [note] if note else []
        if reasons:
            raise Unsupported(reasons)
        if found:
            rate, candidates, baked = choose(found, hints)
            record.update(bake_hz=rate, candidates=candidates, baked_keys=baked, reasons=notes)
        record.update(channels=len(found), source_keys=sum(len(times) for *_, times in found))
    except UNREADABLE as why:
        if isinstance(why, Unsupported):
            reasons = why.reasons
        elif type(why) is ValueError:
            reasons = [str(why).removeprefix("animation plan: ")]
        else:
            reasons = ["unreadable animation data (%s)" % type(why).__name__]
        if mode == "strict":
            if isinstance(why, ValueError):
                raise
            raise ValueError("animation plan: " + reasons[0]) from None
        fall_back(record, reasons + notes)
    return record


def fall_back(record, reasons):
    """Turn a plan into the engine's own call (engine-default, rate 0), listing at most MAX_REASONS reasons and a
    count of the rest."""
    listed = reasons[:MAX_REASONS]
    if len(reasons) > MAX_REASONS:
        listed.append("and %d more" % (len(reasons) - MAX_REASONS))
    record.update(policy=FALLBACK, bake_hz=0, candidates=[], channels=0, source_keys=0, baked_keys=0, reasons=listed)


def recorded(record):
    """Whether a plan is stored and passed to the viewer: an animated scene, or a fallback. A static scene's is not, so
    its import and receipts stay as they were."""
    return record["policy"] != POLICY or record["bake_hz"] > 0


def plan_for(blob, godot, mode="default"):
    """plan() for the Godot binary that will load the GLB. The rate does not depend on the engine, so the file is
    planned first (a strict refusal runs no Godot), and only a planned rate (linear-grid-v1, above 0) then names the
    version that binary reports. An engine-default plan holds on any engine and a static scene's goes nowhere, so
    neither runs Godot; both name Loom's pin. When the version cannot be read, the default mode falls back to
    engine-default with that reason and strict mode refuses."""
    record = plan(blob, pinned_engine(), mode)
    if record["policy"] == POLICY and record["bake_hz"] > 0:
        try:
            record["engine"] = godot_version(godot)
        except ValueError as why:
            if mode == "strict":
                raise
            fall_back(record, [str(why).removeprefix("animation plan: ")] + record["reasons"])
    return record


def encode(record):
    return (json.dumps(record, sort_keys=True, indent=1, allow_nan=False) + "\n").encode()


def summary(record):
    line = "policy=%s bake_hz=%d animations=%d channels=%d source_keys=%d baked_keys=%d engine=%s sha256=%s" % (
        record["policy"], record["bake_hz"], record["animations"], record["channels"], record["source_keys"],
        record["baked_keys"], record["engine"], record["glb_sha256"])
    if record["reasons"]:
        line += " reasons=%d first: %s" % (len(record["reasons"]), record["reasons"][0])
    return line


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scene", type=Path, help="a GLB")
    ap.add_argument("--out", type=Path, help="write the plan here")
    engines = ap.add_mutually_exclusive_group()
    engines.add_argument("--godot", help="plan for the version this Godot binary reports")
    engines.add_argument("--engine", help="the Godot version the plan is for (default: Loom's pinned Godot)")
    ap.add_argument("--anim-plan", choices=MODES, default="default",
                    help="default: fall back to the engine's own rate when the planner cannot settle the file; "
                         "strict: refuse it")
    args = ap.parse_args(argv)
    try:
        blob = args.scene.read_bytes()
        if args.godot:          # planned first; the version is read only for a planned rate (plan_for)
            record = plan_for(blob, args.godot, args.anim_plan)
        else:
            record = plan(blob, args.engine or pinned_engine(), args.anim_plan)
        if args.out:
            args.out.write_bytes(encode(record))
    except (ValueError, OSError) as error:
        print("ANIMATION PLAN FAIL: " + (str(error) if isinstance(error, ValueError) else type(error).__name__))
        return 1
    print("ANIMATION PLAN PASS " + summary(record))
    return 0


if __name__ == "__main__":
    sys.exit(main())
