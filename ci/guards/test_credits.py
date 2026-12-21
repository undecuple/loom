"""credits.py: the repository agrees with its CREDITS.md, and each kind of disagreement fails (negative controls)."""
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import credits  # noqa: E402

REPO = os.path.dirname(os.path.dirname(HERE))
C = "Copy" + "right"
SPDX = "SPDX-License-" + "Identifier"


class Credits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="credits-test-")
        os.makedirs(os.path.join(self.tmp, "native"))
        self.write("CREDITS.md", "# Credits\n\n## Demo\n- **Ported files:**\n")
        self.write("native/own.cpp", "// This repository's own file: no header.\n")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, rel, text, mode="w"):
        with open(os.path.join(self.tmp, rel), mode, encoding="utf-8") as stream:
            stream.write(text)

    def problems(self):
        return " ".join(credits.check(self.tmp))

    def test_repository_agrees(self):
        if not os.path.isfile(os.path.join(REPO, "README.md")):
            self.skipTest("not a full checkout (the flake check gates the whole tree with credits.py itself)")
        self.assertEqual(credits.check(REPO), [])

    def test_clean_tree(self):
        self.assertEqual(credits.check(self.tmp), [])

    def test_listed_mit_file_passes(self):
        self.write("native/ported.cpp", f"// {C} (c) 2026 Someone\n// {SPDX}: MIT\n")
        self.write("CREDITS.md", "  - `native/ported.cpp`: MIT, from `src/mesh.cpp`\n", "a")
        self.assertEqual(credits.check(self.tmp), [])

    def test_unlisted_header_fails(self):
        self.write("native/ported.cpp", f"// {C} 2026 Someone\n")
        self.assertIn("not listed", self.problems())

    def test_gpl3_only_must_be_marked(self):
        self.write("native/ported.cpp", f"// {SPDX}: GPL-3.0-only\n")
        self.write("CREDITS.md", "  - `native/ported.cpp`: GPL-3.0-or-later, from `a.cpp`\n", "a")
        self.assertIn("mark its CREDITS.md line GPL-3.0-only", self.problems())
        self.write("CREDITS.md", "# Credits\n  - `native/ported.cpp`: GPL-3.0-only, from `a.cpp`\n")
        self.assertEqual(credits.check(self.tmp), [])

    def test_gpl3_or_later_text_is_not_only(self):
        self.write("native/ported.cpp", f"// {C} 2026 X\n// either version 3 of the License, or\n"
                                        "// (at your option) any later version.\n")
        self.write("CREDITS.md", "  - `native/ported.cpp`: GPL-3.0-or-later, from `a.cpp`\n", "a")
        self.assertEqual(credits.check(self.tmp), [])

    def test_missing_and_headerless_listed_files_fail(self):
        self.write("CREDITS.md", "  - `native/gone.cpp`: MIT, from `a.cpp`\n", "a")
        self.assertIn("missing", self.problems())
        self.write("CREDITS.md", "# Credits\n  - `native/own.cpp`: MIT, from `a.cpp`\n")
        self.assertIn("lost its original header", self.problems())

    def test_licence_must_be_allowed(self):
        self.write("native/ported.cpp", f"// {C} (c) 2026 Someone\n")
        for line in ("Apache-2.0, from `a.cpp`", "MIT-0, from `a.cpp`", "from `a.cpp`"):
            with self.subTest(line=line):
                self.write("CREDITS.md", f"# Credits\n  - `native/ported.cpp`: {line}\n")
                self.assertIn("names none of", self.problems())

    def test_prose_mentioning_copyright_is_not_a_header(self):
        self.write("README.md", "Ported files keep their copyright header and SPDX tag.\n")
        self.assertEqual(credits.check(self.tmp), [])

    def mit_repo(self):
        self.write("LICENSE", "MIT License\n\nPermission is hereby granted, free of charge\n")

    def test_gpl_credit_under_a_runtime_path_fails(self):
        self.mit_repo()
        os.makedirs(os.path.join(self.tmp, "localbuild", "gdext"))
        self.write("localbuild/gdext/ported.cpp", f"// {SPDX}: GPL-3.0-or-later\n")
        self.write("CREDITS.md", "  - `localbuild/gdext/ported.cpp`: GPL-3.0-or-later, from `a.cpp`\n", "a")
        self.assertIn("GPL code under a runtime path", self.problems())

    def test_gpl_in_a_ports_own_runtime_folder_fails(self):
        self.mit_repo()
        self.write("native/ported.cpp", f"// {SPDX}: GPL-3.0-or-later\n")
        self.write("CREDITS.md", "  - `native/ported.cpp`: GPL-3.0-or-later, from `a.cpp`\n", "a")
        self.assertIn("runtime path", " ".join(credits.check(self.tmp, credits.RUNTIME + ("native",))))

    def test_mit_credit_under_a_runtime_path_passes(self):
        self.mit_repo()
        os.makedirs(os.path.join(self.tmp, "addons", "port_kit"))
        self.write("addons/port_kit/ported.gd", f"# {C} (c) 2026 Someone\n# {SPDX}: MIT\n")
        self.write("CREDITS.md", "  - `addons/port_kit/ported.gd`: MIT, from `a.gd`\n", "a")
        self.assertEqual(credits.check(self.tmp), [])

    def test_gpl_tool_needs_its_own_gpl_licence(self):
        self.mit_repo()
        os.makedirs(os.path.join(self.tmp, "tools", "conv", "src"))
        self.write("tools/conv/src/read.py", f"# {SPDX}: GPL-3.0-or-later\n")
        self.write("CREDITS.md", "  - `tools/conv/src/read.py`: GPL-3.0-or-later, from `read.py`\n", "a")
        self.assertIn("own GPL licence file", self.problems())
        self.write("tools/conv/LICENSE", "MIT License\n")
        self.assertIn("own GPL licence file", self.problems())
        self.write("tools/conv/LICENSE", "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n")
        self.assertEqual(credits.check(self.tmp), [])

    def test_a_gpl_repository_is_exempt(self):
        self.write("LICENSE", "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n")
        os.makedirs(os.path.join(self.tmp, "addons", "port_kit"))
        self.write("addons/port_kit/ported.gd", f"# {SPDX}: GPL-3.0-or-later\n")
        self.write("CREDITS.md", "  - `addons/port_kit/ported.gd`: GPL-3.0-or-later, from `a.gd`\n", "a")
        self.assertEqual(credits.check(self.tmp), [])

    def test_art_needs_a_credit_line(self):
        os.makedirs(os.path.join(self.tmp, "addons", "ui"))
        self.write("addons/ui/logo.png", "\x89PNG fake")
        self.write("addons/ui/Font.TTF", "fake font")
        text = self.problems()
        self.assertIn("addons/ui/logo.png: an image or font with no CREDITS.md line", text)
        self.assertIn("addons/ui/Font.TTF: an image or font", text)
        self.write("CREDITS.md", "\n## Godot logo\n- **Ported files:**\n"
                   "  - `addons/ui/logo.png`: CC-BY-4.0, from https://godotengine.org/press (Andrea Calabró)\n"
                   "  - `addons/ui/Font.TTF`: MIT, from this repository\n", "a")
        self.assertEqual(self.problems(), "")                     # art needs no header

    def test_art_licence_and_source_are_checked(self):
        os.makedirs(os.path.join(self.tmp, "art"))
        for name in ("a.png", "b.svg", "c.woff2"):
            self.write(f"art/{name}", "x")
        self.write("CREDITS.md", "\n## Art\n- **Ported files:**\n"
                   "  - `art/a.png`: CC-BY-SA-4.0, from somewhere\n"
                   "  - `art/b.svg`: CC-BY-4.0\n"
                   "  - `art/c.woff2`: CC-BY-4.0, from the font's site\n"
                   "  - `native/own.cpp`: CC-BY-4.0, from somewhere\n", "a")
        self.write("native/own.cpp", "// " + C + " 2020 Someone\n")
        text = self.problems()
        self.assertIn("art/a.png: CREDITS.md line names none of CC-BY-4.0", text)    # CC-BY-SA is not CC-BY
        self.assertIn("art/b.svg: CREDITS.md line gives no source", text)
        self.assertNotIn("art/c.woff2", text)
        self.assertIn("native/own.cpp: CREDITS.md line names none of MIT", text)      # CC BY is for art, not code

    def test_gpl_art_under_a_runtime_path_fails(self):
        os.makedirs(os.path.join(self.tmp, "addons", "port_kit"))
        self.write("LICENSE", "MIT License\n")
        self.write("addons/port_kit/icon.png", "x")
        self.write("CREDITS.md", "\n## Art\n- `addons/port_kit/icon.png`: GPL-3.0-or-later, from a GPL game\n", "a")
        self.assertIn("GPL code under a runtime path", self.problems())

    def test_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(credits.main(["--root", self.tmp]), 0)
            self.write("native/ported.cpp", f"// {C} 2026 Someone\n")
            self.assertEqual(credits.main(["--root", self.tmp]), 1)
            self.assertEqual(credits.main(["--root", os.path.join(self.tmp, "none")]), 2)
        self.assertIn("CREDITS native/ported.cpp", out.getvalue())


if __name__ == "__main__":
    unittest.main()
