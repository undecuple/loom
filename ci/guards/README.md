# ci/guards

Build and CI gates for the route B ports. They run on source trees and release bundles, never inside a game.

## scrub.py: no keys, no decryption code

Route B builds start from the player's already-decrypted files. By rule, no repository or build tool holds keys or key handling. `scrub.py` fails a tree that looks like it does. It uses the standard library only.

```sh
python3 ci/guards/scrub.py                          # this work tree: git's tracked and untracked-not-ignored files
python3 ci/guards/scrub.py --root DIR --walk        # every file under DIR (an export tree, a bundle, a test copy)
python3 ci/guards/scrub.py --allow ci/scrub-allow.txt --extra ci/scrub-extra.txt
```

| Rule | Finds | Where |
|---|---|---|
| `N` | Forbidden file names: the known decryption and key-handling files of the PS3 toolchains, and any name saying it decrypts or handles licence keys | every file |
| `K` | Key identifiers: licence, console and key-file names | code and data |
| `D` | Decryption code: decrypt functions and cipher libraries | code and data |
| `C` | Key-shaped constants: exactly 32 or 64 hex digits, or 16 or more byte literals in a row | every text file |
| `W` | With `--public` only: private wording that must not reach a public tree, from a word list kept outside the tree | every text file, Markdown included, and every file path (file and folder names) |

Loom's own run (the flake's `tests` check) passes `--allow ci/guards/scrub.allow`. That file has one line: Loom's
SPU lifter patch 9000, which rewords two upstream comments and so has to quote them in its removed lines; the
entry is `removed-lines`, so the patch's added lines are still checked.

**Exemptions:**
- A 64-digit run on a line that names SHA-256, or a 32-digit run on a line that names MD5, is a hash and passes.
- Markdown gets only `N` and `C` (and `W` with `--public`), so design docs can name what was left out.
- `W` ignores case unless a pattern of the list says otherwise (`(?-i:...)`).
- Binary files are skipped.

**Exit codes:** 0 clean, 1 findings (one `SCRUB RULE PATH:LINE` line each), 2 bad usage.

**`--public`** adds rule `W`, for a tree that is or will be public. A port that vendors the guard turns it on once its
own tree is public.

**The private-word list** is never tracked: no word of it belongs in any repository, whole, split or encoded, tests
and comments included. It is a UTF-8 file with one `REGEX  # reason` per line; matching ignores case, `(?-i:...)` asks
for exact case, and blank lines and lines starting with `#` are skipped. The first of these names it:

1. `--words FILE`;
2. the variable `LOOM_PRIVATE_WORDS`;
3. `$XDG_CONFIG_HOME/loom/private-words.txt`, else `~/.config/loom/private-words.txt`.

With `--public`, the gate exits 2 and passes nothing when that file is missing or empty, has a bad line or lies inside
the scanned tree. The result line says how many patterns it used; a number lower than your list holds means a changed
list. Keep the file readable by you alone (`chmod 600`).

The flake's `tests` check runs without `--public`, as its sandbox has no list. The rule runs where the list is: by hand,
before a commit and on every export ([`ci/export`](../export/README.md), step 4).

**Per-repository files** (each line needs a reason; a line without one is an error):
- `--allow FILE`: exceptions, as `RULE PATH_GLOB  # reason` (RULE is `N`, `K`, `D`, `C` or `W`). Adding `removed-lines` after the glob limits the exception to a patch's removed lines (one `-`, not the `---` header), so whatever the patch adds is still checked; `N` takes no scope.
- `--extra FILE`: added patterns, as `RULE REGEX  # reason`, where RULE is `N`, `K` or `D` and matching ignores case. A port uses these for its own key names and for files it must never ship. By rule, no-emulation rule, that includes the frozen port's interpreter, recompiler and RSX walker sources:

  ```
  N ^spu_interpreter\.   # route B: SPU jobs are native
  N ^rsx_walker\.        # route B: graphics are hooked above the command stream
  ```

**Origin:** the rules come from kz3-godot's `port_kit/scrub.py` (b47cc78), unchanged. This copy adds the command line, the extra patterns and the tests. A port vendors this file the way it vendors `pack/inputs/check.py`.

## credits.py: outside code is credited

Checks that CREDITS.md agrees with every file's copyright header. A repository's own files carry none, so any header marks outside code that must be listed with an allowed licence. Every image and font file needs a CREDITS.md line with its licence (CC-BY-4.0 or a code licence) and source. The rules are in [docs/outside-code.md](../../docs/outside-code.md).

```sh
python3 ci/guards/credits.py [--root DIR]     # 0 agree, 1 problems (one CREDITS line each), 2 bad usage
```

Spindle uses the same rules.

## Tests

```sh
python3 -m unittest discover -s ci/guards     # 55 tests: 28 scrub, 18 credits, 9 paths/links/fixture_revision; synthetic trees only
```

**Negative controls:** each test plants one fault and requires exit 1 with the right rule on the right file:
- a key identifier in Python and in C;
- a key-shaped constant and a byte table;
- a cipher import and a decrypt function;
- four forbidden file names;
- a key in a doc;
- extra `N`, `K` and `D` patterns;
- a word of a made-up list under `--public`, in Markdown and in C, which must pass without `--public`;
- `--public` with no list, an empty one, a bad line or a list inside the tree: exit 2 and no pass.

**Also tested:**
- hashes pass, and docs may name what was left out;
- the allow file needs a reason and an extra file needs a valid regex;
- bad usage exits 2;
- git mode skips ignored files;
- under `--public`, the list's places and their order, exact-case patterns, a byte order mark, and that `W` can be
  allowed.

**Self-check:** the flake check (`nix flake check ./nix`) runs the tests and the gate over this repository. The tests build their faults from fragments, so they pass the gate too.

## paths.py: no private or generated files, by path

Fails on any path with a blocked extension (game containers and executables, extracted media, build products, saves,
logs, images), a blocked folder (`local`, `.godot`, `__pycache__`, `result`) or a `.env` part. Every part of the
path is checked, folders included, and case is ignored: `Local/a.json`, `.GODOT/x` and `x.ELF/readme.txt` are
blocked. It never opens a file. It checks git's tracked plus untracked-not-ignored files, or `--tracked` (the index only) or `--walk` (a plain
folder: a bundle, an export).

```sh
python3 ci/guards/paths.py [--root DIR] [--tracked | --walk] [--rules FILE] [--allow FILE]
```

This repository's own allow file is `ci/guards/paths.allow` (Loom's generated art); the flake's `tests` check passes it.

- `--rules FILE`: `+EXT`, `-EXT`, `+dir:NAME`, `-dir:NAME`, each with `# reason`.
- `--allow FILE`: exact paths that pass, each with `# reason`. Credited art goes here (images are blocked by default;
  see credits.py).
- Exit 0 clean, 1 findings (`PATHS 'path'`), 2 bad usage.

## links.py: relative Markdown links resolve

Every relative link in the Markdown files (git's, or the files given) must point at a file or folder inside the
tree. Web links, mail links and anchor-only links are not followed. Fenced and inline code are skipped.

## fixture_revision.py: fixtures keyed by the source tree

Prints `HEAD^{tree}` of a clean checkout (the commit goes to stderr), so two commits with the same files share
fixtures. It refuses a checkout with changes or untracked files.

**Origin:** rc-godot's `check_paths.py` (f689b45), `check_links.py` (integration 015750d) and `fixture_revision.py`
(tooling 5832fca), moved under MIT. The changes: per-repository rule and allow files replace
the hard-coded R&C art list and `tooling/` layout; links work on any Markdown file rather than README/GOAL under
`games/`; there are `--root` and `--walk` options and tests.
