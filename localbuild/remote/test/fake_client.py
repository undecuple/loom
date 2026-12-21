#!/usr/bin/env python3
"""A stand-in for the shared runner client in tests: the same subcommands and output, with a local folder as the
server. submit runs build.py at once, the way runner.sh would (RUNNER_SRC, RUNNER_BUILD, the commands file's argv)."""
import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys

ap = argparse.ArgumentParser()
ap.add_argument("action")
ap.add_argument("--project", required=True)
ap.add_argument("--cert", required=True)
ap.add_argument("--host")
ap.add_argument("--src")
ap.add_argument("--cmd")
ap.add_argument("--jobs", type=int, default=4)
ap.add_argument("--id")
ap.add_argument("--out")
args = ap.parse_args()
work = os.environ["FAKE_WORK"]
for sub in ("src", "build", "logs"):
    os.makedirs(os.path.join(work, sub), exist_ok=True)
if args.action == "submit":
    rid = secrets.token_hex(16)
    shutil.copytree(args.src, os.path.join(work, "src", rid), symlinks=True)
    commands = dict(line.rstrip("\n").split("\t", 1) for line in open(os.environ["FAKE_COMMANDS"]) if "\t" in line)
    status = {"id": rid, "state": "done", "exit": 0, "cmd": args.cmd, "name": rid, "error": ""}
    if args.cmd not in commands:
        status.update(state="refused", exit=-1, error="unknown command")
    else:
        argv = commands[args.cmd].replace("{name}", rid).replace("{jobs}", str(args.jobs)).split(" ")
        argv[0] = os.environ["FAKE_ENTRY"]
        os.mkdir(os.path.join(work, "build", rid))
        env = dict(os.environ, RUNNER_SRC=os.path.join(work, "src", rid), RUNNER_BUILD=os.path.join(work, "build", rid))
        with open(os.path.join(work, "logs", rid + ".log"), "w") as log:
            status["exit"] = subprocess.run(argv, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    with open(os.path.join(work, "logs", rid + ".json"), "w") as stream:
        json.dump(status, stream)
    print(rid)
elif args.action == "status":
    path = os.path.join(work, "logs", args.id + ".json")
    print(open(path).read().strip() if os.path.exists(path) else json.dumps({"id": args.id, "state": "pending"}))
elif args.action == "log":
    sys.stdout.write(open(os.path.join(work, "logs", args.id + ".log")).read())
elif args.action == "fetch":
    status = json.load(open(os.path.join(work, "logs", args.id + ".json")))
    if status["state"] != "done" or status["exit"] != 0:
        sys.exit("runner client: fetch requires a completed build with exit 0")
    if os.path.exists(args.out) and os.listdir(args.out):
        sys.exit("runner client: target not empty")
    if os.path.isdir(args.out):
        os.rmdir(args.out)
    shutil.copytree(os.path.join(work, "build", status["name"]), args.out)
