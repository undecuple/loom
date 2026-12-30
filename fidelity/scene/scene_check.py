#!/usr/bin/env python3
"""Scene check: load a player-made GLB twice at a reference camera and keep a receipt only when both loads agree.

    python3 fidelity/scene/scene_check.py --title TITLE.json [SCENE.glb REFERENCE.json] [--local FOLDER]
                                          [--render | --view] [--out FOLDER] [--godot GODOT]
                                          [--anim-plan default|strict]

TITLE.json names the port: {"id": ..., "profile": ..., "program_sha256": <the verified executable's SHA-256>}.
REFERENCE.json records one matched reference view (see README.md): the title, profile and program it came from, the
scene's SHA-256, the save and input records beside it (REFERENCE.save, REFERENCE.input, checked by SHA-256), the
time window, and the camera {eye, target, fov} in Godot Y-up metres and vertical degrees.

The GLB must be self-contained. scene_probe.gd loads it through port_kit's viewer at the reference camera (headless,
or with --render a 1280x720 Forward+ frame on a display, which must change when the meshes are hidden), reports the
meshes, those inside the camera's frustum, a geometry hash and the camera. Two loads must agree exactly (frames too),
and the camera must match the reference. The receipt (canonical JSON, plus the frame with --render) is stored under
OUT/<sha256>.json; --view then opens the viewer at that camera. With no scene and reference, one reference is picked
up from FOLDER (default local/): view.json or references/*.json, and the GLB with the matching SHA-256 from FOLDER,
references/, imports/ or export/. Exit 2 with the reason when anything is refused. No scene data leaves the machine.
Origin: rc-godot tools/scene_check.py and tests/scene_probe.gd (tooling 015750d), under MIT. The title record became
an argument, the probe runs in a temporary project holding port_kit, and the render uses Forward+.
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import struct

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO/"pack"/"store"))
sys.path.insert(0, str(REPO/"pack"/"gltf"))
from store import atomic, canonical, digest  # noqa: E402
import anim_plan  # noqa: E402

SIZE = (1280, 720)


def require(ok, field):
    if not ok:
        raise ValueError(field)


def check_glb(blob):
    require(len(blob) >= 20, "GLB header")
    magic, version, size, length, tag = struct.unpack_from("<4sIII4s", blob)
    require((magic, version, size, tag) == (b"glTF", 2, len(blob), b"JSON")
            and 20+length <= size, "GLB container")
    doc = json.loads(blob[20:20+length])
    require(isinstance(doc, dict), "GLB document")
    for kind in ("buffers", "images"):
        require(isinstance(doc.get(kind, []), list), "GLB resource list")
        for record in doc.get(kind, []):
            require(isinstance(record, dict) and "uri" not in record, "expected embedded GLB data")


def load_title(path):
    title = json.loads(Path(path).read_text())
    require(isinstance(title, dict) and all(isinstance(title.get(k), str) and title[k]
                                            for k in ("id", "profile", "program_sha256")), "title record")
    return title


def validate(ref, title, source):
    require(isinstance(ref, dict), "reference")
    for key, value in (("title", title["id"]), ("profile", title["profile"]),
                       ("scene_sha256", source), ("program_sha256", title["program_sha256"])):
        require(value and ref.get(key) == value, key)
    for key in ("save_sha256", "input_sha256"):
        value = ref.get(key)
        require(isinstance(value, str) and len(value) == 64
                and all(c in "0123456789abcdef" for c in value), key)
    require(isinstance(ref.get("level"), str) and ref["level"].strip(), "level")
    for key in ("start_us", "end_us"):
        require(type(ref.get(key)) is int and ref[key] >= 0, key)
    require(ref["start_us"] < ref["end_us"], "time window")
    pose = ref.get("camera")
    require(isinstance(pose, dict), "camera")
    for key in ("eye", "target"):
        vector = pose.get(key)
        require(isinstance(vector, list) and len(vector) == 3 and
                all(type(n) in (int,float) and math.isfinite(n) for n in vector), key)
    require(type(pose.get("fov")) in (int,float) and 1 <= pose["fov"] <= 179, "fov")
    delta = [b-a for a,b in zip(pose["eye"], pose["target"])]
    length = math.hypot(*delta)
    require(math.isfinite(length) and length > 0, "camera direction")
    return [n/length for n in delta]


def animation(blob, godot="godot", mode="default"):
    """The scene's animation plan (pack/gltf/anim_plan.py) for the version GODOT reports; ValueError when refused."""
    return anim_plan.plan_for(blob, godot, mode)


def snapshot(folder, blob, pose, plan=None):
    """The viewer's arguments after --: the scene, its pose and, for an animated scene, its plan (written here)."""
    scene, camera = folder/"scene.glb", folder/"pose.json"
    scene.write_bytes(blob)
    camera.write_bytes(canonical(pose))
    args = ["--", str(scene), "--pose", str(camera)]
    if plan is not None and anim_plan.recorded(plan):
        (folder/"plan.json").write_bytes(anim_plan.encode(plan))
        args += ["--plan", str(folder/"plan.json")]
    return args


def project(folder, name):
    """A throwaway Godot project: port_kit, the probe, the title's name and a 1280x720 window."""
    (folder/"addons").mkdir(parents=True)
    shutil.copytree(REPO/"addons"/"port_kit", folder/"addons"/"port_kit")
    shutil.copyfile(HERE/"scene_probe.gd", folder/"scene_probe.gd")
    (folder/"project.godot").write_text(
        "config_version=5\n\n[application]\n\nconfig/name=%s\n\n[display]\n\n"
        "window/size/viewport_width=%d\nwindow/size/viewport_height=%d\n" % (json.dumps(name), *SIZE))
    return folder


def view(blob, pose, name, godot="godot", plan=None):
    with tempfile.TemporaryDirectory() as tmp:
        args = snapshot(Path(tmp), blob, pose, plan)
        root = project(Path(tmp)/"project", name)
        result = subprocess.run([godot, "--path", str(root), "res://addons/port_kit/viewer/viewer.tscn", *args])
        require(result.returncode == 0, "viewer failed")


def probe(blob, pose, render, name="scene-check", godot="godot", plan=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        args = snapshot(root, blob, pose, plan)
        folder = project(root/"project", name)
        env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp, XDG_CACHE_HOME=tmp,
                   XDG_CONFIG_HOME=tmp, SCENE_CHECK_DIR=tmp,
                   SCENE_CHECK_RENDER="yes" if render else "no")
        flags = (["--display-driver", "x11", "--rendering-driver", "vulkan", "--rendering-method", "forward_plus"]
                 if render else ["--headless"])
        command = [godot, *flags, "--audio-driver", "Dummy", "--fixed-fps", "60", "--path", str(folder),
                   "--script", "res://scene_probe.gd", *args]
        result = subprocess.run(command, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=120)
        require("No mesh contribution to frame" not in result.stdout.splitlines(), "empty mesh frame")
        require(result.returncode == 0 and "Scene probe complete" in result.stdout.splitlines()
                and not any(x in result.stdout for x in ("ERROR:", "leaked at exit")), "Godot scene import")
        return json.loads((root/"result.json").read_text()), (root/"frame.png").read_bytes() if render else None


def pickup(local):
    """Resolve one trusted reference and its embedded scene, without a recursive search."""
    folders = [local, local/"references", local/"imports", local/"export"]
    require(all(not path.is_symlink() for path in folders), "unsafe pickup directory")
    refs = [local/"view.json", *(local/"references").glob("*.json")]
    refs = [p for p in refs if p.is_file() and not p.is_symlink()]
    require(len(refs) == 1, "expected one local/view.json or local/references/*.json")
    ref = json.loads(refs[0].read_text())
    wanted = ref.get("scene_sha256") if isinstance(ref, dict) else None
    require(isinstance(wanted, str) and len(wanted) == 64 and
            all(c in "0123456789abcdef" for c in wanted), "scene_sha256")
    for folder in folders:
        for path in sorted(folder.glob("*.glb")):
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == wanted:
                    return path, refs[0]
    raise ValueError("no local GLB matches scene_sha256")


def compare(scene, reference, title, render=False, *, interactive=False, godot="godot", mode="default"):
    blob = scene.read_bytes()
    check_glb(blob)
    plan = animation(blob, godot, mode)
    ref = json.loads(reference.read_text())
    direction = validate(ref, title, digest(blob))
    for name in ("input", "save"):
        path = reference.with_suffix("."+name)
        require(path.is_file() and not path.is_symlink(), "missing "+name+" evidence")
        with path.open("rb") as f:
            require(hashlib.file_digest(f, "sha256").hexdigest() == ref[name+"_sha256"],
                    name+" digest mismatch")
    first, frame = probe(blob, ref["camera"], render, title["id"], godot, plan)
    second, second_frame = probe(blob, ref["camera"], render, title["id"], godot, plan)
    require(frame == second_frame, "different rendered frames")
    require(first == second, "different import receipts")
    require(first["project"] == title["id"], "project")
    for field, wanted in (("direction", direction), ("eye", ref["camera"]["eye"]),
                          ("fov", [ref["camera"]["fov"]])):
        actual = [first[field]] if field == "fov" else first[field]
        require(len(actual) == len(wanted) and all(abs(x-y) <= 1e-5 for x,y in zip(actual,wanted)), field)
    record = dict(title=title["id"], scene=digest(blob), reference=digest(canonical(ref)), observed=first)
    if anim_plan.recorded(plan):
        # Animated scenes only, so a static scene's receipt is unchanged; engine-default shows a scene loaded at the
        # engine's own rate because the planner could not settle it.
        record["animation"] = dict(policy=plan["policy"], bake_hz=plan["bake_hz"], engine=plan["engine"])
    if frame:
        record["frame"] = digest(frame)
    if interactive:
        view(blob, ref["camera"], title["id"], godot, plan)
    return canonical(record), frame


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("scene", type=Path, nargs="?")
    parser.add_argument("reference", type=Path, nargs="?")
    parser.add_argument("--title", type=Path, required=True, help="the port's title record (id, profile, program_sha256)")
    parser.add_argument("--local", type=Path, default=Path("local"), help="where references are picked up (default local/)")
    parser.add_argument("--out", type=Path, default=Path("local")/"scene-checks", help="where receipts go")
    parser.add_argument("--godot", default=shutil.which("godot") or "godot")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--render", action="store_true", help="also render a 1280x720 Forward+ frame (needs a display)")
    modes.add_argument("--view", action="store_true", help="open the viewer at the reference camera afterwards")
    parser.add_argument("--anim-plan", choices=anim_plan.MODES, default="default",
                        help="strict: refuse a scene whose animation the planner cannot settle")
    args = parser.parse_args(argv)
    try:
        title = load_title(args.title)
        if args.scene is None:
            args.scene, args.reference = pickup(args.local)
        require(args.reference is not None, "supply both scene and reference or neither")
        data, frame = compare(args.scene, args.reference, title, args.render, interactive=args.view, godot=args.godot,
                              mode=args.anim_plan)
        out = args.out
        require(not out.is_symlink() and not out.parent.is_symlink(), "unsafe output")
        if frame:
            atomic(out/(digest(data)+".png"), frame)
        atomic(out/(digest(data)+".json"), data)
        print("Repeated scene import", digest(data))
        return 0
    except (ValueError, OSError, OverflowError, subprocess.TimeoutExpired) as exc:
        shown = type(exc) in (ValueError, anim_plan.Unsupported)
        print("Scene rejected: " + (str(exc) if shown else type(exc).__name__), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
