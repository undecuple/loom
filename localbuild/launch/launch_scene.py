#!/usr/bin/env python3
"""Open a scene in port_kit's viewer, but only after the player's own files have passed their input check.

    python3 localbuild/launch/launch_scene.py MANIFEST.json GAME_FOLDER SCENE.{glb,gltf} [--probe] [--godot GODOT]
                                              [--anim-plan default|strict]

The pattern every local build follows before showing anything made from the player's game:
1. pack/inputs/check.py checks GAME_FOLDER against the title's manifest (the PARAM.SFO identity first, then names,
   sizes and SHA-256). Any failure stops here with the input report: nothing is loaded.
2. The scene (a glTF Separate export is packed into a GLB first, by pack/gltf) is loaded headless through the viewer
   and must report visible geometry with no errors. Per-instance colours must be complete first: a missing or short
   sidecar refuses the scene (packing embeds them; a GLB's sidecar references are checked in place). An animated
   scene is loaded at the rate pack/gltf/anim_plan.py plans for it on the version GODOT reports; one the planner
   cannot settle loads at the engine's own rate with a note naming why, or with --anim-plan strict is refused.
3. Only then the viewer opens it in a window. --probe stops after step 2 and prints the one-line report.
Exit 0 on success (or the viewer's own exit code), 1 when the inputs or the scene are refused.
Origin: rc-godot launch_scene.py (2234cde), under MIT, with the manifest check in place of
R&C's title.json media check.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO/"pack"/"inputs"))
sys.path.insert(0, str(REPO/"pack"/"gltf"))
import check as inputs  # noqa: E402
import import_scene  # noqa: E402


def launch(manifest, folder, source, probe=False, godot="godot", mode="default"):
    report = inputs.check(inputs.load_manifest(manifest), folder)
    if not report["pass"]:
        print(inputs.text_report(report), file=sys.stderr)
        raise ValueError("the game files did not pass their input check; nothing was loaded")
    suffix = source.suffix.lower()
    if suffix == ".gltf":
        blob = import_scene.pack(source)
    elif suffix == ".glb":
        blob = source.read_bytes()
        import_scene.check_glb(blob, source.resolve().parent)
    else:
        raise ValueError("expected a .glb or .gltf scene")
    plans = import_scene.anim_plan
    plan = plans.plan_for(blob, godot, mode)
    if plan["policy"] != plans.POLICY:
        print("Animation plan: %s (%s)" % (plan["policy"], plan["reasons"][0]), file=sys.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        scene = Path(tmp)/"scene.glb"
        scene.write_bytes(blob)
        planned = []
        if plans.recorded(plan):
            planned = ["--plan", str(Path(tmp)/"plan.json")]
            (Path(tmp)/"plan.json").write_bytes(plans.encode(plan))
        root = import_scene.project(Path(tmp)/"project")
        env = dict(os.environ, XDG_DATA_HOME=tmp, XDG_CACHE_HOME=tmp, XDG_CONFIG_HOME=tmp)
        result = subprocess.run([godot, "--headless", "--audio-driver", "Dummy", "--path", str(root),
                                 "--script", "res://check_import.gd", "--", str(scene), *planned],
                                env=env, capture_output=True, text=True, timeout=120)
        lines = [l for l in result.stdout.splitlines() if l.startswith("Imported scene ")]
        if result.returncode or len(lines) != 1 or "ERROR:" in result.stdout + result.stderr:
            raise ValueError("Godot rejected the scene")
        print(lines[0], flush=True)
        if probe:
            return 0
        return subprocess.run([godot, "--path", str(root), "res://addons/port_kit/viewer/viewer.tscn", "--",
                               str(scene), *planned], env=env).returncode


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest", type=Path, help="the title's input manifest (pack/inputs format)")
    ap.add_argument("folder", type=Path, help="the player's game folder")
    ap.add_argument("source", type=Path, help="a .glb, or a glTF Separate export")
    ap.add_argument("--probe", action="store_true", help="check the scene without opening a window")
    ap.add_argument("--godot", default=shutil.which("godot") or "godot")
    ap.add_argument("--anim-plan", choices=import_scene.anim_plan.MODES, default="default",
                    help="strict: refuse a scene whose animation the planner cannot settle")
    args = ap.parse_args(argv)
    try:
        return launch(args.manifest, args.folder, args.source, args.probe, args.godot, args.anim_plan)
    except (inputs.ManifestError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as error:
        print(f"launch: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
