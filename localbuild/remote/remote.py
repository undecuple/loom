#!/usr/bin/env python3
"""Client side of the remote kit: book-checked GDExtension builds on a build server through its runner.

    remote.py check-booking --bookings FILE --table NAME --booking ID --project P
    remote.py stage --repo DIR [--rev REV] --path P [--path P ...] --manifest remote.json --out TREE
    remote.py stage-lift --lift DIR --out TREE
    remote.py run --bookings FILE --table NAME --booking ID --project P --cert DIR --cmd gdext|hold --tree TREE
                  --out DIR --client client.py [--host HOST:PORT] [--jobs 1-4] [--poll S] [--timeout S]

The bookings file is Markdown; NAME is the heading ("## NAME") of the server's booking table, whose rows are
| id | project | start | end | job | ... | status |. --table, --client and --host default to LOOM_BOOKING_TABLE,
LOOM_RUNNER_CLIENT and LOOM_RUNNER_HOST.

`run` checks the booking first, submits TREE through the runner client (the server's own client.py, never copied
here), waits, saves the status and the runner log, fetches the result into OUT (a new or empty folder, for example on
the share that keeps finished outputs) and prints measure.json when there is one. The certificate folder is passed
through to the runner client and never read here. Standard library only.

`stage` takes only files tracked at REV (git archive), so ignored local data (game files, lifts, keys) never enter
the tree; `stage-lift` takes only lift files (ppu_recomp*.cpp/.h). A lift is game-derived: send it only to a server
that already holds that game's lifted code, under that project's own access, and keep it with `--cmd hold` once,
then point later builds at it with "lift_ref" (the hold request id) instead of uploading it again.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

LIFT_FILE = re.compile(r"ppu_recomp(_[0-9]+|_table)?\.(cpp|h)|ppu_recomp\.h")
TIME = "%Y-%m-%d %H:%M"
OPEN_STATES = ("booked", "in use", "running")


class Refused(Exception):
    pass


def booking_rows(text, table):
    """Rows of the "## TABLE" table: (id, project, start, end, job, status)."""
    rows, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower() == table.strip().lower()
            continue
        if inside and line.startswith("|") and not re.match(r"\|\s*(#|-)", line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 6:
                rows.append(cells[:5] + [cells[-1]])
    return rows


def check_booking(bookings, table, booking, project, now=None):
    if not table:
        raise Refused("no booking table named: give --table or set LOOM_BOOKING_TABLE")
    with open(bookings) as stream:
        rows = [r for r in booking_rows(stream.read(), table) if r[0] == booking]
    if not rows:
        raise Refused(f"booking {booking} is not in the {table} table of {bookings}; book first")
    if len(rows) > 1:
        raise Refused(f"booking {booking} appears {len(rows)} times")
    _id, who, start, end, job, status = rows[0]
    if not re.match(rf"{re.escape(project)}\b", who):
        raise Refused(f"booking {booking} is for {who!r}, not {project}")
    if not status.lower().startswith(OPEN_STATES):
        raise Refused(f"booking {booking} has status {status!r}; it must be booked or in use")
    now = now or datetime.datetime.now()
    window = []
    for label, cell in (("start", start), ("end", end)):
        found = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", cell)
        window.append(datetime.datetime.strptime(found.group(1), TIME) if found else None)
    if window[0] and now < window[0]:
        raise Refused(f"booking {booking} starts at {start}")
    if window[1] and now > window[1]:
        raise Refused(f"booking {booking} ended at {end}")
    note = "" if all(window) else " (window not a plain time; status checked only)"
    return f"booking {booking}: {who}, {start} to {end}, {status}{note}"


def fresh_dir(path):
    if os.path.lexists(path) and (not os.path.isdir(path) or os.path.islink(path) or os.listdir(path)):
        raise Refused(f"{path} must be a new or empty folder")
    os.makedirs(path, exist_ok=True)


def plain_tree(root):
    for folder, dirs, files in os.walk(root):
        for entry in dirs + files:
            path = os.path.join(folder, entry)
            if os.path.islink(path) or not (os.path.isdir(path) or os.path.isfile(path)):
                raise Refused(f"{os.path.relpath(path, root)} is a link or special file")


def stage(repo, rev, paths, manifest, out):
    with open(manifest) as stream:
        if not isinstance(json.load(stream), dict):
            raise Refused("the manifest must be a JSON object")
    listed = []
    for path in paths:
        tracked = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "--name-only", rev, "--", path],
                                 capture_output=True, text=True, check=True).stdout.split("\n")
        if not [p for p in tracked if p]:
            raise Refused(f"nothing tracked at {rev} under {path} (ignored or untracked files are never staged)")
        listed += tracked
    fresh_dir(out)
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", repo, "archive", "--format=tar", rev, "--", *paths], stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            for member in tar.getmembers():
                if not (member.isfile() or member.isdir()):
                    raise Refused(f"{member.name}: only plain files and folders are staged")
            tar.extractall(out, filter="data")
    if os.path.exists(os.path.join(out, "remote.json")):
        raise Refused("the staged paths already contain remote.json")
    shutil.copyfile(manifest, os.path.join(out, "remote.json"))
    plain_tree(out)
    commit = subprocess.run(["git", "-C", repo, "rev-parse", rev], capture_output=True, text=True, check=True)
    return f"staged {len([p for p in listed if p])} tracked files of {commit.stdout.strip()[:12]} into {out}"


def stage_lift(lift, out):
    names = sorted(os.listdir(lift))
    bad = [n for n in names if not LIFT_FILE.fullmatch(n)]
    if bad:
        raise Refused(f"{lift}: not lift files: {bad[:5]}")
    fresh_dir(out)
    for n in names:
        path = os.path.join(lift, n)
        if os.path.islink(path) or not os.path.isfile(path):
            raise Refused(f"{n} is not a plain file")
        shutil.copyfile(path, os.path.join(out, n))
    return f"staged {len(names)} lift files into {out}"


def runner(args, action, *extra, capture=True):
    cmd = [sys.executable, "-I", args.client, action, "--project", args.project, "--cert", args.cert, *extra]
    if args.host:
        cmd += ["--host", args.host]
    done = subprocess.run(cmd, capture_output=capture, text=True)
    if done.returncode != 0:
        raise Refused(f"runner client {action} failed: {(done.stderr or '').strip()}")
    return done.stdout


def run(args):
    if not args.client:
        raise Refused("no runner client: give --client or set LOOM_RUNNER_CLIENT")
    print(check_booking(args.bookings, args.table, args.booking, args.project), flush=True)
    fresh_dir(args.out)
    plain_tree(args.tree)
    if args.cmd == "hold":
        stage_names = sorted(os.listdir(args.tree))
        if any(not LIFT_FILE.fullmatch(n) for n in stage_names):
            raise Refused("hold takes a lift-only tree (remote.py stage-lift)")
    elif not os.path.isfile(os.path.join(args.tree, "remote.json")):
        raise Refused("gdext needs remote.json in the tree (remote.py stage)")
    request = runner(args, "submit", "--src", args.tree, "--cmd", args.cmd, "--jobs", str(args.jobs)).strip()
    print(f"submitted {args.cmd} as {request}", flush=True)
    deadline = time.monotonic() + args.timeout
    while True:
        status = json.loads(runner(args, "status", "--id", request))
        if status.get("state") in ("done", "refused"):
            break
        if time.monotonic() > deadline:
            raise Refused(f"request {request} still {status.get('state')} after {args.timeout} s; it keeps running "
                          f"on the server: check it later with the runner client (status/log/fetch --id {request})")
        time.sleep(args.poll)
    report = os.path.join(args.out, "request")
    os.makedirs(report)
    with open(os.path.join(report, "status.json"), "w") as stream:
        json.dump(status, stream, indent=1)
    if status["state"] == "refused":
        raise Refused(f"request {request} refused: {status.get('error')}")
    try:
        log = runner(args, "log", "--id", request)
    except Refused as exc:
        log = f"(no log: {exc})\n"
    with open(os.path.join(report, "runner.log"), "w") as stream:
        stream.write(log)
    if status.get("exit") != 0:
        sys.stdout.write(log[-4000:])
        raise Refused(f"request {request} exited {status.get('exit')}; log in {report}/runner.log")
    result = os.path.join(args.out, "result")
    runner(args, "fetch", "--id", request, "--out", result)
    measure = os.path.join(result, "measure.json")
    if os.path.isfile(measure):
        with open(measure) as stream:
            print(stream.read().strip())
    receipt = os.path.join(result, "receipt.json")
    if os.path.isfile(receipt):
        with open(receipt) as stream:
            print(stream.read().strip())
        print(f"lift kept on the server: use \"lift_ref\": \"{request}\" in remote.json")
    print(f"remote: {args.cmd} {request} done; outputs in {args.out}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="action", required=True)
    for action in ("check-booking", "run"):
        p = sub.add_parser(action)
        p.add_argument("--bookings", required=True, help="the Markdown bookings file")
        p.add_argument("--table", default=os.environ.get("LOOM_BOOKING_TABLE"),
                       help="the heading of the server's booking table (default: $LOOM_BOOKING_TABLE)")
        p.add_argument("--booking", required=True, help="the row id in that table")
        p.add_argument("--project", required=True)
    p = sub.choices["run"]
    p.add_argument("--cert", required=True, help="the project's runner client folder (passed through, never read)")
    p.add_argument("--cmd", required=True, choices=("gdext", "hold"))
    p.add_argument("--tree", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--client", default=os.environ.get("LOOM_RUNNER_CLIENT"),
                   help="the runner's client.py (default: $LOOM_RUNNER_CLIENT)")
    p.add_argument("--host", default=os.environ.get("LOOM_RUNNER_HOST") or None)
    p.add_argument("--jobs", type=int, choices=range(1, 5), default=4)
    p.add_argument("--poll", type=float, default=15)
    p.add_argument("--timeout", type=float, default=7800, help="seconds to wait (the runner's deadline is set at setup)")
    p = sub.add_parser("stage")
    p.add_argument("--repo", required=True)
    p.add_argument("--rev", default="HEAD")
    p.add_argument("--path", action="append", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("stage-lift")
    p.add_argument("--lift", required=True)
    p.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        if args.action == "check-booking":
            print(check_booking(args.bookings, args.table, args.booking, args.project))
        elif args.action == "stage":
            print(stage(args.repo, args.rev, args.path, args.manifest, args.out))
        elif args.action == "stage-lift":
            print(stage_lift(args.lift, args.out))
        else:
            return run(args)
    except (Refused, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"remote: refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
