#!/usr/bin/env python3
"""glTF importer: pack a glTF 2.0 Separate export (.gltf, .bin, PNG/JPEG) into one GLB that Godot has verified.

    python3 pack/gltf/import_scene.py EXPORT.gltf [--out FOLDER] [--godot GODOT] [--anim-plan default|strict]

pack() reads the .gltf, checks every buffer, view and image against the export folder (relative local URIs only: no
schemes, queries, absolute paths, dot-files, links or paths leaving the folder), refuses compressed or WebP exports,
and writes a deterministic GLB: one buffer, views re-based, images embedded once each by content. Per-instance colours
in a node's extras.spindle_instance_colors (RGBA8, in a sidecar file or inline in base64, as Spindle exports them) are
checked against their record and embedded the same way, the reference rewritten to name its view. import_scene() then
loads that GLB in Godot through port_kit's viewer (a temporary project holding a copy of addons/port_kit and
check_import.gd) and keeps it only when Godot reports visible geometry with no errors or leaks. An animated scene
is first given a bake plan by anim_plan.py, for the version GODOT reports, and loaded at the plan's rate. A scene
the planner cannot settle (a track other than LINEAR translation, rotation or scale, keys no bounded rate holds, or
malformed animation data) loads as before, at the engine's own rate, with the plan's policy engine-default and its
reasons; --anim-plan strict refuses it instead. The result is stored as FOLDER/<sha256>.glb, an animated scene's
plan as FOLDER/<sha256>.animation-plan.json; an existing object must match byte for byte. It prints Godot's one-line
report (meshes, surfaces, textured surfaces, triangles, bounds) and the stored path. Standard library only, plus
Godot.
Origin: rc-godot games/rc1/import_scene.py and check_import.gd (integration 015750d), under MIT; the Godot project,
output folder and Godot binary became arguments.
"""
import argparse
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import anim_plan  # noqa: E402
ADDON = HERE.parent.parent/"addons"/"port_kit"
INSTANCE_COLOURS = "spindle_instance_colors"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    check(type(value) is int and value >= 0, "invalid buffer field")
    return value


def dependency(base, uri):
    check(isinstance(uri, str), "missing external URI")
    u = urlsplit(uri)
    path = unquote(u.path, errors="strict")
    check(not (u.scheme or u.netloc or u.query or u.fragment)
          and not any(c in path for c in ("\\", ":", "\0"))
          and all(p == "." or (p and not p.startswith(".")) for p in path.split("/")),
          "expected a relative local URI")
    item = base/path
    check(item.resolve(strict=True).is_relative_to(base) and item.is_file(), "dependency outside export")
    return item


def image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise ValueError("expected a PNG or JPEG texture")


def instance_colours(base, ref):
    """The RGBA8 bytes a node's spindle_instance_colors reference names: a run in a .bin sidecar beside the export
    (file, offset, length) or inline base64 (data), whose length must be four bytes per vertex."""
    check(isinstance(ref, dict), "instance colours: expected a reference object")
    check(ref.get("format") == "RGBA8", "instance colours: expected RGBA8")
    vertices = ref.get("vertices")
    check(type(vertices) is int and vertices > 0, "instance colours: invalid vertex count")
    check(("data" in ref) != ("file" in ref) and "bufferView" not in ref,
          "instance colours: expected either a sidecar file or inline data")
    if "data" in ref:
        try:
            data = base64.b64decode(ref["data"], validate=True)
        except (TypeError, binascii.Error):
            raise ValueError("instance colours: invalid base64") from None
    else:
        name = ref["file"]
        check(isinstance(name, str) and name.lower().endswith(".bin"), "instance colours: expected a .bin sidecar")
        for key in ("offset", "length"):
            check(type(ref.get(key)) is int and ref[key] >= 0, f"instance colours: invalid {key}")
        try:
            item = dependency(base, name)
        except OSError:
            raise ValueError(f"instance colours: missing sidecar {name}") from None
        with item.open("rb") as stream:
            stream.seek(ref["offset"])
            data = stream.read(ref["length"])
        check(len(data) == ref["length"], f"instance colours: sidecar shorter than its reference ({name})")
    check(len(data) == 4 * vertices, "instance colours: length does not match the vertex count")
    return data


def colour_references(doc):
    """(node extras, reference) for every node carrying per-instance colours."""
    for node in doc.get("nodes", []):
        extras = node.get("extras")
        if isinstance(extras, dict) and INSTANCE_COLOURS in extras:
            yield extras, extras[INSTANCE_COLOURS]


def check_glb(blob, base):
    """A GLB's per-instance colours are complete: embedded views of four bytes per vertex, or sidecar and inline
    references that resolve against base (a GLB export keeps its sidecar beside it)."""
    check(len(blob) >= 20 and blob[:4] == b"glTF" and blob[16:20] == b"JSON", "expected a GLB")
    size = struct.unpack_from("<I", blob, 12)[0]
    doc = json.loads(blob[20:20+size])
    check(isinstance(doc, dict) and isinstance(doc.get("nodes", []), list)
          and all(isinstance(row, dict) for row in doc.get("nodes", [])), "invalid glTF records")
    views = doc.get("bufferViews", [])
    for _, ref in colour_references(doc):
        if isinstance(ref, dict) and "bufferView" in ref:
            index, vertices = ref["bufferView"], ref.get("vertices")
            check(ref.get("format") == "RGBA8" and type(vertices) is int and vertices > 0
                  and type(index) is int and 0 <= index < len(views) and isinstance(views[index], dict)
                  and views[index].get("byteLength") == 4 * vertices, "instance colours: invalid embedded view")
        else:
            instance_colours(base, ref)


def pack(source):
    source = source.resolve(strict=True)
    check(source.suffix.lower() == ".gltf", "expected a glTF Separate export")
    doc = json.loads(source.read_bytes())
    check(isinstance(doc, dict), "expected glTF object")
    for key in ("buffers", "bufferViews", "images", "meshes", "nodes"):
        records = doc.get(key, [])
        check(isinstance(records, list) and all(isinstance(row, dict) for row in records),
              "invalid glTF records")
    check(doc["asset"]["version"] == "2.0" and doc.get("meshes"), "expected glTF 2.0 geometry")
    check(not set(doc.get("extensionsUsed", [])) & {
        "EXT_meshopt_compression", "KHR_draco_mesh_compression",
        "KHR_texture_basisu", "EXT_texture_webp"}, "export with compression disabled")
    binary = bytearray()

    def append(data):
        binary.extend(b"\0" * (-len(binary) % 4))
        offset = len(binary)
        binary.extend(data)
        return offset

    spans = []
    for buf in doc["buffers"]:
        item = dependency(source.parent, buf["uri"])
        check(item.suffix.lower() == ".bin", "expected external .bin")
        data = item.read_bytes()
        check(len(data) == number(buf["byteLength"]) > 0, "wrong buffer length")
        spans.append((append(data), len(data)))
    views = doc["bufferViews"]
    for view in views:
        index = number(view["buffer"])
        check(index < len(spans), "unknown buffer")
        base, size = spans[index]
        offset = number(view.get("byteOffset", 0))
        length = number(view["byteLength"])
        check(length and offset + length <= size, "view exceeds source buffer")
        view.update(buffer=0, byteOffset=base + offset)

    embedded = {}
    for image in doc.get("images", []):
        check("bufferView" not in image, "expected external texture")
        item = dependency(source.parent, image.pop("uri"))
        check(item.suffix.lower() in (".png", ".jpg", ".jpeg"), "unsupported image suffix")
        data = item.read_bytes()
        mime = image_type(data)
        check(image.get("mimeType", mime) == mime, "texture type mismatch")
        key = hashlib.sha256(data).digest()
        if key not in embedded:
            embedded[key] = len(views)
            views.append(dict(buffer=0, byteOffset=append(data), byteLength=len(data)))
        image.update(bufferView=embedded[key], mimeType=mime)

    for extras, ref in colour_references(doc):
        data = instance_colours(source.parent, ref)
        key = b"colours" + hashlib.sha256(data).digest()
        if key not in embedded:
            embedded[key] = len(views)
            views.append(dict(buffer=0, byteOffset=append(data), byteLength=len(data)))
        extras[INSTANCE_COLOURS] = {k: v for k, v in ref.items() if k not in ("data", "file", "offset", "length")}
        extras[INSTANCE_COLOURS]["bufferView"] = embedded[key]

    doc["buffers"] = [dict(byteLength=len(binary))]
    meta = json.dumps(doc, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    meta += b" " * (-len(meta) % 4)
    binary.extend(b"\0" * (-len(binary) % 4))
    total = 28 + len(meta) + len(binary)
    check(total < 2**32, "GLB too large")
    return (struct.pack("<4sIII4s", b"glTF", 2, total, len(meta), b"JSON") + meta
            + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


def project(folder):
    """A throwaway Godot project with port_kit and the import check, the way a port installs the addon."""
    (folder/"addons").mkdir(parents=True)
    shutil.copytree(ADDON, folder/"addons"/"port_kit")
    shutil.copyfile(HERE/"check_import.gd", folder/"check_import.gd")
    (folder/"project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="gltf-import"\n')
    return folder


def plan_path(glb):
    """Where an imported GLB's animation plan is stored: beside it, named by the same SHA-256."""
    return glb.with_name(glb.stem + ".animation-plan.json")


# How long the import check waits for Godot to load and verify the scene. A loaded machine can take minutes; only a
# Godot that is still running after this is called hung.
IMPORT_TIMEOUT = 900


def import_scene(source, output, godot="godot", mode="default", timeout=IMPORT_TIMEOUT):
    blob = pack(source)
    plan = anim_plan.plan_for(blob, godot, mode)
    identity = hashlib.sha256(blob).hexdigest()
    check(not output.is_symlink() and not output.parent.is_symlink(), "unsafe output folder")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        path = Path(tmp).resolve()/"model.glb"
        path.write_bytes(blob)
        planned = []
        if anim_plan.recorded(plan):
            planned = ["--plan", str(plan_path(path))]
            plan_path(path).write_bytes(anim_plan.encode(plan))
        root = project(Path(tmp).resolve()/"project")
        env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp, XDG_CACHE_HOME=tmp, XDG_CONFIG_HOME=tmp)
        try:
            result = subprocess.run([godot, "--headless", "--audio-driver", "Dummy", "--path", str(root),
                                     "--script", "res://check_import.gd", "--", str(path), *planned],
                                    env=env, text=True, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ValueError("import check: Godot did not finish checking the scene within %g s (it hung or the "
                             "machine is overloaded); nothing was stored" % timeout) from None
        markers = [s for s in result.stdout.splitlines() if s.startswith("Imported scene ")]
        check(result.returncode == 0 and len(markers) == 1 and "ERROR:" not in result.stdout
              and "leaked at exit" not in result.stdout,
              "Godot rejected the packed scene")
        dest = output/(identity+".glb")
        check(not dest.is_symlink(), "unsafe output file")
        if dest.exists():
            check(dest.read_bytes() == blob, "existing object differs")
        else:
            os.replace(path, dest)
        if planned:
            # The plan is derived from the bytes, the policy and the engine: a newer policy replaces it.
            check(not plan_path(dest).is_symlink(), "unsafe output file")
            os.replace(plan_path(path), plan_path(dest))
    return dest, markers[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("source", help="a glTF Separate export (.gltf next to its .bin and images)")
    ap.add_argument("--out", default="local/imports", help="where verified GLBs are stored (default local/imports)")
    ap.add_argument("--godot", default="godot")
    ap.add_argument("--anim-plan", choices=anim_plan.MODES, default="default",
                    help="strict: refuse a scene whose animation the planner cannot settle (default: load it at the "
                         "engine's own rate and record why)")
    args = ap.parse_args(argv)
    try:
        dest, report = import_scene(Path(args.source), Path(args.out), args.godot, args.anim_plan)
    except (ArithmeticError, KeyError, ValueError, OSError, TypeError, subprocess.TimeoutExpired) as error:
        shown = type(error) in (ValueError, anim_plan.Unsupported)
        print("Import failed: " + (str(error) if shown else type(error).__name__), file=sys.stderr)
        return 1
    print(report)
    print(dest)
    if plan_path(dest).is_file():
        print(plan_path(dest))
        plan = json.loads(plan_path(dest).read_text())
        if plan["policy"] != anim_plan.POLICY:
            print("Animation plan: %s (%s)" % (plan["policy"], plan["reasons"][0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
