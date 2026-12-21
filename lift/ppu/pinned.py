#!/usr/bin/env python3
"""Check (or write) PINNED.txt: the pinned ps3recomp commit, the SHA-256 of every patch in series.txt and of every
carried file in ps3recomp/. It needs no network and no ps3recomp checkout, so every build and CI run can check that
the carried lifter is the reviewed one.

    pinned.py [--write | --print-pin]

Exit 0 when every hash matches (or after --write), 1 on any difference (each one named), 2 on usage errors. The full
proof that the carried files are the pin plus the series is pin_series.py --compare, which needs a ps3recomp checkout.

The lifter pin id (--print-pin) names what a typed override was reviewed against: the first 12 hex digits of the
SHA-256 of PINNED.txt's `toolkit` line and `file` lines only, in file order, each exactly as written, joined by "\n"
with a trailing "\n". It covers everything Loom controls that decides the lift's output: the ps3recomp commit and the
SHA-256 of every carried file after the series (the check above proves every file in files.txt has its line). The
`patch` lines are left out, so a patch change that leaves every carried file the same (its header, a comment kept out
of the carried files) keeps the id; any change to a carried file moves it. A port's own lift options, override table
and inputs are not in it: they belong to the port's lift record and gate. The same id names lift/spu's pin (spu-pin=).
lifter_pin() is the one definition; override_check.py and the setup doctor call it.
"""
import argparse
import hashlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
COMMIT = "ae92407bb1d899e3d32143e360fe6e6d4d8fa1b5"  # ps3recomp v0.19.0


def read_list(path):
    with open(path, encoding="utf-8") as f:
        return [ln.split("#", 1)[0].strip() for ln in f if ln.split("#", 1)[0].strip()]


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def expected(root=HERE):
    lines = ["# Written by pinned.py --write. ps3recomp (MIT) at the pinned commit, the series, the carried files.",
             f"toolkit {COMMIT}"]
    for entry in read_list(os.path.join(root, "series.txt")):
        name = entry.split()[-1]
        lines.append(f"patch {name} sha256={sha(os.path.join(root, 'patches', name))}")
    for f in read_list(os.path.join(root, "files.txt")) + ["LICENSE"]:
        lines.append(f"file {f} sha256={sha(os.path.join(root, 'ps3recomp', f))}")
    return lines


PIN_LINES = ("toolkit ", "file ")


def pin_id(text):
    """The lifter pin id of a PINNED.txt's text (see the module's doc)."""
    keep = [ln for ln in text.split("\n") if ln.startswith(PIN_LINES)]
    return hashlib.sha256(("\n".join(keep) + "\n").encode("utf-8")).hexdigest()[:12]


def lifter_pin(pinned_path):
    """The lifter pin id of a PINNED.txt file."""
    with open(pinned_path, encoding="utf-8", newline="") as f:
        return pin_id(f.read())


def pin_history(pinned_path, timeout=60):
    """The pin ids a PINNED.txt has had in its git history, oldest first; [] without git or outside a work tree. An id
    taken again later counts from then."""
    folder, name = os.path.split(os.path.abspath(pinned_path))

    def git(*args):
        try:
            r = subprocess.run(["git", "-C", folder] + list(args), capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 else None
    seq = []
    for h in reversed((git("log", "--format=%H", "--", name) or "").split()):
        text = git("show", f"{h}:./{name}")
        if text is None:
            continue
        pin = pin_id(text)
        if pin in seq:
            seq.remove(pin)
        seq.append(pin)
    return seq


def merge_history(order, seq):
    """Merges one history (oldest first) into order, keeping both orders where they agree; returns order."""
    for i, pin in enumerate(seq):
        if pin in order:
            continue
        after = next((x for x in seq[i + 1:] if x in order), None)
        order.insert(order.index(after) if after else len(order), pin)
    return order


def pin_state(pin, current, history):
    """"ok", "older", "newer" or "unknown": where a row's pin sits against the current one in history."""
    if pin == current:
        return "ok"
    if pin in history and current in history:
        return "older" if history.index(pin) < history.index(current) else "newer"
    return "unknown"


def main(argv=None, root=HERE):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--print-pin", action="store_true", help="print the lifter pin id of PINNED.txt")
    args = ap.parse_args(argv)
    path = os.path.join(root, "PINNED.txt")
    if args.print_pin:
        try:
            print(lifter_pin(path))
        except OSError as e:
            print(f"pinned: {e}", file=sys.stderr)
            return 2
        return 0
    try:
        want = expected(root)
    except OSError as e:
        print(f"pinned: {e}", file=sys.stderr)
        return 2
    if args.write:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(want) + "\n")
        print(f"PINNED written: {len(want) - 2} entries")
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            have = f.read().splitlines()
    except OSError as e:
        print(f"pinned: {e}", file=sys.stderr)
        return 2
    missing = [ln for ln in want if ln not in have]
    extra = [ln for ln in have if ln not in want]
    for ln in missing:
        print(f"PINNED differs: now {ln}")
    for ln in extra:
        print(f"PINNED differs: recorded {ln}")
    ok = not missing and not extra
    print(f"PINNED {'OK' if ok else 'FAIL'} ({len(want) - 2} entries)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
