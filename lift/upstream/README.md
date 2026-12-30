# lift/upstream: does a newer ps3recomp take Loom's series?

`check.py` checks a newer ps3recomp commit against both carried lifters ([lift/ppu](../ppu) and [lift/spu](../spu))
and writes a report. It is read-only and offline: it changes no pin, patch or carried file, fetches nothing, and
writes nothing into Loom or the ps3recomp checkout. A compatible report says only that the series applies; moving the
pin is still the change described in each lifter's "Changing the lifter" section, with its tests.

## Use

    python3 lift/upstream/check.py --toolkit PS3RECOMP_CHECKOUT --candidate FULL_COMMIT_ID \
        --json OUT/upstream.json [--log OUT/upstream.log]

- `--toolkit`: a local ps3recomp git checkout that already holds the pinned base commit and the candidate. Every git
  command and every child tool runs with the caller's `GIT_*` environment removed (an exported `GIT_DIR`,
  `GIT_WORK_TREE`, `GIT_ALLOW_PROTOCOL` or `GIT_CONFIG_*` has no effect), no system git config, an empty global config
  of its own, lazy fetching off and every transport refused (`protocol.allow=never` and a `GIT_ALLOW_PROTOCOL` that
  names no protocol). Since that config has no `safe.directory`, the run passes one entry per tree it reads, as
  command-scope config: the resolved toolkit, Loom's root and the checkout this script is in, and for a linked worktree
  among them its main checkout. So a tree another user owns (a NAS mapping, a shared clone, a CI tree) is still read,
  and any other such tree is still refused as dubious; never `*`. An absent object is an error (exit 2), never a
  download.
- `--candidate`: a full commit id (40 or 64 hex digits). A branch, tag or short id is refused: a name can move.
- `--json`, `--log`: must lie outside Loom, the toolkit checkout and the git checkout this script is in (if any), and
  outside the checkouts that hold them (for a linked worktree, its main checkout too). A folder among them that holds
  `.git` but that git cannot read cannot be guarded, so the run stops there (`UPSTREAM INVALID`, exit 2, no report).
  Paths are compared resolved, and case-folded on Windows and macOS, whose file systems usually ignore case (a
  case-sensitive macOS volume is then guarded more widely, never less). The log holds the pin tools' output and git's
  messages; the JSON holds neither.
- The temporary folder (`TMPDIR`) must lie outside those trees too. Children get a `TMPDIR` inside the run's own
  temporary folder, which the run removes, so a child stopped on its time limit leaves nothing behind.
- `--root`: Loom's root, by default the checkout the script is in (the tests point it at a synthetic tree).

It prints one line, `UPSTREAM COMPATIBLE ...`, `UPSTREAM INCOMPATIBLE ...` (with each lifter's first failing patch
and any path problem), `UPSTREAM INVALID ...`, or for an unforeseen error `UPSTREAM ERROR <type>: <message>`, with no
report written. Exit 0 compatible, 1 incompatible, 2 invalid input or an infrastructure error.

Every child (git, the pin tools) runs in a new session under a time limit. On a timeout its whole process group is
stopped by its group id (TERM, a short wait, then KILL) and the run is invalid. Since a child in its own session no
longer gets the terminal's signals, its group is stopped the same way on a SIGINT, SIGTERM or SIGHUP to the script,
which on the last two prints `UPSTREAM ERROR stopped by SIG...` and exits 2 with no report. From before the child
starts until its group has ended these signals are only noted, and the first is raised then: one that comes as the
child starts cannot leave it running, and a second one cannot spare a child that ignores TERM the KILL. Every wait is
bounded: a child that outlives SIGKILL gives `UPSTREAM ERROR child <pid> did not exit after SIGKILL`, exit 2, also
when a signal was noted, and is not waited for. On
Windows the child runs in a new process group and only the child itself is killed; a process it started may outlive
it there.

## What it checks

1. **The base.** Both PINNED.txt files name the same commit. Each lifter's `pinned.py` passes, `lift/ppu/pin_series.py
   --compare` rebuilds each carried tree from the base and finds every listed file the same (files a patch creates
   included), each carried `LICENSE` is the base's, and the series replays on the base. The pin tools run as they do
   from the command line, and both a zero exit and their own OK line are needed. A base that does not verify makes the
   report invalid (exit 2); the per-lifter results are still recorded.
2. **The paths.** Every path either lifter lists (its `files.txt`, plus `LICENSE`) is compared between the base and
   the candidate: `unchanged`, `changed`, `added`, `missing` or `created` (absent from both commits; a patch of the
   series creates it). A `missing` path (reason `missing_input`) and a changed or missing `LICENSE` (`license_changed`
   for a change: the licence is a pinned carried file) make the candidate incompatible. A path the candidate's tree
   lists but whose object cannot be read is an infrastructure error (exit 2), not a missing path. Paths no lifter lists
   are not read.
3. **The replay.** Each lifter's whole series, in order, on the candidate's listed files, in a clean temporary folder
   per lifter, with pin_series.py's patch functions (its `git apply` command, which the tests hold equal, run here
   under the time limit). After the first patch that fails, the rest are `not_run`;
   the other lifter still runs. A failed patch that applies in reverse gets `"hint": "reverse_applies"`: the
   candidate may already hold that change. It is a hint for review only; the patch still counts as failed.

## The report

Schema `loom.upstream-check/1`, sorted keys, no timestamps, absolute paths or git message text: the same inputs give
the same bytes in any folder.

| Key | What |
|---|---|
| `base`, `candidate` | The two full commit ids |
| `base_verified`, `base_checks` | Per lifter: `pinned` and `compare` (`ok`, `exit`, counts), `license`, `replay` |
| `paths` | `{path, cpus, class}` for every listed path, sorted by path |
| `path_problems` | `{path, class, reason}` for each missing path and a changed LICENSE |
| `cpus` | Per lifter: `total`, `applied`, `failed`, `not_run`, `no_lifter_file`, `first`, `reason` (`patch_failed`, `missing_input`, `not_created` or null), `missing`, `not_created`, and `patches` in series order (`name`, `status`, optional `hint`) |
| `first_failure` | `{cpu, patch, path, reason}`: the first lifter that failed, else the first path problem, or null |
| `verdict`, `errors` | `compatible`, `incompatible` or `invalid`; the reasons an input was invalid |

## Checks

    python3 -m unittest discover -s lift/upstream

The tests build a tiny ps3recomp-like git repository and a Loom tree whose records are made by Loom's own pin tools,
then check: an unchanged candidate, an unrelated change, a dependent patch pair (the second is `not_run`), a
reverse-applicable patch (a hint only), an absent object and names that are not full ids (exit 2), a file the series
creates (`created`, then `added` when upstream adds it), a missing input, a corrupted pin, a carried tree that differs
from the rebuild while its pin agrees, base pins that disagree, the same patch file name in both series, a failure in
one lifter only, a missing and a changed LICENSE, an unreadable object (exit 2), an exported `GIT_DIR` and
`GIT_WORK_TREE`, a caller's `GIT_ALLOW_PROTOCOL=file`, a caller's global config allowing the file protocol (each gives
the same report bytes), the exact git environment every child gets, an unexpected exception (`UPSTREAM ERROR`,
no report), a pin_series.py that does not load, tool output that is not UTF-8, outputs inside either tree, inside a
linked worktree's main checkout or inside this checkout (refused), a checkout whose `.git` git cannot read (`UPSTREAM
INVALID`, no report), trees git treats as another user's (`GIT_TEST_ASSUME_DIFFERENT_OWNER`: the listed trees are
read, an unlisted one is refused as dubious), a temporary folder inside a tree (refused), case folding by platform,
a pin tool that hangs with a child (exit 2 within the shortened limit, neither process left) and one that made a
temporary folder (nothing left in the caller's `TMPDIR`), a KeyboardInterrupt while a tool hangs and a SIGTERM or
SIGHUP to the check run as its own process (exit 2, neither process left, no report), a second SIGTERM while a tool
that ignores SIGTERM is being stopped (neither process left), a signal the moment a child exists (stopped, the
caller's handler back in place), a stand-in for a child that
outlives SIGKILL (reported, no unbounded wait, also with two SIGTERMs during the stop), `git apply`'s command equal to
pin_series.py's, the command line and its log, the adapters on both exit codes, and two runs in unrelated folders
giving identical JSON bytes. Every run checks that no byte and no git status changed in either tree. Two planted
faults were caught: a verdict that reads compatible after a failed patch or a path problem failed 12 tests, and a
replay that goes on after the first failure instead of `not_run` failed 4.

Standard library only, with subprocess argument lists, pathlib and tempfile, so it runs on Windows as well.

**Origin:** written for Loom.
