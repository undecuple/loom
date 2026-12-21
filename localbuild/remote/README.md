# localbuild/remote: GDExtension builds on a build server

Heavy compiles and links (a lifted game's tens of thousands of functions) can run on a shared build server instead
of the development machine. This kit runs them through a **container runner** on that server: one container per
project, a commands allow-list, mutual TLS, and no network in the container. The runner itself (its server script,
`setup-runner.sh` and its `client.py`) is not part of this repository. The kit adds:

- **an image** (`Dockerfile`) that realises this repo's nix shell: Godot 4.7.2, clang 21 with lld, CMake, Ninja,
  Python and the godot-cpp pin, with `localbuild/` inside;
- **the build-server side** (`build.py`, entered through `build.sh`): two allow-listed commands (`port.commands`);
- **the client side** (`remote.py`): it checks the booking, stages a tree, submits through the runner client, waits,
  fetches the results into an output folder and prints the measurements.

| Command | What it does |
|---|---|
| `hold` | Keeps an uploaded lift on the server (lift files only), checks it and writes `receipt.json` (file count, bytes, sha256). Later builds name it with `"lift_ref": "<hold request id>"`, so a lift is uploaded once. |
| `gdext` | Builds a GDExtension with `localbuild/gdext` through `measure.py`, as `remote.json` asks. Fetched results: `measure.json` (phase times, peak RAM), the measure logs, `toolchain.json`, `configure-args.json` and the library (if 400 MiB or less). |

## Use

```sh
R=localbuild/remote/remote.py
export LOOM_BOOKING_TABLE=builds                 # the "## builds" table of your bookings file
export LOOM_RUNNER_CLIENT=/path/to/runner/client.py
export LOOM_RUNNER_HOST=build-server:port        # optional; otherwise the runner client's own default
# 1. Book first: a row in the server's booking table (cores / memory, times).
python3 $R check-booking --bookings bookings.md --booking b-12 --project myport
# 2. Stage: only files tracked at the commit (git archive), plus remote.json at the top.
python3 $R stage --repo ~/src/myport --rev HEAD --path extension --manifest remote.json --out /tmp/stage
# 3. A lift, once (lift files only), then builds against it.
python3 $R stage-lift --lift /path/to/lift --out /tmp/lift-stage
python3 $R run --bookings bookings.md --booking b-12 --project myport --cert ~/.config/runner/myport \
    --cmd hold --tree /tmp/lift-stage --out ~/outputs/myport/lift-hold
python3 $R run --bookings bookings.md --booking b-12 --project myport --cert ~/.config/runner/myport \
    --cmd gdext --tree /tmp/stage --out ~/outputs/myport/build-1 --jobs 4
```

**The bookings file** is Markdown. The booking table is the one under the heading `## <table>`, with rows
`| id | project | start | end | job | ... | status |`. `--table`, `--client` and `--host` default to
`LOOM_BOOKING_TABLE`, `LOOM_RUNNER_CLIENT` and `LOOM_RUNNER_HOST`; without a table or a client, nothing is
submitted.

`run` refuses before submitting anything when the booking is missing, for another project, not yet started, ended,
or not `booked`/`in use`. A row whose times are not plain times ("after b-11 ends") passes on its status alone, with a
note. `--out` must be new or empty. It receives `request/status.json`, `request/runner.log` and `result/`. The
certificate folder is passed to the runner client and never read by this kit.

**remote.json** (paths are relative to the staged tree; anything else is refused):

```json
{"name": "myport", "source_root": "extension/src", "sources": "extension/sources.txt",
 "entry": "myport_init", "godot_cpp": true, "godot_cpp_profile": "extension/profile.json",
 "lift_ref": "<hold request id>", "lift_kind": "OBJECT", "lift_unity": 0, "lift_jobs": 0, "lift_job_mb": 1024,
 "lift_flags": "-O2", "cmake": {"CMAKE_BUILD_TYPE": "Release"}, "keep_tree": false}
```

- `lift` (a folder inside the tree) may stand in for `lift_ref`.
- `lift_jobs` defaults to the runner's `--jobs` (1-4, the runner client's range). Set it higher to use a bigger
  container (up to 256), or to `0` to size it from the container's memory limit (`lifted.cmake` reads the cgroup
  limit, because CMake's own memory query sees the whole machine). Ninja then runs at the larger of the two, or at
  its own default with `0`.
- `cmake` takes only `CMAKE_BUILD_TYPE`, `PORT_*` and `GODOT_CPP_*` keys that the kit doesn't set itself, with plain
  values.
- The build tree is `/work/build/.tree-NAME`, beside the fetched folder, and is removed afterwards unless `keep_tree`.

## Rules this kit keeps
- **Book first,** and check the server's free space before a large build.
- **Game-derived code:**
  - a lift goes only to a server that already holds that game's lifted code, under that project's own runner access;
  - keep it there with `hold`, and never commit it;
  - `stage` takes tracked files only, so ignored local data never enters a tree.
- **No keys, tokens or certificates** in the image, the trees or the results.
- **Images are built from a reviewed commit,** with network only while building. The running container has a
  non-root uid and no network.

## Setting up a project's runner (on the server, as root)
1. Allocate the project's uid and port pair.
2. Build the image. The commands are at the top of the `Dockerfile`; the context is `nix/`, `localbuild/` and the
   lifter's runtime headers (`lift/ppu/ps3recomp/runtime/ppu`) of a reviewed commit. The image carries those headers at
   its pin, so a lift upload holds only the lifter's output; `PORT_LIFT_RUNTIME_DIR` is a reserved cache value.
3. Run the runner's setup with this kit's command list, for example `setup-runner.sh --project <project>
   --image <image> --uid <uid> --commands localbuild/remote/port.commands --listen <address> --cpus <n> --mem <size>`,
   and a runner deadline long enough for the build. A lift build wants several cores and about 1 GB per parallel
   chunk compile.
4. Hand the client files to the project through a private channel.

## Test

```sh
nix develop ./nix -c localbuild/remote/test/run_test.sh    # about 30 s; offline, synthetic only
```

`nix flake check ./nix` runs the same test in the Nix sandbox, as the check `remote`.

A fake runner client (`test/fake_client.py`) stands in for the server, running `build.py` the way the runner would.
The test checks:
- **the booking gate:** current and queued rows pass; done, foreign, future, past and missing rows, rows of another
  table, and a missing table name or runner client are refused, and nothing is submitted without a booking;
- **staging:** only tracked files are staged; ignored folders and links are refused;
- **end to end:** a 3000-function synthetic lift is held, built by reference, measured and fetched, then the fetched
  library runs in Godot with the generator's checksum;
- **server-side refusals:** escaping or missing lift refs, parent and absolute paths, unknown keys, reserved or
  foreign cache values, shell text in flags, bad names, and non-lift files in a hold.

**Not tested here:** a real container. The image's steps were rehearsed without Docker: the shell realised from a
plain copy of `nix/` and `localbuild/`, then `build.sh hold` and `build.sh gdext` run from an empty environment
under a 4 GB memory limit.
