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
