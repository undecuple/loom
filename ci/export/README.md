# ci/export: checks for a one-commit public export

A public release of Loom is one fresh commit whose tree is a fully reviewed tree of the development repository and
whose single parent is the previous public head, so the public history is one commit per release. (The first public
release was a parentless root; the check still verifies a root when no parent is given.) These two checks go with it.

## verify_export.py: the export is the reviewed tree

```sh
python3 ci/export/verify_export.py [--parent PREV] REVIEWED EXPORTED [--repo DIR]
```

Give full commit IDs from one repository that holds them all. The check passes only when the exported commit's tree
object is the reviewed commit's tree object and the exported commit's own header has exactly one `parent` line naming
`PREV` (with `--parent`), or no `parent` line (without it). It prints `verified export <commit> tree <tree> parent
<PREV>` or `verified root <commit> tree <tree>` (exit 0), or the differing paths and `EXPORT FAIL <reason>` (exit 1):
no parent, two parents or a wrong parent with `--parent`, any parent without it, or a different tree. An unknown
commit or a missing repository is bad usage (exit 2).

- A tree ID covers every tracked path, mode, blob, symlink target and submodule commit, so one changed byte, a mode
  change, a changed link target or a missing file all fail. It says nothing of untracked files, LFS payloads or
  submodule contents.
- The parent check reads the raw commit header, so a shallow clone, which shows a parented commit as a root, can't
  pass it.
- Replacement refs are ignored (`GIT_NO_REPLACE_OBJECTS=1`).
- The differing paths come from a two-endpoint diff (`git diff A B`), which needs no merge base, so two unrelated
  roots compare too.

### How a release is checked

1. **The reviewed commit.** The release tree is reviewed as one commit of the development repository, with
   `CHANGELOG.md` and `docs/changes.json` already updated in it (and `python3 ci/export/changes.py` passing). If files
   must be left out of the public tree, the filtered tree is committed and reviewed as its own commit, and that commit
   is the one compared below; it is never called equal to the unfiltered tree.
2. **The previous public head.** Fetch the public repository's `main` into the development repository and take its
   full commit ID as `PREV`.
3. **A fresh commit of the same tree on top of it**, made in the same repository with the public message and identity:

   ```sh
   exported=$(git commit-tree "$reviewed^{tree}" -p "$PREV" -m "Loom X.Y.Z")    # one parent: the previous head
   ```

4. **Verify** the full commit IDs before anything is pushed:

   ```sh
   python3 ci/export/verify_export.py --parent "$PREV" "$reviewed" "$exported"
   # verified export <commit> tree <tree> parent <PREV>
   ```

   Then scan a clean checkout of the exported commit for private wording. CI can't: the word list lies outside the
   tree ([`ci/guards`](../guards/README.md)).

   ```sh
   python3 -I ci/guards/scrub.py --root . --walk --public --allow ci/guards/scrub.allow
   ```

5. **Tag** the verified export, then push it as a fast-forward of the public `main`. Tags, signatures and a release receipt are not checked by this tool.

## changes.py: the changelog and the change index agree

```sh
python3 ci/export/changes.py
```

[`CHANGELOG.md`](../../CHANGELOG.md) names each review finding by its stable ID (such as `loom-6239108/F8`), and
[`docs/changes.json`](../../docs/changes.json) has one row per ID: status (merged, open or not addressed), the commit or
pull request (`PR #N`), the paths it touches, the test command, the must-fail control that showed the test can fail,
what a port that keeps a baseline, cache, record or report sees change, and what remains. In the changelog a fixed
finding's row names its change (the commit, or `*(PR #N)*` while the pull request is open), and a finding not yet
addressed sits under `### Not yet addressed`. The check fails when the two disagree: an ID in only one file, no
changelog row naming the finding's change, a finding on the wrong side of "Not yet addressed", a merged row whose
change is a pull request (or an open one's a commit), a fixed row without a test or a control, a missing field or a
path not in the tree. It also fails, naming the line numbers, when a release heading (`## Unreleased` or `## <version>`)
appears twice, as two merged pull requests that each add `## Unreleased` leave it, or when `## Unreleased` is not the
first release heading: merge such sections into one. Headings are read as CommonMark reads them: `##` after up to three
spaces, then one or more spaces or tabs (so `##<tab>Unreleased` counts), and nothing inside a code fence of three or
more backticks or tildes, which only a run of the same character at least as long closes. A name in brackets is the
same heading as the bare name: `## [Unreleased]` is `## Unreleased`, and `## [0.2.0] - date` is `## 0.2.0`. The last
line is `CHANGES OK` or `CHANGES FAIL`.

When a pull request in the index merges, replace its `*(PR #N)*` mark with the commit in the changelog, and set the
row's status to merged and its change to the commit in `docs/changes.json`.

**Tests:** `python3 -m unittest discover -s ci/export`: synthetic repositories built in a temporary folder (an exact
root export passes; a one-byte change, a mode-only change, a symlink target change, a missing tracked file, an equal
tree with a parent, a shallow clone of a parented export, a replacement ref and two unrelated roots fail; with `--parent`, an export on the
previous head passes, and a root, two parents, a wrong parent, a changed tree and a replacement ref fail, and an
unknown `PREV` is bad usage) and
synthetic changelog and index pairs for each kind of disagreement, plus the repository's own two files.
