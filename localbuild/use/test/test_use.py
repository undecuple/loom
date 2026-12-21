"""Using Loom from a port without Nix: the addon install and its check, the archive bootstrap, and a submodule pin.
Synthetic repositories and archives only; no network."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import bootstrap_loom  # noqa: E402
import install_addon  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "protocol.file.allow=always",
       "-c", "init.defaultBranch=main"]


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def fake_loom(root):
    """A minimal Loom tree: VERSION, the addon (with a test folder) and this folder's scripts."""
    write(os.path.join(root, "VERSION"), "9.8.7\n")
    write(os.path.join(root, "addons/port_kit/plugin.cfg"), "[plugin]\nname=\"x\"\n")
    write(os.path.join(root, "addons/port_kit/viewer/viewer.gd"), "extends Node3D\n")
    write(os.path.join(root, "addons/port_kit/native/job.h"), "#pragma once\n")
    write(os.path.join(root, "addons/port_kit/test/check.gd"), "extends SceneTree\n")
    write(os.path.join(root, "addons/port_kit/native/test/t.cpp"), "int main(){}\n")
    os.makedirs(os.path.join(root, "localbuild/use"))
    for n in ("install_addon.py", "bootstrap_loom.py"):
        shutil.copy2(os.path.join(HERE, n), os.path.join(root, "localbuild/use", n))
    return root


def project(path):
    write(os.path.join(path, "project.godot"), "config_version=5\n")
    return path


def targz(src, path, top="loom-abc"):
    with tarfile.open(path, "w:gz") as t:
        t.add(src, arcname=top)
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Addon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-use-")
        self.loom = fake_loom(os.path.join(self.tmp, "loom"))
        self.proj = project(os.path.join(self.tmp, "proj"))
        self.dest = os.path.join(self.proj, "addons", "port_kit")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_install_leaves_tests_out_and_stamps(self):
        st = install_addon.install(self.proj, self.loom)
        self.assertEqual(sorted(st["files"]), ["native/job.h", "plugin.cfg", "viewer/viewer.gd"])
        self.assertEqual(st["loom_version"], "9.8.7")
        self.assertIsNone(st["commit"])
        self.assertEqual(install_addon.check(self.proj, self.loom), [])
        st = install_addon.install(self.proj, self.loom, with_tests=True)
        self.assertIn("test/check.gd", st["files"])
        self.assertIn("native/test/t.cpp", st["files"])
        self.assertEqual(install_addon.check(self.proj, self.loom), [])

    def test_check_catches_edits_and_new_loom(self):
        install_addon.install(self.proj, self.loom)
        write(os.path.join(self.dest, "viewer", "viewer.gd.uid"), "uid://abc\n")  # Godot's own: ignored
        self.assertEqual(install_addon.check(self.proj, self.loom), [])
        write(os.path.join(self.dest, "viewer", "viewer.gd"), "extends Node\n")
        write(os.path.join(self.dest, "mine.gd"), "x\n")
        os.unlink(os.path.join(self.dest, "native", "job.h"))
        got = install_addon.check(self.proj, self.loom)
        self.assertIn("changed in the project: viewer/viewer.gd", got)
        self.assertIn("extra: mine.gd", got)
        self.assertIn("missing: native/job.h", got)
        install_addon.install(self.proj, self.loom)
        write(os.path.join(self.loom, "addons/port_kit/viewer/new.gd"), "extends Node\n")
        got = install_addon.check(self.proj, self.loom)
        self.assertEqual(len(got), 1)
        self.assertIn("install again to update", got[0])

    def test_upgrade_keeps_uids_of_kept_files(self):
        install_addon.install(self.proj, self.loom)
        write(os.path.join(self.dest, "viewer", "viewer.gd.uid"), "uid://keep\n")
        write(os.path.join(self.dest, "plugin.cfg.uid"), "uid://gone\n")
        os.unlink(os.path.join(self.loom, "addons/port_kit/plugin.cfg"))
        install_addon.install(self.proj, self.loom)
        with open(os.path.join(self.dest, "viewer", "viewer.gd.uid")) as f:
            self.assertEqual(f.read(), "uid://keep\n")
        self.assertFalse(os.path.exists(os.path.join(self.dest, "plugin.cfg.uid")))
        self.assertFalse(os.path.exists(os.path.join(self.dest, "plugin.cfg")))

    def test_refusals(self):
        write(os.path.join(self.dest, "ours.gd"), "the port's own\n")
        with self.assertRaisesRegex(install_addon.UseError, "not installed by Loom"):
            install_addon.install(self.proj, self.loom)
        self.assertTrue(os.path.exists(os.path.join(self.dest, "ours.gd")))
        with self.assertRaisesRegex(install_addon.UseError, "no project.godot"):
            install_addon.install(os.path.join(self.tmp, "nowhere"), self.loom)
        self.assertIn("no readable", install_addon.check(os.path.join(self.tmp, "nowhere"), self.loom)[0])

    def test_the_real_addon_installs(self):
        st = install_addon.install(self.proj, ROOT)
        self.assertIn("plugin.cfg", st["files"])
        self.assertIn("plugin.gd", st["files"])
        self.assertFalse(any(f.startswith("test/") or "/test/" in f for f in st["files"]))
        with open(os.path.join(ROOT, "VERSION")) as f:
            self.assertEqual(st["loom_version"], f.read().strip())
        self.assertEqual(install_addon.check(self.proj, ROOT), [])
        with open(os.path.join(ROOT, "addons", "port_kit", "plugin.cfg")) as f:
            self.assertIn(f'version="{st["loom_version"]}"', f.read(), "plugin.cfg and VERSION disagree")


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-boot-")
        self.loom = fake_loom(os.path.join(self.tmp, "src"))
        self.archive = os.path.join(self.tmp, "loom.tar.gz")
        self.pin = {"commit": "a" * 40, "sha256": targz(self.loom, self.archive),
                    "url": "https://example.invalid/loom.tar.gz"}
        self.dest = os.path.join(self.tmp, "port", "third_party", "loom")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_offline_install_then_ready(self):
        self.assertEqual(bootstrap_loom.bootstrap(self.pin, self.dest, offline=self.archive), "installed")
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "VERSION")))
        self.assertEqual(install_addon.loom_commit(self.dest), "a" * 40)
        self.assertEqual(bootstrap_loom.bootstrap(self.pin, self.dest, offline=self.archive), "ready")

    def test_download_asks_once_and_checks_the_hash(self):
        with open(self.archive, "rb") as f:
            payload = f.read()
        asked = []
        with self.assertRaisesRegex(bootstrap_loom.PinError, "declined"):
            bootstrap_loom.bootstrap(self.pin, self.dest, confirm=lambda t: asked.append(t) or False)
        got = bootstrap_loom.bootstrap(self.pin, self.dest, confirm=lambda t: asked.append(t) or True,
                                       opener=lambda u: io.BytesIO(payload))
        self.assertEqual((got, len(asked)), ("installed", 2))
        shutil.rmtree(self.dest)
        with self.assertRaisesRegex(bootstrap_loom.PinError, "not used"):
            bootstrap_loom.bootstrap(self.pin, self.dest, confirm=lambda t: True, opener=lambda u: io.BytesIO(b"evil"))
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.dest))), [])

    def test_new_pin_replaces_only_our_own(self):
        bootstrap_loom.bootstrap(self.pin, self.dest, offline=self.archive)
        write(os.path.join(self.loom, "VERSION"), "9.8.8\n")
        newer = dict(self.pin, commit="b" * 40, sha256=targz(self.loom, self.archive))
        self.assertEqual(bootstrap_loom.bootstrap(newer, self.dest, offline=self.archive), "installed")
        with open(os.path.join(self.dest, "VERSION")) as f:
            self.assertEqual(f.read(), "9.8.8\n")
        os.unlink(os.path.join(self.dest, bootstrap_loom.STAMP))
        with self.assertRaisesRegex(bootstrap_loom.PinError, "not made by bootstrap_loom"):
            bootstrap_loom.bootstrap(self.pin, self.dest, offline=self.archive)

    def test_bad_archives_and_pins(self):
        evil = os.path.join(self.tmp, "evil.tar.gz")
        with tarfile.open(evil, "w:gz") as t:
            info = tarfile.TarInfo("loom-abc/../../escape")
            t.addfile(info, io.BytesIO(b""))
        with open(evil, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()
        with self.assertRaisesRegex(bootstrap_loom.PinError, "unsafe"):
            bootstrap_loom.bootstrap(dict(self.pin, sha256=h), self.dest, offline=evil)
        link = os.path.join(self.tmp, "link.tar.gz")
        with tarfile.open(link, "w:gz") as t:
            info = tarfile.TarInfo("loom-abc/l")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            t.addfile(info)
        with open(link, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()
        with self.assertRaisesRegex(bootstrap_loom.PinError, "unsafe"):
            bootstrap_loom.bootstrap(dict(self.pin, sha256=h), self.dest, offline=link)
        notloom = os.path.join(self.tmp, "nl")
        write(os.path.join(notloom, "README"), "x")
        nl = os.path.join(self.tmp, "nl.tar.gz")
        with self.assertRaisesRegex(bootstrap_loom.PinError, "not a Loom tree"):
            bootstrap_loom.bootstrap(dict(self.pin, sha256=targz(notloom, nl)), self.dest, offline=nl)
        pinfile = os.path.join(self.tmp, "pin.json")
        for bad in ({"commit": "abc"}, dict(self.pin, sha256="x"), dict(self.pin, url="http://x")):
            with open(pinfile, "w") as f:
                json.dump(bad, f)
            with self.assertRaises(bootstrap_loom.PinError):
                bootstrap_loom.load_pin(pinfile)
        with open(pinfile, "w") as f:
            json.dump(self.pin, f)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bootstrap_loom.main(["--pin", pinfile, "--dest", self.dest, "--offline", self.archive]), 0)


class Submodule(unittest.TestCase):
    """A port pins Loom as a git submodule at a commit, and the addon installs from it with that commit."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-sub-")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def git(self, *args, cwd):
        return subprocess.run(GIT + list(args), cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

    def test_submodule_pin(self):
        loom = fake_loom(os.path.join(self.tmp, "loom"))
        self.git("init", "-q", cwd=loom)
        self.git("add", ".", cwd=loom)
        self.git("commit", "-qm", "loom", cwd=loom)
        first = self.git("rev-parse", "HEAD", cwd=loom)
        write(os.path.join(loom, "addons/port_kit/viewer/later.gd"), "extends Node\n")
        self.git("add", ".", cwd=loom)
        self.git("commit", "-qm", "later", cwd=loom)
        port = os.path.join(self.tmp, "port")
        os.makedirs(port)
        self.git("init", "-q", cwd=port)
        self.git("submodule", "add", "-q", loom, "third_party/loom", cwd=port)
        sub = os.path.join(port, "third_party", "loom")
        self.git("checkout", "-q", first, cwd=sub)
        proj = project(os.path.join(port, "game"))
        st = install_addon.install(proj, sub)
        self.assertEqual(st["commit"], first)
        self.assertNotIn("viewer/later.gd", st["files"])
        pin = {"commit": first, "sha256": "0" * 64, "url": "https://example.invalid/x.tar.gz"}
        self.assertEqual(bootstrap_loom.state(sub, pin), "ready")
        with self.assertRaisesRegex(bootstrap_loom.PinError, "git submodule update"):
            bootstrap_loom.state(sub, dict(pin, commit="c" * 40))


if __name__ == "__main__":
    unittest.main()
