# localbuild/repin: what a newer Loom changes for a port

Before a port moves its Loom pin, `repin.py` runs the port's own gates twice, once against the Loom it uses now and
once against a candidate (a worktree or any folder holding a Loom checkout), and prints every verdict and count that
changes:

```sh
python3 localbuild/repin/repin.py --config local/repin.json --current third_party/loom \
    --candidate ../loom-next [--candidate ../loom-other] [--timeout 1800] [--json local/repin-report.json]
```

```
lift gate: OK -> FAIL (counts.gap fixup:direct 0 -> 25, gate.failures 0 -> 1)
jobs: OK (counts.native_gated 41 -> 43)
REPIN CHANGED 2 of 3 gate runs
```

**The port's config** (schema `loom.repin-config/1`) names each gate, its command and, optionally, the JSON result it
writes:

```json
{"schema": "loom.repin-config/1",
 "gates": [{"name": "lift gate",
            "argv": ["python3", "{loom}/lift/ppu/lift_coverage.py", "--json", "local/repin/lift.json", "..."],
            "result": "local/repin/lift.json",
            "fields": ["counts.gap fixup:direct", "gate.failures"]}]}
```

- `argv` runs with no shell, in the config's folder, stdin closed, under `--timeout`. `LOOM`, `LOOM_ROOT` and
  `PORT_KIT` are set to the Loom under test, so an exported one can't point both runs at the same Loom; a
  `PYTHONPATH` naming a folder inside either Loom (a relative entry read from the config's folder, where the gate
  runs) is refused. Every `{loom}` is replaced; a gate that never uses it
  is refused, since both runs would be the same.
- **Nothing a gate starts outlives it,** so nothing one run started can change the next run's result:
  - POSIX: the gate runs in a session of its own. When it ends or times out, its group gets SIGTERM, then SIGKILL
    after 2 s. A gate that exits and leaves anything running fails, and what it left is stopped.
  - Linux adds two things. repin is a child subreaper while it runs, so a descendant that moved to a session or
    group of its own (`setsid`, `setpgid`) is reparented to repin, found and stopped the same way. And the gate's
    own process is reaped only once its group is empty, so its group id can't be reused meanwhile.
  - If anything outlives SIGKILL for 10 s, repin stops with exit 2, naming the gate, and starts no further gate.
  - SIGINT, SIGTERM or SIGHUP to repin stops the running gate the same way; repin then exits 128 + the signal (if
    something also outlived SIGKILL, it says both and still exits 128 + the signal). One that is ignored when repin
    starts stays ignored, as in other Unix programs: SIGHUP under `nohup`, SIGINT when a script starts repin with
    `&`, where only SIGTERM then stops it. A signal that comes while a gate starts, runs or is stopped is noted, and
    raised once the gate is stopped, so neither it nor a second Ctrl-C can leave a gate running; an error of repin's
    own also stops the gate before it is raised. The gate starts with the signal mask and handlers repin was started
    with, so it gets the SIGTERM and can stop its own helpers (`timeout 600 tool`). SIGCHLD is at its default while
    repin runs, even if the caller ignored it.
  - Leftovers found through the subreaper are only processes that weren't there when the gate started: repin notes
    every process (pid and start time) just before it, because start times count in clock ticks and one from just
    before the gate can share the gate's tick. So a program that calls `repin.main()` in-process keeps orphans of its
    own that were reparented to it; one the caller starts while a gate runs could still be taken for the gate's.
  - Other POSIX systems (no `/proc`, no subreaper), or a Linux where the subreaper can't be set, stop only the
    gate's process group, after its own process is reaped; a descendant in a session of its own is not seen there.
    repin prints one "leftover detection unavailable" line when that is so.
  - Windows: the gate runs in a Job Object with kill-on-close, so every process it starts, also one whose parent
    has exited, ends with the job, and a gate that exits leaving any running fails. A process started in the
    moment before the gate joins its job, or one allowed to break away, is outside it. When no job can be made,
    `taskkill /F /T` ends the gate's tree (missing processes whose parent already exited), then a plain kill if
    taskkill fails or is missing.
- `result` is read right after each run. Numbers and true/false are compared at their dotted key path, lists by their
  length. Strings, stdout and stderr never reach the report, because a gate's output can come from the game. Before
  each run an old result is renamed aside in its own folder, so a result there afterwards was written by that run,
  whatever the filesystem's timestamp resolution; a run that writes none fails ("did not rewrite its result"), and
  the old file is put back. A result path that is a folder, a symbolic link or anything else but a regular file is
  left as it is: the gate is `NOT RUN` and the line says why.
- Lists are compared by their length and entry by entry (`runs[0].failures 0 -> 25`); `fields` names every entry's key
  at once as `runs[].failures`. At most 40 changes are printed for one gate; the report holds them all.
- **State words count too,** whatever the exit code. In each string, and for a gate without a `result` in everything it
  prints (shown as `(output)`), repin counts PASS (`pass`, `passed`, `ok`, `success`, `succeeded`), SKIP (`skip`,
  `skipped`) and FAIL (`fail`, `failed`, `failure`, `error`, `not ok`), each with its number: `0 failed, 12 passed` is
  PASS 12. The strings in a list share the path `<list>[]`. Nothing else of the text is kept.
  - Any difference is a change. Less PASS, or more SKIP or FAIL, also prints `WARNING lift gate: status said PASS 12,
    now SKIP 12`.
  - A SKIP on both sides prints `SKIPPED lift gate: (output) says SKIP on both sides (current SKIP 1; candidate SKIP
    1)` and is never "no changes": nothing was checked there.
  - A gate whose output says these words differently on every run needs a `result`.
- `fields` lists the key paths the report may name. Keys can come from the game as easily as strings can (a count
  per function name), so every other path is shown as `#` and a keyed hash (`#3fa9c1e07b2d 2 -> 3`). The key is new
  on every run of repin: the current and candidate runs of one report line up, but a hash can't be looked up in a
  list of names or matched across reports.

**Verdicts:** `OK` (exit 0), `FAIL` (exit N), `CRASH (signal N)`, `TIMEOUT` or `NOT RUN` (it could not start, an
argument holds a NUL byte, or its result path is refused). A crash, a timeout, a gate that didn't start or left
processes behind, or a missing or unreadable result, on either side, is reported as `FAILED` with its reason, never
as unchanged. A change that the short form would hide is shown in full: `FAIL (exit 1) -> FAIL (exit 2)`, floats
with every digit (`0.1 -> 0.10000001`), and `true` apart from `1`. A gate failing the same way on both sides prints
`lift gate: FAIL (exit 1) on both, unchanged (failing on both)` and is not "no changes". The last line is `REPIN NO
CHANGES <n> gate runs`, `REPIN CHANGED <k> of <n> gate runs`, `REPIN FAILING ON BOTH <k> of <n> gate runs`, `REPIN
SKIPPED ON BOTH <k> of <n> gate runs` or `REPIN FAILED <k> of <n> gate runs`, whichever is worst, followed by `; with a
warning: N`, `; failing on both: N` and `; skipped on both: N` when there are such gates. Exit 0 only when nothing
changed and nothing fails or skips, 1 when something changed, a run failed or a gate fails or skips on both sides, 2 on
bad usage (a missing folder or config, a bad config, a refused report path or `PYTHONPATH`) or when a gate's processes
outlive SIGKILL, 128 + N when stopped by signal N.

`--json` writes the same as `loom.repin-report/1` (verdicts, exit codes, counts and the changed fields; candidates by
their folder's name, no paths). The counts can come from the game, so a path git tracks, or one inside a work tree
that git doesn't ignore, is refused, as for repro's fingerprints. The tool only reads the Loom folders: it never
checks them out or writes into them. The port's gates write where its config says, which should be its own ignored
folder.

**Tests:** `python3 -m unittest discover -s localbuild/repin`: two synthetic Loom folders with a fake gate script (an
unchanged port, a gate flipping OK -> FAIL, a count moving under the same verdict, a crash, a timeout, a result not
rewritten, several candidates, strings and output kept out, a missing candidate, bad configs, a tracked report path),
and: a gate that forks a child and times out, or exits and leaves the child running, leaves no process; a name
planted in a key never reaches the output or the report, yet its change is reported by hash; a gate failing on both
sides is not "no changes"; `FAIL (exit 1) -> FAIL (exit 2)`, `0.1 -> 0.10000001` and `1 -> true` are shown; repin
interrupted by SIGTERM, SIGINT or SIGHUP leaves no gate running; a gate gets SIGTERM when stopped and can stop its
own helper with SIGTERM; a signal during the stop's grace period still leaves no gate; something outliving SIGKILL
during an interrupt keeps exit 128 + N and says both; a caller's own orphan is left alone, also one that started in
the gate's clock tick (where a gate's own leftover is still found); a missing subreaper is said once; a caller that
ignores SIGCHLD still gets results; a relative `PYTHONPATH` is read from the config's folder; an identical
rewrite within one timestamp tick counts and an unwritten result is put back; a descendant that calls `setsid`
fails the gate and is stopped; the gate's group is stopped while its own process is still an unreaped
zombie; something outliving SIGKILL (simulated) stops repin with exit 2 before the next gate; an exported `LOOM_ROOT`
and `PORT_KIT` can't merge the two runs, and a `PYTHONPATH` inside a Loom is refused; a NUL in an argument is `NOT
RUN`; a rewrite keeping the old time and size is seen; on Windows (mocked) the kernel32 calls are declared, the gate
joins a kill-on-close job that ends what it left, an interrupt ends the job, and without a job `taskkill /F /T /PID`
is called, then a kill when taskkill is missing. Also: a signal at every line repin executes around a gate leaves no
process and no set-aside file; a process elsewhere on the machine whose name isn't UTF-8 changes nothing; an error
inside the stop itself still ends the gate; `0 failed, 12 passed` going to `0 failed, 12 skipped` warns, in a field, in
a list and in the output of a gate without a result; a skip on both sides has its own line; a count inside a list is
compared; a result path that is a folder, a link or a named pipe is refused and left alone, and a named pipe written as
the result fails at once; a signal ignored at the start stays ignored.
