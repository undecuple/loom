"""Tests for doctor.py on synthetic input folders, with the toolchain probe, the graphics probe and the disk usage
replaced (no game data, no network). The wrong-file, encrypted, missing-input, wrong-identity, missing-tool and
low-disk cases are planted faults; the report must never hold the input folders, home, user or host names or hashes.
The pins cases run on a copy of lift/ppu and lift/spu in a temporary folder (never the repository's own files), with
the real pin ids computed from their PINNED.txt; the older-pin, newer-pin, unknown-pin, no-pin, require-pinned and
changed-carried-file cases are planted, then fixed."""
import contextlib
import getpass
import io
import json
import os
import shutil
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from collections import namedtuple
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import doctor  # noqa: E402


sys.path.insert(0, os.path.join(ROOT, "lift", "ppu"))
import pinned  # noqa: E402


def record_text(kind):
    with open(os.path.join(ROOT, "lift", kind, "PINNED.txt")) as f:
        return f.read()


def real_pin(kind):
    return pinned.pin_id(record_text(kind))


def moved(kind, n):
    """A synthetic PINNED.txt text: the real one with one carried file's hash changed, so its pin id differs."""
    text = record_text(kind)
    line = next(ln for ln in text.splitlines() if ln.startswith("file "))
    return text.replace(line, line + str(n))


Usage = namedtuple("Usage", "total used free")


def fake_probe(missing=()):
    def probe(spec, *_args, **_kw):
        tools = {}
        for name in spec:
            if name in missing:
                tools[name] = {"ok": False, "need": "21.", "problem": "not found", "path": None}
            else:
                tools[name] = {"ok": True, "need": "any", "version": "1.0", "path": "/opt/tools/" + name}
        return {"ok": not missing, "tools": tools, "cpus": 8, "mem_total_gib": 16.0, "mem_avail_gib": 12.0,
                "mem_limited": False, "mem_known": True, "disk_free_gib": 100.0, "jobs": 6}
    return probe


def gpu():
    return [("ok", "Vulkan device: Test GPU (PHYSICAL_DEVICE_TYPE_DISCRETE_GPU, API 1.3, driver test)")]


class Doctor(unittest.TestCase):
    def setUp(self):
        # Fixed user and host names: the report scrubs the machine's own names as whole words, so a machine called
        # "loom" would turn the tool's name in the expected text into a placeholder.
        self.enterContext(mock.patch("getpass.getuser", return_value="player-user"))
        self.enterContext(mock.patch("socket.gethostname", return_value="player-host"))
        self.dir = tempfile.mkdtemp(prefix="doctor-test.")
        self.game = self.folder("player-game-folder", {"PS3_GAME/USRDIR/data.bin": b"level data " * 50,
                                                       "PS3_GAME/USRDIR/EBOOT.ELF": b"\x7fELF" + b"\0" * 60})
        self.dlc = self.folder("player-dlc-folder", {"dlc/pack.bin": b"dlc bytes" * 10})
        manifests = os.path.join(self.dir, "port", "manifests")
        os.makedirs(manifests)
        for name, folder in (("game", self.game), ("dlc1", self.dlc)):
            with open(os.path.join(manifests, name + ".json"), "w") as f:
                json.dump(doctor.inputs_check.make(folder, title=name), f)
        self.config = os.path.join(self.dir, "port", "doctor.json")
        self.write_config()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def folder(self, name, files):
        root = os.path.join(self.dir, name)
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "wb") as f:
                f.write(data)
        return root

    def write_config(self, **extra):
        cfg = {"schema": "loom.doctor/1", "title": "Synthetic", "disk_gib": 20,
               "inputs": [{"name": "game", "manifest": "manifests/game.json", "about": "the disc dump"},
                          {"name": "dlc1", "manifest": "manifests/dlc1.json", "required": False}]}
        cfg.update(extra)
        with open(self.config, "w") as f:
            json.dump(cfg, f)

    def run_doctor(self, *inputs, probe=None, graphics=gpu, free_gib=100, extra=()):
        argv = ["--config", self.config, "--work", self.dir] + [x for i in inputs for x in ("--input", i)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = doctor.main(argv + list(extra), probe=probe or fake_probe(), graphics=graphics,
                             usage=lambda _p: Usage(0, 0, free_gib * 2**30))
        return rc, out.getvalue()

    def assert_private(self, out):
        for secret in (self.dir, self.game, os.path.realpath(self.dir), os.path.expanduser("~")):
            self.assertNotIn(secret, out)
        self.assertNotRegex(out, r"\b[0-9a-f]{64}\b")

    def test_good_setup(self):
        report = os.path.join(self.dir, "report.json")
        rc, out = self.run_doctor(f"game={self.game}", f"dlc1={self.dlc}", extra=["--json", report])
        self.assertEqual(rc, 0, out)
        self.assertIn("DOCTOR OK", out)
        self.assertIn("ok   game (the disc dump): 2 of 2 files match", out)
        self.assertIn("ok   dlc1: 1 of 1 files match", out)
        self.assertIn("ok   disk: 100.0 GiB free where the build writes (need 20)", out)
        self.assert_private(out)
        with open(report) as f:
            doc = json.load(f)
        self.assertEqual((doc["schema"], doc["problems"]), ("loom.doctor-report/1", 0))
        self.assert_private(json.dumps(doc))

    def test_wrong_and_encrypted_files(self):
        with open(os.path.join(self.game, "PS3_GAME/USRDIR/data.bin"), "ab") as f:
            f.write(b"x")                                    # planted: a different file
        with open(os.path.join(self.game, "PS3_GAME/USRDIR/EBOOT.ELF"), "r+b") as f:
            f.write(b"SCE\0")                                # planted: still encrypted
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL game (the disc dump): 0 of 2 files match", out)
        self.assertIn("PS3_GAME/USRDIR/data.bin: size differs", out)
        self.assertIn("PS3_GAME/USRDIR/EBOOT.ELF: still an", out)
        self.assertIn("note dlc1: not supplied; optional", out)
        self.assertIn("DOCTOR FAIL 1 problem\n", out + "\n")
        self.assert_private(out)

    def test_missing_required_input_and_wrong_identity(self):
        rc, out = self.run_doctor()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL game (the disc dump): not supplied", out)
        with open(os.path.join(self.dir, "port", "manifests", "game.json")) as f:
            m = json.load(f)
        m["identity"] = {"path": "PS3_GAME/PARAM.SFO", "TITLE_ID": "XXXX00000"}   # planted: no PARAM.SFO there
        with open(os.path.join(self.dir, "port", "manifests", "game.json"), "w") as f:
            json.dump(m, f)
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL game (the disc dump): PS3_GAME/PARAM.SFO:", out)

    def test_toolchain_disk_and_graphics(self):
        rc, out = self.run_doctor(f"game={self.game}", probe=fake_probe(missing=("clang",)), free_gib=5,
                                  graphics=lambda: [("note", "Vulkan device: llvmpipe (CPU)"),
                                                    ("WARN", "Vulkan: only a CPU device")])
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL clang: not found", out)
        self.assertIn("toolchain.py fetch --missing", out)
        self.assertIn("FAIL disk: 5.0 GiB free where the build writes, the port needs 20 GiB", out)
        self.assertIn("WARN Vulkan: only a CPU device", out)
        self.assertIn("DOCTOR FAIL 2 problems", out)            # a WARN does not fail
        self.assertNotIn("/opt/tools", out)

    def test_redaction(self):
        planted = [("note", f"seen at {self.game}/x and {os.path.expanduser('~')}/y, user {getpass.getuser()}, "
                            f"host {socket.gethostname()}, {'ab' * 32}")]
        rc, out = self.run_doctor(f"game={self.game}", graphics=lambda: planted)
        self.assertEqual(rc, 0, out)
        self.assertIn("seen at <input:game>/x and <home>/y, user <user>, host <host>, <hash>", out)
        self.assert_private(out)

    def test_parse_vulkaninfo(self):
        text = ("Devices:\n========\nGPU0:\n\tapiVersion         = 1.3.280\n\tdeviceType         = "
                "PHYSICAL_DEVICE_TYPE_DISCRETE_GPU\n\tdeviceName         = Test GPU\n\tdriverName         = test\n"
                "GPU1:\n\tapiVersion         = 1.3.278\n\tdeviceType         = PHYSICAL_DEVICE_TYPE_CPU\n"
                "\tdeviceName         = llvmpipe (LLVM 21.1.0, 256 bits)\n\tdriverName         = llvmpipe\n")
        devices = doctor.parse_vulkaninfo(text)
        self.assertEqual([d["name"] for d in devices], ["Test GPU", "llvmpipe (LLVM 21.1.0, 256 bits)"])

        class R:
            returncode, stdout = 0, text
        lines = doctor.section_graphics(run=lambda *a, **k: R(), which=lambda _n: "/usr/bin/vulkaninfo")
        self.assertEqual([m for m, _ in lines], ["ok", "note"])
        R.stdout = text[text.index("GPU1"):]
        lines = doctor.section_graphics(run=lambda *a, **k: R(), which=lambda _n: "/usr/bin/vulkaninfo")
        self.assertEqual([m for m, _ in lines], ["note", "WARN"])
        lines = doctor.section_graphics(which=lambda _n: None, system="Linux", icd_dirs=())
        self.assertEqual(lines[0][0], "WARN")

    # ---- pins ----

    def make_loom(self, history=()):
        """A copy of lift/ppu and lift/spu at <dir>/loom; with history, a git repository whose commits hold each of
        those lift/ppu/PINNED.txt texts in turn, and the working tree back at the real one."""
        loom = os.path.join(self.dir, "loom")
        for kind in doctor.LIFTERS:
            shutil.copytree(os.path.join(ROOT, "lift", kind), os.path.join(loom, "lift", kind),
                            ignore=shutil.ignore_patterns("__pycache__"))
        if history:
            record = os.path.join(loom, "lift", "ppu", "PINNED.txt")
            real = record_text("ppu")

            def git(*args):
                subprocess.run(["git", "-C", loom, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args),
                               check=True, capture_output=True)
            git("init", "-q")
            for i, text in enumerate(history):
                with open(record, "w") as f:
                    f.write(text)
                git("add", "-A")
                git("commit", "-q", "-m", f"pin {i}")
            with open(record, "w") as f:
                f.write(real)
        return loom

    def write_table(self, name, rows):
        with open(os.path.join(self.dir, "port", name), "w") as f:
            f.write("# typed overrides (synthetic)\n" + "".join(r + "\n" for r in rows))

    def pins_config(self, ppu_rows, spu_rows=None):
        self.write_table("ppu-table.txt", ppu_rows)
        tables = [{"table": "ppu-table.txt", "lifter": "ppu"}]
        if spu_rows is not None:
            self.write_table("spu-table.txt", spu_rows)
            tables.append({"table": "spu-table.txt", "lifter": "spu"})
        self.write_config(loom="../loom", overrides=tables)

    def pins(self, out):
        return out.split("\npins:\n", 1)[1].split("\ngraphics:\n", 1)[0]

    def assert_pins_private(self, out):
        self.assert_private(out)
        commit = re.search(r"^toolkit (\w+)", record_text("ppu"), re.M).group(1)
        for secret in (os.path.join(self.dir, "loom"), os.path.realpath(self.dir), commit, "sha256"):
            self.assertNotIn(secret, out)
        self.assertNotRegex(out, r"[0-9a-f]{13,}")         # pins only as their 12 hex digits

    def test_pins_not_named(self):
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 0, out)
        self.assertIn("note no pin records named in the config", self.pins(out))

    def test_pins_current(self):
        ppu, spu = real_pin("ppu"), real_pin("spu")
        self.make_loom()
        self.pins_config([f"0001A2B0  # ppu-pin={ppu} a typed override",
                          f"setjmp 0001C000 status=8  # ppu-pin={ppu}"], [f"00004000  # spu-pin={spu}"])
        report = os.path.join(self.dir, "report.json")
        rc, out = self.run_doctor(f"game={self.game}", extra=["--json", report])
        self.assertEqual(rc, 0, out)
        pins = self.pins(out)
        self.assertIn(f"ok   lift/ppu: the carried lifter matches its record, lifter pin {ppu}", pins)
        self.assertIn(f"ok   lift/spu: the carried lifter matches its record, lifter pin {spu}", pins)
        self.assertIn(f"ok   overrides ppu-table.txt: 2 of 2 rows reviewed at lift/ppu's pin {ppu}", pins)
        self.assertIn(f"ok   overrides spu-table.txt: 1 of 1 rows reviewed at lift/spu's pin {spu}", pins)
        self.assert_pins_private(out)
        with open(report) as f:
            doc = json.load(f)
        self.assertEqual([x["mark"] for x in doc["sections"]["pins"]], ["ok"] * 4)
        self.assert_pins_private(json.dumps(doc))

    def test_pins_older_row(self):
        ppu, old = real_pin("ppu"), pinned.pin_id(moved("ppu", 1))
        self.make_loom(history=(moved("ppu", 1), record_text("ppu")))
        self.pins_config([f"0001A2B0  # ppu-pin={ppu}", f"0001A400  # ppu-pin={old}"])           # planted: older
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"FAIL overrides ppu-table.txt: 0x0001A400: reviewed against lifter pin {old}, older than "
                      f"lift/ppu's pin {ppu}: the build will refuse this; re-review the row at {ppu} and set "
                      f"ppu-pin={ppu}", self.pins(out))
        self.assertIn("ok   overrides ppu-table.txt: 1 of 2 rows", self.pins(out))
        self.assertIn("DOCTOR FAIL 1 problem\n", out + "\n")
        self.assert_pins_private(out)
        self.pins_config([f"0001A2B0  # ppu-pin={ppu}", f"0001A400  # ppu-pin={ppu}"])           # fixed
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 0, out)

    def test_pins_newer_unknown_and_missing(self):
        ppu, new = real_pin("ppu"), pinned.pin_id(moved("ppu", 2))
        self.make_loom(history=(record_text("ppu"), moved("ppu", 2)))   # the working tree's lifter is behind
        self.pins_config([f"0001A2B0  # ppu-pin={new}",                          # planted: newer than the lifter
                          "0001A400  # ppu-pin=0123456789ab",                    # planted: unknown
                          "0001A500  # reviewed by hand; ppu-pin=" + ppu,        # planted: the pin not first
                          "longjmp 0001A600  # no pin"])                         # planted: no pin
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 1, out)
        pins = self.pins(out)
        self.assertIn(f"FAIL overrides ppu-table.txt: 0x0001A2B0: reviewed against lifter pin {new}, newer than "
                      f"lift/ppu's pin {ppu} (is the port's Loom behind?): the build will refuse this", pins)
        self.assertIn("FAIL overrides ppu-table.txt: 0x0001A400: reviewed against lifter pin 0123456789ab, a pin "
                      "this Loom doesn't know", pins)
        self.assertIn(f"WARN overrides ppu-table.txt: 0x0001A500: no ppu-pin= (the lifter pin it was reviewed "
                      f"against); review it at {ppu}", pins)
        self.assertIn("WARN overrides ppu-table.txt: longjmp 0x0001A600: no ppu-pin=", pins)
        self.assertNotIn("ok   overrides", pins)
        self.assertIn("DOCTOR FAIL 2 problems", out)                             # a WARN does not fail
        self.assert_pins_private(out)
        with open(os.path.join(self.dir, "port", "ppu-table.txt"), "a") as f:
            f.write("# require-pinned\n")                                       # planted: pins required
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertIn("FAIL overrides ppu-table.txt: longjmp 0x0001A600: no ppu-pin=, and the table requires one: "
                      "the build will refuse this", self.pins(out))
        self.assertIn("DOCTOR FAIL 4 problems", out)
        self.pins_config([f"0001A2B0  # ppu-pin={ppu}", f"0001A400  # ppu-pin={ppu}", f"0001A500  # ppu-pin={ppu}",
                          f"longjmp 0001A600  # ppu-pin={ppu}"])                 # fixed
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 0, out)
        self.assertIn("4 of 4 rows reviewed", out)

    def test_pins_carried_lifter_changed(self):
        ppu = real_pin("ppu")
        loom = self.make_loom()
        self.pins_config([f"0001A2B0  # ppu-pin={ppu}"])
        edited = {}
        for kind, rel in (("ppu", "ps3recomp/tools/ppu_lifter.py"), ("spu", "ps3recomp/tools/spu_lifter.py")):
            path = os.path.join(loom, "lift", kind, rel)
            with open(path, "rb") as f:
                edited[path] = f.read()
            with open(path, "ab") as f:
                f.write(b"# a local edit\n")                                     # planted: a changed carried file
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 1, out)
        pins = self.pins(out)
        self.assertIn("FAIL the carried lifter differs from its pin: lift/ppu/ps3recomp/tools/ppu_lifter.py", pins)
        self.assertIn("FAIL the carried lifter differs from its pin: lift/spu/ps3recomp/tools/spu_lifter.py", pins)
        self.assertIn("DOCTOR FAIL 2 problems", out)
        self.assert_pins_private(out)
        for path, data in edited.items():                                         # fixed
            with open(path, "wb") as f:
                f.write(data)
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 0, out)

    def test_pins_missing_table_and_lifter(self):
        self.make_loom()
        shutil.rmtree(os.path.join(self.dir, "loom", "lift", "spu"))
        self.write_config(loom="../loom", overrides=["no-such-table.txt", {"table": "x.txt", "lifter": "spu"}])
        rc, out = self.run_doctor(f"game={self.game}")
        self.assertEqual(rc, 1, out)
        pins = self.pins(out)
        self.assertIn("FAIL lift/spu: not carried by this copy of Loom", pins)
        self.assertIn("FAIL overrides no-such-table.txt: can't be read (not found)", pins)
        self.assert_pins_private(out)

    def test_bad_usage(self):
        rc, out = self.run_doctor("nosuch=/x")
        self.assertEqual(rc, 2, out)
        self.write_config(schema="other")
        rc, out = self.run_doctor()
        self.assertEqual(rc, 2, out)
        self.write_config(overrides=[{"table": "t.txt", "lifter": "rsx"}])
        rc, out = self.run_doctor()
        self.assertEqual(rc, 2, out)


if __name__ == "__main__":
    unittest.main()
