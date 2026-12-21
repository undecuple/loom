#!/usr/bin/env python3
"""Pad comparison: replay pad schedules through a port's own pad player (C) and port_kit's port_pad.gd, poll by poll.

    python3 fidelity/pad/compare_pad.py --player cellPad.c --header pad_script_anchor.h SCHEDULE.txt [...]
        [--rates 30,60] [--seconds 330] [--begin MARK] [--end MARK] [--cc CC] [--godot GODOT]

The player's schedule code is cut from --player between --begin (default: the line including the anchor header) and
--end (default: the "/* HLE args are GUEST" comment that follows it), built with pad_host.c (clang by default), and
polled at each rate for SECONDS. The same schedule runs through pad_digest.gd in a temporary Godot project holding
port_kit. Both must report the same events and active polls and the same SHA-256 of the 9-byte state stream, for
every schedule at every rate. Prints one line per run; exit 1 on any disagreement or failure. Nothing is booted:
only the player's source is read, so it works on a frozen port's checkout, read-only.
Origin: rc-godot tools/compare_pad.py, tests/pad_host.c and tests/pad_digest.gd (tooling 015750d), under MIT. The
player paths, schedules, rates, cut marks and compiler became arguments.
"""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADDON = HERE.parent.parent/"addons"/"port_kit"
BEGIN = '#include "pad_script_anchor.h"'
END = "/* HLE args are GUEST"


def run(*cmd, env=None):
    result = subprocess.run([str(c) for c in cmd], timeout=120, text=True, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode or "ERROR:" in result.stdout:
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed (exit {result.returncode})")
    matches = [line.split() for line in result.stdout.splitlines() if line.startswith("PAD ")]
    if len(matches) != 1:
        raise RuntimeError("missing or ambiguous poll result")
    return matches[0]


def project(folder):
    (folder/"addons").mkdir(parents=True)
    shutil.copytree(ADDON, folder/"addons"/"port_kit")
    shutil.copyfile(HERE/"pad_digest.gd", folder/"pad_digest.gd")
    (folder/"project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="pad-compare"\n')
    return folder


def compare(player, header, schedules, rates=(30, 60), seconds=330, begin=BEGIN, end=END, cc="clang", godot="godot"):
    source = Path(player).read_bytes()
    start = source.index(begin.encode())
    stop = source.index(end.encode(), start)
    print("Player source", hashlib.sha256(source).hexdigest(), hashlib.sha256(Path(header).read_bytes()).hexdigest())
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root/"pad_script_cut.inc").write_bytes(source[start:stop])
        shutil.copyfile(header, root/Path(header).name)
        driver = root/"poll"
        subprocess.run([cc, "-std=c11", "-O1", "-I", tmp, str(HERE/"pad_host.c"), "-lm", "-o", str(driver)],
                       check=True, timeout=120)
        folder = project(root/"project")
        env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp, XDG_CACHE_HOME=tmp, XDG_CONFIG_HOME=tmp)
        for schedule in schedules:
            for hz in rates:
                stream = root/"state"
                c = run(driver, schedule, hz, stream, seconds)
                data = stream.read_bytes()
                if len(data) != 9*seconds*hz:
                    raise ValueError("incomplete poll stream")
                expected = c + [hashlib.sha256(data).hexdigest()]
                actual = run(godot, "--headless", "--audio-driver", "Dummy", "--path", folder,
                             "--script", "res://pad_digest.gd", "--", Path(schedule).resolve(), hz, seconds, env=env)
                if actual != expected:
                    raise ValueError(f"{Path(schedule).name} {hz} Hz disagreement: player {expected} Godot {actual}")
                print(Path(schedule).name, *actual, flush=True)
                results.append((Path(schedule).name, *actual))
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("schedules", nargs="+", type=Path)
    ap.add_argument("--player", type=Path, required=True, help="the port's pad player source (C)")
    ap.add_argument("--header", type=Path, required=True, help="the header the player includes for its anchor")
    ap.add_argument("--rates", default="30,60")
    ap.add_argument("--seconds", type=int, default=330)
    ap.add_argument("--begin", default=BEGIN)
    ap.add_argument("--end", default=END)
    ap.add_argument("--cc", default=os.environ.get("CC", "clang"))
    ap.add_argument("--godot", default=shutil.which("godot") or "godot")
    args = ap.parse_args(argv)
    try:
        rates = [int(r) for r in args.rates.split(",")]
        if not rates or any(r not in (30, 60) for r in rates) or not 1 <= args.seconds <= 3600:
            raise ValueError("rates must be 30 and/or 60, seconds 1..3600")
        compare(args.player, args.header, args.schedules, rates, args.seconds, args.begin, args.end, args.cc, args.godot)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"compare_pad: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
