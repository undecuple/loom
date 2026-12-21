# Outside code and references

Outside repositories may be used as format references, and their code may be ported with credit. This applies to Loom as well as Spindle. Loom is MIT (`LICENSE`); Spindle stays GPL-3.0-or-later.

**Credits:** every outside project gets a section in [CREDITS.md](../CREDITS.md), with its name, URL, licence and what was used. Every ported file is listed there.

**Licence headers:**
- A ported file keeps the original copyright and licence header, unchanged, above any note about what changed.
- This repository's own files carry no copyright header, so a header always marks outside code.

**Licences:**
- MIT and GPL-3.0-or-later sources are fine.
- A GPL-3.0-only source is allowed, but the file then stays GPL-3.0-only, and its CREDITS.md line must say so.
- Any other licence needs the maintainers' decision first.

**Where GPL code may go:** **never into the game runtime.**
- GPL-sourced code never goes under `addons/port_kit/` or `localbuild/gdext/`, or into anything else compiled into a game library (a port's own extension sources included).
- It may only live in a separate build-time tool, in its own folder with its own GPL licence file (`LICENSE` or `COPYING`), which runs on the player's machine and is never linked into the game.
- MIT and other permissive sources may go anywhere, credited here.

**Art and fonts:**
- CC BY 4.0 art, such as the Godot logo, may come in. Each piece gets its own line in CREDITS.md with its licence and source: ``- `path`: CC-BY-4.0, from SOURCE (author)``.
- This repository's own images and fonts are listed too: ``- `path`: MIT, from this repository``.
- **Game art and game branding never come in**, whatever their licence. That includes extracted textures, logos, wordmarks and title art. The check can't tell those apart from other art, so the reviewer must.
- An art file needs no header. Its CREDITS.md line is the record.

**Never brought in:** game-derived catalogues or indexes from outside repositories, such as file lists, name or hash tables, or offsets taken from game data, even when their code is ported. Readers and builds work from the player's own files.

**The check:** `ci/guards/credits.py` runs in the flake check. It fails when:
- a file with a copyright or SPDX header isn't listed in CREDITS.md;
- a listed file is missing or has lost its header;
- a line names no allowed licence;
- a GPL-3.0-only file isn't marked;
- a GPL credit or GPL header points into a runtime path (`addons/port_kit/`, `localbuild/gdext/`, plus any `--runtime PATH` a port adds, such as its extension folder);
- a GPL file elsewhere isn't in a folder with its own GPL licence file;
- an image or font file (`.png`, `.jpg`, `.webp`, `.svg`, `.dds`, `.ktx`, `.ttf`, `.otf`, `.woff`, `.woff2` and similar) has no CREDITS.md line, or its line names neither CC-BY-4.0 nor a code licence, or gives no source after "from".

The GPL placement checks apply when the repository's own `LICENSE` is not the GPL; a GPL repository such as Spindle is exempt. A port can run the same script on its own tree: `python3 -I ci/guards/credits.py --root . --runtime extension`.
