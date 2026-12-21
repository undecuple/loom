"""compare_pad.py against a synthetic C player, and port_pad.gd's state stream against hand-built expectations.

Needs godot and a C compiler (the flake's pad check); skipped without them."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import compare_pad  # noqa: E402

GODOT = shutil.which("godot")
CC = shutil.which(os.environ.get("CC", "clang")) or shutil.which("cc")
SCHEDULES = {
    "buttons.txt": "0:0x4000 0:0x4000 0:0x0008  # repeats wait for the release\n2.5:0x0001/0.5\t4:0x0010\n",
    "sticks.txt": "0:0,-1,1,0/3 1:0.5,0,0,0,0.5,0.4/1\n6:0,0,0,0,0,1/0.5 6:0x0800\n",
}


@unittest.skipUnless(GODOT and CC, "needs godot and a C compiler")
class Pad(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = []
        for name, text in SCHEDULES.items():
            (self.root/name).write_text(text)
            self.paths.append(self.root/name)

    def compare(self, player=HERE/"synthetic_player.c", **kw):
        out = StringIO()
        with redirect_stdout(out):
            return compare_pad.compare(player, HERE/"pad_script_anchor.h", self.paths, seconds=12, cc=CC,
                                       godot=GODOT, **kw)

    def test_agreement(self):
        results = self.compare()
        self.assertEqual([r[0] for r in results], ["buttons.txt"]*2 + ["sticks.txt"]*2)
        # Worked by hand from the rules. buttons at 30 Hz: the first press 0-39, the repeat waits for its release
        # (40) and runs 41-80, 0x0008 waits one poll behind it (42-81), 0x0001 runs 75-90, 0x0010 120-159:
        # 40 + 50 + 40 = 130 active polls. sticks at 30 Hz: 0-90 (3 s, both ends) and 0x0800 180-219: 91 + 40.
        self.assertEqual([r[2:5] for r in results], [("30", "5", "130"), ("60", "5", "152"),
                                                    ("30", "4", "131"), ("60", "4", "221")])

    def test_disagreement(self):
        # One changed rule in the player (a 39-poll press) must be caught.
        changed = self.root/"player.c"
        text = (HERE/"synthetic_player.c").read_text()
        self.assertEqual(text.count("e.remaining = 40;"), 1)
        changed.write_text(text.replace("e.remaining = 40;", "e.remaining = 39;"))
        shutil.copyfile(HERE/"pad_script_anchor.h", self.root/"pad_script_anchor.h")
        with self.assertRaisesRegex(ValueError, "disagreement"):
            self.compare(changed)
        with self.assertRaises(ValueError):
            self.compare(end="/* no such mark")

    def test_packet_stream(self):
        # A button lasts 40 polls; the analog hold includes both endpoints (from rc-godot's test_port_pad.py).
        neutral = bytes((128, 128, 128, 128, 0, 0))
        button, idle = bytes((0, 64, 0)) + neutral, bytes((0, 0, 0)) + neutral
        analog = bytes((0, 1, 1, 0, 255, 128, 192, 255, 0))
        expected = button*40 + idle*20 + analog*31 + idle*(330*30-91)
        result = self.digest("0:0x4000 2:-1,1,0,0.5,1,0/1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("PAD 30 2 71 "+hashlib.sha256(expected).hexdigest(), result.stdout.splitlines())
        for text in ("0:0x4000 330:0x0008", "329:0x4000", "0:0x4000 @fs:ignored"):
            result = self.digest(text)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertNotIn("PAD 30", result.stdout)

    def test_cli(self):
        self.assertEqual(compare_pad.main(["--player", str(HERE/"synthetic_player.c"), "--rates", "45",
                                           "--header", str(HERE/"pad_script_anchor.h"), str(self.paths[0])]), 1)

    def digest(self, text):
        path = self.root/"sample.txt"
        path.write_text(text)
        folder = compare_pad.project(self.root/("project-%d" % len(list(self.root.glob("project-*")))))
        return subprocess.run([GODOT, "--headless", "--audio-driver", "Dummy", "--path", str(folder), "--script",
                               "res://pad_digest.gd", "--", str(path), "30"], timeout=60, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


if __name__ == "__main__":
    unittest.main()
