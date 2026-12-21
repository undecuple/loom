"""The toolchain without Nix: probe, pinned fetch and offline bundle on fake tools and local archives (no network),
the pins file for every platform, and its agreement with nix/flake.nix."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import fetch  # noqa: E402
import toolchain  # noqa: E402
import toolprobe  # noqa: E402

FLAKE = os.path.join(ROOT, "nix", "flake.nix")
PLATFORMS = {"linux-x86_64", "linux-arm64", "windows-x86_64", "macos-arm64"}


def quiet(line):
    pass


def fake_tool(folder, name, banner):
    p = os.path.join(folder, name)
    with open(p, "w") as f:
        f.write(f"#!/bin/sh\necho '{banner}'\n")
    os.chmod(p, 0o755)
    return p


# The files a godot-cpp source tree must have for the probe to call it one (an empty file each).
CPP_LAYOUT = ("CMakeLists.txt", "binding_generator.py", "include/godot_cpp/core/defs.hpp", "src/godot.cpp",
              "gdextension/extension_api-4-7.json")


def cpp_tree(folder, files=CPP_LAYOUT):
    for rel in files:
        path = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()


def zip_with(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data, mode in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            z.writestr(info, data)
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Probe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-probe-")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_versions(self):
        fake_tool(self.tmp, "fakecc", "fakecc version 21.1.8")
        fake_tool(self.tmp, "oldcc", "oldcc version 15.0.2")
        fake_tool(self.tmp, "gd", "4.7.2.stable.official")
        fake_tool(self.tmp, "gd2", "4.6.1.stable.official")
        spec = {
            "a": {"cmd": ["fakecc"], "regex": r"version (\d+\.\d+\.\d+)", "min": "21.0"},
            "b": {"cmd": ["oldcc"], "regex": r"version (\d+\.\d+\.\d+)", "min": "21.0"},
            "c": {"cmd": ["gd"], "regex": r"^(\d+\.\d+\.\d+)", "exact": "4.7.2"},
            "d": {"cmd": ["gd2"], "regex": r"^(\d+\.\d+\.\d+)", "exact": "4.7.2"},
            "e": {"cmd": ["loom-surely-not-installed"], "min": "1.0"},
        }
        rep = toolprobe.probe(spec, [self.tmp], self.tmp)
        t = rep["tools"]
        self.assertTrue(t["a"]["ok"])
        self.assertFalse(t["b"]["ok"])
        self.assertIn("need 21.0", t["b"]["problem"])
        self.assertTrue(t["c"]["ok"])
        self.assertFalse(t["d"]["ok"])
        self.assertEqual(t["e"]["problem"], "not found")
        self.assertFalse(rep["ok"])
        self.assertGreaterEqual(rep["jobs"], 1)
        self.assertIn("MISS", toolprobe.text(rep))

    def test_jobs_from_ram(self):
        gib = 1 << 30
        self.assertEqual(toolprobe.jobs_for(32 * gib, 64), 29)
        self.assertEqual(toolprobe.jobs_for(32 * gib, 8), 8)
        self.assertEqual(toolprobe.jobs_for(2 * gib, 8), 1)

    def test_unknown_memory_uses_cpus(self):
        real = toolprobe.meminfo
        toolprobe.meminfo = lambda: {}
        try:
            rep = toolprobe.probe({}, build_dir=self.tmp)
        finally:
            toolprobe.meminfo = real
        self.assertFalse(rep["mem_known"])
        self.assertEqual(rep["jobs"], max(1, toolprobe.cpus() // 2))
        self.assertIn("RAM unknown", toolprobe.text(rep))

    def test_pinned_probe_spec(self):
        # The spec the toolchain probes with, against fake tools printing what the real ones print.
        pins = toolchain.load_pins()
        entry = pins["platforms"]["linux-x86_64"]
        fake_tool(self.tmp, "godot", "4.7.2.stable.official.6a1a5ac")
        fake_tool(self.tmp, "clang++", "clang version 21.1.8 (https://github.com/llvm/llvm-project 2078da43)")
        fake_tool(self.tmp, "cmake", "cmake version 4.4.3")
        fake_tool(self.tmp, "ninja", "1.13.2")
        rep = toolprobe.probe(toolchain.probe_spec(pins, entry), [self.tmp], self.tmp)
        self.assertTrue(rep["ok"], toolprobe.text(rep))
        fake_tool(self.tmp, "clang++", "clang version 19.1.7")
        fake_tool(self.tmp, "godot", "4.7.1.stable.official")
        rep = toolprobe.probe(toolchain.probe_spec(pins, entry), [self.tmp], self.tmp)
        self.assertFalse(rep["tools"]["clang"]["ok"])
        self.assertFalse(rep["tools"]["godot"]["ok"])


class Fetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-fetch-")
        self.bundle = os.path.join(self.tmp, "bundle")
        os.makedirs(self.bundle)
        self.root = os.path.join(self.tmp, "toolchain")
        good = zip_with(os.path.join(self.bundle, "tool.zip"), [("tool", b"#!/bin/sh\necho tool 1.2.3\n", 0o100755)])
        self.comp = {"name": "tool", "version": "1.2.3", "url": "https://example.invalid/dl/tool.zip",
                     "sha256": good, "archive": "zip", "dest": "tool", "bin": {"tool": "tool"}, "license": "MIT"}

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_offline_bundle_installs_and_links(self):
        got = fetch.fetch([self.comp], self.root, offline=self.bundle)
        self.assertEqual(got, ["tool"])
        link = os.path.join(self.root, "bin", "tool")
        self.assertTrue(os.access(link, os.X_OK))
        self.assertTrue(fetch.installed(self.comp, self.root))
        self.assertEqual(fetch.fetch([self.comp], self.root, offline=self.bundle), [])

    def test_hash_mismatch_refused(self):
        bad = dict(self.comp, sha256="0" * 64)
        with self.assertRaisesRegex(fetch.FetchError, "pins"):
            fetch.fetch([bad], self.root, offline=self.bundle)
        self.assertFalse(os.path.exists(os.path.join(self.root, "tool")))

    def test_unpinned_refused(self):
        with self.assertRaisesRegex(fetch.FetchError, "not pinned"):
            fetch.fetch([dict(self.comp, sha256="TO-FILL")], self.root, offline=self.bundle)

    def test_download_needs_confirmation_once(self):
        asked = []
        with open(os.path.join(self.bundle, "tool.zip"), "rb") as f:
            payload = f.read()
        opened = []

        def opener(url):
            opened.append(url)
            return io.BytesIO(payload)

        with self.assertRaisesRegex(fetch.FetchError, "declined"):
            fetch.fetch([self.comp], self.root, confirm=lambda t: asked.append(t) or False, opener=opener, out=quiet)
        self.assertEqual(opened, [])
        two = dict(self.comp, name="tool2", dest="tool2", bin={"tool2": "tool"})
        fetch.fetch([self.comp, two], self.root, confirm=lambda t: asked.append(t) or True, opener=opener,
                    out=quiet)
        self.assertEqual(len(asked), 2)
        self.assertIn("example.invalid", asked[1])
        self.assertIn("Loom will download", asked[1])
        self.assertEqual(len(opened), 2)

    def test_download_hash_mismatch_removes_part(self):
        with self.assertRaises(fetch.FetchError):
            fetch.fetch([self.comp], self.root, confirm=lambda t: True, opener=lambda u: io.BytesIO(b"evil"), out=quiet)
        self.assertEqual(os.listdir(os.path.join(self.root, "downloads")), [])

    def test_unsafe_archives_refused(self):
        for name, mode in (("../evil", 0o100644), ("/abs", 0o100644), ("lnk", 0o120777)):
            h = zip_with(os.path.join(self.bundle, "bad.zip"), [(name, b"x", mode)])
            c = dict(self.comp, url="https://example.invalid/bad.zip", sha256=h, dest="bad", bin={})
            with self.assertRaises(fetch.FetchError):
                fetch.fetch([c], self.root, offline=self.bundle)

    def test_tar_strip_top(self):
        path = os.path.join(self.bundle, "t.tar.gz")
        with tarfile.open(path, "w:gz") as t:
            data = b"#!/bin/sh\necho t 1.0.0\n"
            info = tarfile.TarInfo("t-1.0/bin/t")
            info.size, info.mode = len(data), 0o755
            t.addfile(info, io.BytesIO(data))
        with open(path, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()
        c = dict(self.comp, url="https://example.invalid/t.tar.gz", sha256=h, archive="tar", strip_top=True,
                 dest="t", bin={"t": "bin/t"})
        fetch.fetch([c], self.root, offline=self.bundle)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "t", "bin", "t")))

    def test_foreign_folder_not_removed(self):
        os.makedirs(os.path.join(self.root, "tool"))
        with open(os.path.join(self.root, "tool", "mine.txt"), "w") as f:
            f.write("player's file")
        with self.assertRaisesRegex(fetch.FetchError, "not made by this tool"):
            fetch.fetch([self.comp], self.root, offline=self.bundle)
        self.assertTrue(os.path.exists(os.path.join(self.root, "tool", "mine.txt")))


class Pins(unittest.TestCase):
    def setUp(self):
        self.pins = toolchain.load_pins()

    def test_every_platform_is_complete_and_pinned(self):
        self.assertEqual(set(self.pins["platforms"]), PLATFORMS)
        for plat, entry in self.pins["platforms"].items():
            names = [c["name"] for c in entry["components"] if not c.get("optional")]
            self.assertEqual(sorted(names), ["cmake", "godot", "godot-cpp", "llvm", "ninja"], plat)
            self.assertEqual(toolchain.optional_names(entry), [] if plat == "linux-arm64" else ["blender"], plat)
            for c in entry["components"]:
                self.assertTrue(c["url"].startswith("https://"), (plat, c["name"]))
                self.assertIsNotNone(fetch.pin(c), (plat, c["name"]))
                self.assertTrue(c["license"], (plat, c["name"]))
                self.assertIn(c.get("archive"), ("zip", "tar", "dmg"), (plat, c["name"]))
                self.assertEqual(c.get("archive") == "dmg", plat.startswith("macos") and c["name"] == "blender")
            tools = {t for c in entry["components"] for t in c["bin"]}
            want = {"godot", "cmake", "ninja", entry["cc"], entry["cxx"]}
            self.assertLessEqual(want, tools, plat)
            if not plat.startswith("windows"):
                self.assertIn("nm", tools, plat)
        self.assertEqual(self.pins["platforms"]["windows-x86_64"]["cxx"], "clang-cl")

    def test_versions_agree_with_each_other(self):
        for plat, entry in self.pins["platforms"].items():
            by = {c["name"]: c for c in entry["components"]}
            self.assertEqual(by["godot"]["version"], self.pins["godot_version"], plat)
            self.assertIn(self.pins["godot_version"], by["godot"]["url"], plat)
            self.assertEqual(by["llvm"]["version"].split(".")[0], self.pins["clang_major"], plat)
            self.assertIn(by["llvm"]["version"], by["llvm"]["url"], plat)
            self.assertEqual(by["godot-cpp"]["version"], self.pins["godot_cpp_commit"], plat)
            self.assertIn(self.pins["godot_cpp_commit"], by["godot-cpp"]["url"], plat)
            if "blender" in by:
                self.assertEqual(by["blender"]["version"], self.pins["blender_version"], plat)
                self.assertIn(f"blender-{self.pins['blender_version']}-", by["blender"]["url"], plat)

    def test_pins_agree_with_the_flake(self):
        with open(FLAKE) as f:
            text = f.read()

        def nix(name):
            return re.search(name + r'\s*=\s*"([^"]+)";', text).group(1)

        self.assertEqual(nix("godotVersion"), self.pins["godot_version"])
        self.assertEqual(nix("godotCppCommit"), self.pins["godot_cpp_commit"])
        self.assertEqual(nix("clangMajor"), self.pins["clang_major"])
        self.assertIn(f"llvmPackages_{self.pins['clang_major']}", text)
        with open(os.path.join(ROOT, "localbuild", "gdext", "CMakeLists.txt")) as f:
            self.assertIn(f'GODOT_CPP_COMMIT "{self.pins["godot_cpp_commit"]}"', f.read())


class Optional(unittest.TestCase):
    def test_optional_components_only_when_asked(self):
        pins = toolchain.load_pins()
        entry = pins["platforms"]["linux-x86_64"]
        self.assertNotIn("blender", [c["name"] for c in toolchain.chosen(entry)])
        self.assertIn("blender", [c["name"] for c in toolchain.chosen(entry, with_=["blender"])])
        self.assertEqual([c["name"] for c in toolchain.chosen(entry, only=["blender"])], ["blender"])
        with self.assertRaisesRegex(toolchain.Usage, "no such component"):
            toolchain.chosen(pins["platforms"]["linux-arm64"], with_=["blender"])
        spec = toolchain.probe_spec(pins, entry, ["blender"])
        self.assertEqual(spec["blender"]["exact"], "5.2.2")
        self.assertNotIn("blender", toolchain.probe_spec(pins, entry))

    def test_dmg_unpacks_only_on_macos(self):
        c = {"name": "blender"}
        with self.assertRaisesRegex(fetch.FetchError, "only on macOS"):
            fetch._unpack_dmg(c, "x.dmg", "t", system="Linux")
        calls = []
        tmp = tempfile.mkdtemp(prefix="loom-dmg-test-")
        try:
            def run(cmd, **kw):
                calls.append(cmd[0] + " " + cmd[1])
                if cmd[:2] == ["hdiutil", "attach"]:
                    os.makedirs(os.path.join(cmd[cmd.index("-mountpoint") + 1], "Blender.app"))
                return subprocess.CompletedProcess(cmd, 0)
            os.makedirs(os.path.join(tmp, "mnt"))
            fetch._unpack_dmg(c, "x.dmg", os.path.join(tmp, "out"), run=run, system="Darwin",
                              mkdtemp=lambda prefix: os.path.join(tmp, "mnt"))
            self.assertEqual(calls, ["hdiutil attach", "ditto " + os.path.join(tmp, "mnt", "Blender.app"),
                                     "hdiutil detach"])
        finally:
            shutil.rmtree(tmp)


class Commands(unittest.TestCase):
    """The command line end to end, from an offline bundle of fake components."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loom-toolchain-")
        self.bundle = os.path.join(self.tmp, "bundle")
        os.makedirs(self.bundle)
        self.root = os.path.join(self.tmp, "root")
        comps = []
        tools = {"godot": ("godot.zip", "godot", "4.7.2.stable.official"),
                 "llvm": ("llvm.zip", "bin/clang++", "clang version 21.1.8"),
                 "cmake": ("cmake.zip", "bin/cmake", "cmake version 4.4.3"),
                 "ninja": ("ninja.zip", "ninja", "1.13.2")}
        for name, (archive, rel, banner) in tools.items():
            members = [(rel, f"#!/bin/sh\necho '{banner}'\n".encode(), 0o100755)]
            if name == "llvm":
                members.append(("bin/clang", b"#!/bin/sh\necho 'clang version 21.1.8'\n", 0o100755))
            h = zip_with(os.path.join(self.bundle, archive), members)
            bins = {name if name != "llvm" else "clang++": rel}
            if name == "llvm":
                bins["clang"] = "bin/clang"
            comps.append({"name": name, "version": "x", "url": f"https://example.invalid/{archive}", "sha256": h,
                          "archive": "zip", "dest": name, "bin": bins, "license": "test"})
        h = zip_with(os.path.join(self.bundle, "cpp.zip"), [(rel, b"", 0o100644) for rel in CPP_LAYOUT])
        comps.append({"name": "godot-cpp", "version": "c0ffee", "url": "https://example.invalid/cpp.zip", "sha256": h,
                      "archive": "zip", "dest": "godot-cpp", "bin": {}, "license": "test"})
        self.pins = os.path.join(self.tmp, "pins.json")
        with open(self.pins, "w") as f:
            json.dump({"format": "loom-toolchain/1", "godot_version": "4.7.2", "clang_major": "21",
                       "godot_cpp_commit": "c0ffee", "platforms": {
                           toolchain.host_platform(): {"cc": "clang", "cxx": "clang++", "components": comps}}}, f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = toolchain.main(["--pins", self.pins, *args])
        return rc, out.getvalue(), err.getvalue()

    def test_fetch_offline_then_probe_and_env(self):
        rc, out, err = self.cli("probe", "--root", self.root)
        self.assertEqual(rc, 1, out + err)
        rc, out, err = self.cli("fetch", "--root", self.root, "--offline", self.bundle)
        self.assertEqual(rc, 0, err)
        self.assertIn("5 installed", out)
        rc, out, err = self.cli("probe", "--root", self.root)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("ok   godot-cpp c0ffee", out)
        self.assertIn("revision verified (install stamp)", out)
        rc, out, _ = self.cli("env", "--root", self.root)
        self.assertEqual(rc, 0)
        env = subprocess.run(["sh", "-c", out + '\ncommand -v clang++; echo "$PORT_GODOT_CPP $PORT_CLANG_MAJOR '
                              '$PORT_TOOLCHAIN"'], capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual(env[0], os.path.join(self.root, "bin", "clang++"))
        self.assertEqual(env[1], f"{os.path.join(self.root, 'godot-cpp')} 21 {self.root}")
        rc, out, _ = self.cli("fetch", "--root", self.root, "--offline", self.bundle)
        self.assertIn("0 installed", out)

    def test_missing_only_fetches_what_path_lacks(self):
        have = os.path.join(self.tmp, "have")
        os.makedirs(have)
        fake_tool(have, "cmake", "cmake version 4.4.3")
        fake_tool(have, "ninja", "1.13.2")
        old = os.environ["PATH"]
        os.environ["PATH"] = have  # only the fakes: a real toolchain on PATH must not count
        try:
            rc, out, err = self.cli("fetch", "--root", self.root, "--offline", self.bundle, "--missing")
        finally:
            os.environ["PATH"] = old
        self.assertEqual(rc, 0, err)
        self.assertIn("(godot, llvm, godot-cpp)", out)

    def probe_cpp(self):
        rc, out, err = self.cli("probe", "--root", self.root)
        line = next((x for x in out.splitlines() if " godot-cpp " in x), "")
        return rc, line, out + err

    def replace_cpp(self, files=()):
        """Fetch the fake toolchain, then put a godot-cpp folder of the given files in place of the installed one."""
        rc, _, err = self.cli("fetch", "--root", self.root, "--offline", self.bundle)
        self.assertEqual(rc, 0, err)
        cpp = os.path.join(self.root, "godot-cpp")
        shutil.rmtree(cpp)
        os.makedirs(cpp)
        cpp_tree(cpp, files)
        return cpp

    def test_godot_cpp_empty_folder(self):
        self.replace_cpp()
        rc, line, out = self.probe_cpp()
        self.assertEqual(rc, 1, out)
        self.assertTrue(line.strip().startswith("MISS"), line)
        self.assertIn("no CMakeLists.txt", line)

    def test_godot_cpp_placeholder_file(self):
        self.replace_cpp(["CMakeLists.txt"])                   # planted: only an empty CMakeLists.txt
        rc, line, out = self.probe_cpp()
        self.assertEqual(rc, 1, out)
        self.assertTrue(line.strip().startswith("MISS"), line)
        self.assertIn("not a godot-cpp source tree", line)
        self.assertIn("binding_generator.py", line)

    def test_godot_cpp_without_a_revision_record(self):
        self.replace_cpp(CPP_LAYOUT)                           # the right layout, but nothing says which commit
        rc, line, out = self.probe_cpp()
        self.assertEqual(rc, 1, out)
        self.assertTrue(line.strip().startswith("FAIL"), line)
        self.assertIn("revision unverified", line)
        self.assertNotIn("ok  ", line)

    def test_godot_cpp_wrong_revision(self):
        cpp = self.replace_cpp(CPP_LAYOUT)
        with open(os.path.join(cpp, fetch.STAMP), "w") as f:  # an install stamp of another commit
            json.dump({"name": "godot-cpp", "version": "deadbeef", "hash": ["sha256", "0" * 64]}, f)
        rc, line, out = self.probe_cpp()
        self.assertEqual(rc, 1, out)
        self.assertIn("revision deadbeef, not the pin", line)

    def git_checkout(self, cpp):
        git = ["git", "-C", cpp, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "fixture"], check=True)
        return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_godot_cpp_git_checkout(self):
        cpp = self.replace_cpp(CPP_LAYOUT)
        head = self.git_checkout(cpp)
        rc, line, out = self.probe_cpp()                       # the pin is c0ffee: the checkout is elsewhere
        self.assertEqual(rc, 1, out)
        self.assertIn(f"revision {head}, not the pin", line)
        with open(self.pins) as f:
            pins = json.load(f)
        pins["godot_cpp_commit"] = head
        for c in pins["platforms"][toolchain.host_platform()]["components"]:
            if c["name"] == "godot-cpp":
                c["version"] = head
        with open(self.pins, "w") as f:
            json.dump(pins, f)
        rc, line, out = self.probe_cpp()
        self.assertEqual(rc, 0, out)
        self.assertIn("revision verified (git checkout)", line)

    def test_compile_line_says_what_it_proves(self):
        # The compile check is the compiler's own; it must not read as a godot-cpp build.
        rc, _, err = self.cli("fetch", "--root", self.root, "--offline", self.bundle)
        self.assertEqual(rc, 0, err)
        real = toolchain.compile_check
        toolchain.compile_check = lambda entry, root: (True, "a C++ test program compiled, linked and ran")
        try:
            rc, out, err = self.cli("probe", "--root", self.root, "--compile")
        finally:
            toolchain.compile_check = real
        self.assertEqual(rc, 0, out + err)
        self.assertIn("godot-cpp itself is compiled by the port's build", out)

    def test_refusals(self):
        rc, _, err = self.cli("fetch", "--root", self.root, "--only", "nope", "--offline", self.bundle)
        self.assertEqual(rc, 2)
        self.assertIn("no such component", err)
        rc, _, err = self.cli("env", "--platform", "amiga-m68k")
        self.assertEqual(rc, 2)
        os.unlink(os.path.join(self.bundle, "ninja.zip"))
        rc, _, err = self.cli("fetch", "--root", self.root, "--offline", self.bundle)
        self.assertEqual(rc, 1)
        self.assertIn("not in the offline bundle", err)

    def test_env_shells(self):
        pins = toolchain.load_pins()
        win = pins["platforms"]["windows-x86_64"]
        ps = toolchain.env_lines(pins, win, "C:\\loom", "powershell")
        self.assertTrue(ps[0].startswith('$env:PATH = "C:\\loom\\bin;C:\\loom\\godot;C:\\loom\\llvm\\bin;'), ps[0])
        self.assertIn('$env:CC = "clang-cl"', ps)
        self.assertIn('$env:PORT_GODOT_CPP = "C:\\loom\\godot-cpp"', ps)
        cmd = toolchain.env_lines(pins, win, "C:\\loom", "cmd")
        self.assertTrue(cmd[0].startswith('set "PATH=C:\\loom\\bin;'))
        lin = pins["platforms"]["linux-x86_64"]
        fish = toolchain.env_lines(pins, lin, "/opt/loom", "fish")
        self.assertEqual(fish[0].split()[:4], ["set", "-gx", "PATH", "/opt/loom/bin"])
        with self.assertRaises(toolchain.Usage):
            toolchain.env_lines(pins, lin, "/opt/loom", "tcsh")

    def test_system_mesa(self):
        dri = os.path.join(self.tmp, "dri")
        os.makedirs(dri)
        icd = os.path.join(self.tmp, "lvp_icd.x86_64.json")
        self.assertEqual(toolchain.system_mesa((dri,), (icd,)), {})
        open(os.path.join(dri, "swrast_dri.so"), "w").close()
        open(icd, "w").close()
        self.assertEqual(toolchain.system_mesa(("/nonexistent", dri), (icd,)), {"PORT_MESA": dri, "PORT_VULKAN_ICD": icd})


if __name__ == "__main__":
    unittest.main()
