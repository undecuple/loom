# Contributing to Loom

Issues and pull requests are welcome: bug reports, fixes, new build steps, native platform code, tests and docs.

The [code map](docs/code-map.md) shows where everything is and how the parts fit.

## Before you open an issue

- Say which port and title version, which part of Loom, your OS, and the exact message.
- **Never attach game files,** extracted assets, lifted code, captures of game data, keys or file hashes from your
  copy. Describe the file instead: its name, size and what the tool said about it.

## Pull requests

- **Tests:** `nix flake check ./nix` must pass. New behaviour comes with a test on synthetic data that the test
  generates itself, and a gate comes with a must-fail control (a planted fault that the gate must catch).
- **No emulation:** nothing under `addons/port_kit/native/` or `localbuild/` may interpret or emulate PPU, SPU or RSX
  code at run time. Former console code becomes native functions; graphics are hooked above the command stream.
- **No game data, ever:** no extracted assets, captures, lifted code, keys, decryption code, or catalogues taken
  from game data (file lists, name or hash tables, offsets). A title's manifest and data files live in its port,
  not here.
- **Generic only:** title-specific code stays in the port. Make a title detail a setting, an argument or a per-title
  data file.
- **Outside code:** a format reference is fine. Ported code keeps its original licence header and gets a line in
  [CREDITS.md](CREDITS.md). Only MIT-compatible sources may go into anything compiled into a game; GPL sources may
  only live in a separate build-time tool with its own licence file. Any other licence needs the maintainers first.
  Details: [docs/outside-code.md](docs/outside-code.md).
- **Docs travel with the change:** update the part's README in the same pull request.
- Keep commits focused, with plain, descriptive messages.

## Licence

By contributing you agree that your contribution is licensed under the MIT licence, as Loom is.
