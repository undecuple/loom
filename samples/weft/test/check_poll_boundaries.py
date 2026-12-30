#!/usr/bin/env python3
"""Weft replay, part 1: the pad's poll boundaries on both sides, against the hand-written expected packets.

    python3 samples/weft/test/check_poll_boundaries.py [--cc CC] [--godot GODOT]

The fixture schedule (replay_model.SCHEDULE) is polled at t / 60 seconds for the integer ticks t = 0..119, once per
tick, by the C pad player (fidelity/pad/test/synthetic_player.c, cut the way compare_pad.py cuts a port's player)
and by port_kit's port_pad.gd in Godot. Each side's 120 rows must match the expected packets byte for byte (1,080
bytes, 71 active packets). Then the planted faults, each on both sides, must be caught for the stated reason:
- ">=" in the expiry test: the first difference is tick 90;
- a 39-poll button budget: the first difference is tick 39;
- tick 39 polled twice, or tick 60 skipped: a sequence error, reported before any packet is compared.
The players themselves are only read; each plant is made in a temporary copy. Exit 0 when every case behaves.
Needs clang and Godot (the Loom shell: nix develop ./nix).
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOOM = HERE.parent.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(LOOM/"fidelity"/"pad"))
import check_replay  # noqa: E402
import compare_pad  # noqa: E402
import replay_model as rm  # noqa: E402

C_PLAYER = LOOM/"fidelity"/"pad"/"test"/"synthetic_player.c"
C_HEADER = LOOM/"fidelity"/"pad"/"test"/"pad_script_anchor.h"
GD_PLAYER = LOOM/"addons"/"port_kit"/"input"/"port_pad.gd"
# Each plant is one exact text change in a temporary copy; a change that no longer applies exactly once is an error.
PLANTS = {
    "c": {"expiry >=": ("} else if (t - e->start > e->duration) {", "} else if (t - e->start >= e->duration) {"),
          "39-poll budget": ("e.remaining = 40;", "e.remaining = 39;")},
    "godot": {"expiry >=": ("elif seconds-event.start>event.duration:", "elif seconds-event.start>=event.duration:"),
              "39-poll budget": ('"remaining":40', '"remaining":39')},
}
EXPECT = {"expiry >=": "packet mismatch: tick 90 ", "39-poll budget": "packet mismatch: tick 39 "}
TICKS = {
    "clean": list(range(rm.TICKS)),
    "tick 39 repeated": list(range(40)) + list(range(39, rm.TICKS)),
    "tick 60 skipped": list(range(60)) + list(range(61, rm.TICKS)),
}
SEQUENCE = {"tick 39 repeated": "sequence error: duplicate tick 39 ", "tick 60 skipped": "sequence error: missing tick 60 "}


def plant(text, side, name):
    old, new = PLANTS[side][name]
    if text.count(old) != 1:
        raise RuntimeError(f"{side} plant '{name}' no longer applies: {old!r} is not in the player exactly once")
    return text.replace(old, new)


class Sides:
    def __init__(self, root, cc, godot):
        self.root, self.cc, self.godot = root, cc, godot
        (root/"schedule.txt").write_text(rm.SCHEDULE)
        self.env = dict(os.environ, HOME=str(root), XDG_DATA_HOME=str(root), XDG_CACHE_HOME=str(root),
                        XDG_CONFIG_HOME=str(root))

    def c_driver(self, name, source):
        folder = self.root/f"c-{name.replace(' ', '-')}"
        folder.mkdir()
        start = source.index(compare_pad.BEGIN)
        (folder/"pad_script_cut.inc").write_text(source[start:source.index(compare_pad.END, start)])
        shutil.copyfile(C_HEADER, folder/C_HEADER.name)
        subprocess.run([self.cc, "-std=c11", "-O1", "-I", str(folder), str(HERE/"poll_ticks.c"), "-lm", "-o",
                        str(folder/"poll")], check=True, timeout=120)
        return [str(folder/"poll")]

    def godot_driver(self, name, source):
        folder = self.root/f"godot-{name.replace(' ', '-')}"
        (folder/"addons"/"port_kit"/"input").mkdir(parents=True)
        (folder/"addons"/"port_kit"/"input"/"port_pad.gd").write_text(source)
        shutil.copyfile(HERE/"poll_ticks.gd", folder/"poll_ticks.gd")
        (folder/"project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="weft-replay-pad"\n')
        return [self.godot, "--headless", "--audio-driver", "Dummy", "--path", str(folder),
                "--script", "res://poll_ticks.gd", "--"]

    def poll(self, driver, ticks, tag):
        tick_file, out = self.root/f"{tag}.ticks", self.root/f"{tag}.rows"
        tick_file.write_text(" ".join(map(str, ticks)) + "\n")
        p = subprocess.run(driver + [str(self.root/"schedule.txt"), str(tick_file), str(out)], env=self.env,
                           timeout=120, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if p.returncode or "ERROR:" in p.stdout or not out.exists():
            raise RuntimeError(f"{tag}: the driver failed (exit {p.returncode})\n{p.stdout}")
        return check_replay.check_packets(out.read_text())


def run(cc, godot):
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        sides = Sides(Path(tmp), cc, godot)
        sources = {"c": C_PLAYER.read_text(), "godot": GD_PLAYER.read_text()}
        make = {"c": sides.c_driver, "godot": sides.godot_driver}
        for side in ("c", "godot"):
            driver = make[side]("player", sources[side])
            for case, ticks in TICKS.items():
                error = sides.poll(driver, ticks, f"{side}-{case.replace(' ', '-')}")
                want = SEQUENCE.get(case)
                ok = error is None if want is None else (error or "").startswith(want)
                failures += not ok
                print(f"{'ok' if ok else 'FAIL'}: {side} {case}: {error or 'PASS (120 packets, 1080 bytes, 71 active)'}")
            for name in PLANTS[side]:
                planted = make[side](name, plant(sources[side], side, name))
                error = sides.poll(planted, TICKS["clean"], f"{side}-plant-{name.replace(' ', '-')}")
                ok = (error or "").startswith(EXPECT[name])
                failures += not ok
                print(f"{'ok' if ok else 'FAIL'}: {side} plant {name}: {error or 'not caught'}")
    return failures


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cc", default=os.environ.get("CC", "clang"))
    ap.add_argument("--godot", default=shutil.which("godot") or "godot")
    args = ap.parse_args(argv)
    try:
        failures = run(args.cc, args.godot)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"weft poll boundaries: {error}", file=sys.stderr)
        return 1
    print(f"weft poll boundaries: {'PASS' if not failures else f'FAIL ({failures} cases)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
