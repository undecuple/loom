# ci/runner: Loom's CI on a self-hosted runner

Every push to `main` and every pull request from this repository runs `nix flake check`, every check built, on a
self-hosted GitHub Actions runner. The runner sits in its own container on the project's build server. Each run
posts one result line on the pull request and in the job summary:

    CHECK PASS nix flake check at 1a2b3c4d5e6f (tree 9f8e7d6c5b4a): 31 checks built (build server, 4 cores, 22 min)
    CHECK FAIL nix flake check at 1a2b3c4d5e6f (tree 9f8e7d6c5b4a): repro failed (build server, 4 cores, 9 min)

On a pull request GitHub checks out its own merge of the head into `main`, so the line names that merge, its tree and
the head, and says whether the tree is the head's: `equal to the tree of the head`, `NOT the tree of the head (...)`
when `main` has moved on, or `tree of the head unknown` when the shallow checkout does not hold the head.

A check that this container cannot run is named instead of counted: `22 of 23 checks built, NOT RUN: sandbox (user
namespaces unavailable here)`. Only `sandbox` may be (it needs user namespaces, which the container does not give). Any
other check that does not run fails the run.

**When a run counts as green:** a `CHECK PASS` line without `NOT RUN`; or one whose only entry is `NOT RUN: sandbox`,
when the sandbox check has passed for exactly the same commit on a machine with user namespaces and the pull request
carries that result line too. [`sandbox_at_commit.sh`](../check/sandbox_at_commit.sh) runs it on the pull request's
head and prints the line; it refuses a tree with changes, and a skipped check is an error:

```sh
nix develop ./nix -c ci/check/sandbox_at_commit.sh
```

These two lines are compared, and nothing else:

    CHECK PASS nix flake check at 59d5f421f675 (tree 0a1b2c3d4e5f; pull request head c6171799f904, ...): 22 of 23 ...
    SANDBOX PASS at c6171799f904..., tree 0a1b2c3d4e5f...

The head in the first line has to begin the commit in the second, and the tree in the first line the tree in the
second. If the trees differ, `main` has moved on: bring the branch up to date and run both again. After a new push,
both have to be there again.

With checks built side by side the brackets say so (`8 cores, 3 at once, 12 min`). A failing run also posts the
last 60 lines of its log. The pull request gets the usual status check too.

| File | What it is |
|---|---|
| `.github/workflows/check.yml` (not in the public repository, which runs no CI) | The workflow: pushes to `main` and same-repository pull requests only, one run per branch at a time |
| [`check.sh`](check.sh) | The job: a free-space check, then `nix flake check -L --keep-going` (settings below), then `result.md` |
| [`result.py`](result.py) | The result line, with the failing checks named from the log |
| [`ctl.sh`](ctl.sh) | Inside the container: install, register, start, stop, status, unregister and `gc` for the runner |
| [`register.sh`](register.sh) | From a machine with `gh` signed in: drives `ctl.sh` over SSH, and pipes the tokens through |

## Rules
- **Private repositories only, never forks.** The runner is registered to one repository. The workflow skips pull
  requests from forks. **Unregister the runner (`register.sh unregister`) before the repository goes public.** `register.sh register` refuses any repository whose visibility is not private, so a checkout whose origin points at a public copy cannot register one.
- **No game data.** The runner never receives game files, player executables or lifted code. Suites that need them
  skip, as they do anywhere their variables are unset.
- **Tokens are never shown.** The registration and removal tokens go from `gh api` straight into `ctl.sh`'s stdin,
  and from there to the runner through its environment. They are never an argument, never printed, never written.
  The runner's own credential stays in its state folder in the container.
- **Bounded load.** The container caps the cores and memory, the workflow runs one job at a time, and `check.sh`
  shares `LOOM_CI_CORES` cores between the checks it builds at once. The container's run is booked on the build server, as
  every heavy job is.
- **Pausing:** `gh variable set LOOM_CI --body paused` skips every run, and `gh variable delete LOOM_CI` resumes.
  `register.sh stop` stops the runner process. Nothing starts at boot.

## Builds in memory
Each check copies the tree and rewrites its scripts, and most compile many small files. On a spinning disk behind a
network or union file system that waiting is most of a run. When the container has a tmpfs at `/build`, `check.sh`
makes Nix build there, three checks at once; without one it builds as before, one check at a time in Nix's own folder.
So the container decides, and taking the tmpfs away is the whole way back. The Nix store stays on disk.

Mount that store from the disk's own file system, not through a FUSE union view of it (such as a NAS's user share):
every process a check starts, and every header a compiler looks for, is a lookup there. Never mount the two views in
containers that run at the same time.

| Variable | Default | What it sets |
|---|---|---|
| `LOOM_CI_CORES` | `nproc` | The cores the checks share |
| `LOOM_CI_JOBS` | 3 with `/build`, otherwise 1 | Checks built at once; each gets `CORES / JOBS` cores, rounded up |
| `LOOM_CI_BUILD_DIR` | `/build` if it is a tmpfs | The build folder. Empty: Nix's own. A named folder that is not a tmpfs fails the run |
| `LOOM_CI_BUILD_FLOOR_MB` | 512 | The run stops when the build folder has less free |
| `LOOM_CI_DISK`, `LOOM_CI_MIN_FREE_GB` | the checkout, 20 | The free space on disk a run needs to start |

- **Size:** give the tmpfs a size, and count it inside the container's memory limit.
- **A full build folder is a failure by name** (`CHECK FAIL ...: the build folder /build ran full`), even if Nix would
  have reported success: a test that expects a refusal can pass for the wrong reason on a full disk. `check.sh` looks
  once a second, so a check that fills and empties the folder between two looks is only caught when the log says "No
  space left on device"; that is a failure too, whatever Nix reported.
- **After a cancelled run** the next one removes the build folders whose Nix process is gone, and nothing else there.
- **Checks that run side by side** share `/tmp`, the X display numbers and the loopback network, because this
  container has no Nix build sandbox. The checks use private temporary folders, let Xvfb choose its display and open no
  fixed port; a new check has to do the same.

## Setting it up
The container needs SSH access, Nix with flakes, outbound HTTPS to GitHub and the Nix caches, and `/work` (with
`/nix`) on persistent storage.

```sh
export LOOM_CI_SSH="ssh -i ~/.ssh/KEY -p PORT USER@HOST"
ci/runner/register.sh install      # ctl.sh, and the runner from nixpkgs at flake.lock's revision
ci/runner/register.sh register     # the token from gh api, piped through
ci/runner/register.sh start
ci/runner/register.sh status       # running, registered, free space, the log's last lines
```

## Test
`python3 -m unittest discover -s ci/runner` (also in the flake's `tests`) covers:
- the result lines for pass, a check that did not run (allowed or not), outputs that cannot be read, named failures,
  an evaluation failure, a long log and a log holding a code fence;
- `check.sh` against a stand-in `nix`, in synthetic repositories: a pass, a failure, a check that did not run and the
  free-space skip; the settings passed with and without a build folder in memory; a full one (stopped, and never a
  pass); what a cancelled run left; wrong settings; the commit, tree and head named for a push, a pull request with the
  head's tree, one where `main` moved on, and a shallow checkout without the head.

The workflow and the container scripts are checked by the first real run on the runner.
