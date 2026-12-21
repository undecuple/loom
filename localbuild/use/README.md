# localbuild/use: pinning Loom in a port

A port uses Loom at one fixed commit and moves to a newer one only on purpose, after its own checks pass. There are
three ways to pin it; pick one per port.

| Way | The pin | Getting Loom | Good for |
|---|---|---|---|
| **Nix flake input** | the port's `flake.lock` | `nix develop` | ports built with Nix (see [nix/README.md](../../nix/README.md)) |
| **git submodule** | the submodule's commit in the port's repository | `git clone --recursive`, or `git submodule update --init` | most ports without Nix |
| **Archive** | `loom.pin.json`: commit, SHA-256 and URL of the source archive | `python3 tools/bootstrap_loom.py` | players who download the port as an archive (a GitHub "Download ZIP" has no submodules) |

The last two need no Nix. Each pairs with [`localbuild/toolchain`](../toolchain) for the compilers and Godot.

## git submodule

```sh
git submodule add https://github.com/undecuple/loom third_party/loom
git -C third_party/loom checkout <commit>
git add third_party/loom && git commit -m "Pin Loom at <commit>"
```

## Archive

Copy [`bootstrap_loom.py`](bootstrap_loom.py) into the port (it is one file with no dependencies) and add a pin:

```json
{"commit": "<40 hex>", "sha256": "<64 hex>",
 "url": "https://github.com/undecuple/loom/archive/<commit>.tar.gz"}
```

`sha256` is the archive's hash (`curl -L URL | sha256sum`). The port's build runs
`python3 tools/bootstrap_loom.py --pin loom.pin.json --dest third_party/loom` first. It downloads after one
confirmation (or takes `--offline FILE`), refuses an archive whose hash differs, and does nothing when the pinned
Loom is already there. If `third_party/loom` is a submodule checkout instead, it checks the commit and uses it, so
one build script serves both ways.

## The Godot addon

```sh
python3 third_party/loom/localbuild/use/install_addon.py game/          # into game/addons/port_kit
python3 third_party/loom/localbuild/use/install_addon.py game/ --check  # in the port's CI
```

`install_addon.py` copies `addons/port_kit` (without its tests) into the port's Godot project, with a stamp
(`.loom-addon.json`) that records Loom's version, the commit and every file's hash. `--check` fails when the copy
was edited in the port or no longer matches the pinned Loom, so a Loom upgrade is always a deliberate reinstall. An
`addons/port_kit` folder without the stamp is refused, never replaced. Godot's own `.uid` files are kept across a
reinstall.

Godot lists the addon under Project Settings > Plugins with Loom's version (`plugin.cfg`). Enabling it is
optional: it adds nothing to the editor, and its scenes and scripts work either way.

## The rest of Loom

- **GDExtension:** `cmake -S third_party/loom/localbuild/gdext ...` (see [localbuild/gdext](../gdext)).
- **Python tools:** run them in place (`python3 third_party/loom/pack/inputs/check.py ...`). They use the standard
  library only, so there is nothing to install.
- **The version:** [`VERSION`](../../VERSION) at Loom's root; `plugin.cfg` carries the same number (a test checks).

## Tests

`test/test_use.py`: the addon install, its stamp and check, refusals, `.uid` files kept across an upgrade, the real
addon; the archive bootstrap (offline, download with one confirmation, wrong hash, unsafe archives, a new pin,
foreign folders, bad pin files); and a port pinning a synthetic Loom as a git submodule at an older commit. No
network.
