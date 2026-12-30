# ci/check: the flake's checks without Nix

`check.py` runs the same suites as `nix flake check ./nix`, with the toolchain from
[`localbuild/toolchain`](../../localbuild/toolchain) and the system's X server, Mesa and helpers.

```sh
eval "$(python3 localbuild/toolchain/toolchain.py env)"
python3 ci/check/check.py              # all checks: PASS, SKIP or FAIL per check, then one verdict line
python3 ci/check/check.py --list       # each check and what it needs
python3 ci/check/check.py gdext sample # some checks
```

As in the flake, each check runs in a fresh copy of the tracked files (and new files not ignored by git) with a
private `HOME` and cache folders. A failed check keeps its work folder and prints the log's path; `--keep` keeps all.
A check whose tools or variables are missing fails at once and names them. A suite that skips itself (exit 77; the
sandbox suite does where user namespaces are unavailable, for example in some containers) is reported `SKIP`.

[`checks.json`](checks.json) is the list. `test_check.py` reads `nix/flake.nix` and fails when the two name
different checks or run different commands, so a new check in the flake has to be added here too, with the tools
it needs.

## A check that a machine cannot run
In the flake, a check named in `mayNotRun` (only `sandbox`) goes through [`may_not_run.sh`](may_not_run.sh). When it
exits 77 and its one line of output is `NAME: REASON; skipped`, its output in the store says `NOT RUN: REASON` and
`nix flake check` goes on. [`ci/runner`](../runner) names it in the result line. Every other failure, an exit 77 after
other output included, fails the check, and so does a skip in any other check. `test_may_not_run.py` has the cases.
The sandbox check itself says "skipped" only when bwrap starts and the kernel refuses a user namespace; a missing or
broken bwrap fails it.

[`sandbox_at_commit.sh`](sandbox_at_commit.sh) runs that check on a machine that can, for exactly the commit that is
checked out, and prints the line CI's rule asks for. A tree with changes and a skipped check are errors.
