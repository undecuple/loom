"""A lift with --jobs 2 is the same as one with --jobs 1, with each option (no game code or data).

With more than one job the lifter lifts functions in worker processes, and each worker gets the settings it needs
from the main process one by one. A setting that is not passed on is lost there without an error: the worker lifts
as if the option were off. Here one made-up program, with an import stub, singles moved with lfs and stfs, and one
dropped branch of each kind, is lifted with each option at --jobs 1 and at --jobs 2, and every output file must be the
same. The lifter's other inputs that change a function's text (--overrides, --setjmp, --longjmp, --insn-patches,
--names, --weak, --symbol-prefix, --site-hooks) are lifted the same way, each alone and all together. A lifter whose workers do not
get --trap-dropped must be caught.

With every option off, the lift must be the lifter's from before 3007, 3008 and 3009, byte for byte: the test takes
the three patches back out of a copy of the carried lifter (git apply -R, newest first) and lifts with each. Taking 3006 out too
leaves one difference, its own line in each import stub.
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pinned  # noqa: E402
import synth_elf  # noqa: E402
import test_dropped_trap as dropped  # noqa: E402
import test_import_stub as stub  # noqa: E402
from synth_ppc import BLR, d_form  # noqa: E402
from synth_ppc import Program  # noqa: E402

LIFTER = os.path.join(HERE, "ps3recomp", "tools", "ppu_lifter.py")
PINNED = os.path.join(HERE, "PINNED.txt")
PIN = pinned.lifter_pin(PINNED)


PATCHES = os.path.join(HERE, "patches")
STFS = d_form(52, 1, 4, 0)
TOC_STORE = b"vm_write64(ctx->gpr[1] + 0x28, ctx->gpr[2]);  /* std r2,0x28(r1) */"


def singles(p):  # lfs f1,0(r3); stfs f1,0(r4); return
    p.emit(d_form(48, 1, 3, 0), STFS, BLR)


def leaf(p):
    p.emit(BLR)


def fused(p):  # fcmpu cr0,f1,f2; bso skip; r3 = 1; skip: return: the lifter folds the compare into the branch
    p.emit((63 << 26) | (1 << 16) | (2 << 11))
    p.bc(12, 3, "fused.skip")
    p.emit(d_form(14, 3, 0, 1))
    p.label("fused.skip")
    p.emit(BLR)


def setjmp_caller(p):
    p.branch("sj", link=True)
    p.emit(BLR)


def program(folder):
    """Writes the ELF, the function list and the import list; returns the lifter's input arguments."""
    p = Program()
    p.function("stub", stub.stub)
    p.function("caller_a", stub.caller)
    p.function("singles", singles)
    p.function("sj", leaf)
    p.function("lj", leaf)
    p.function("setjmp_caller", setjmp_caller)
    p.function("fused", fused)
    for name, body in dropped.FUNCS:
        p.function(name, body)
    p.labels["nocode"] = dropped.NOCODE
    text, funcs = p.assemble()
    data = bytearray(0x2000)
    entries = {f["name"]: int(f["start"], 16) for f in funcs}
    for i in range(81):
        struct.pack_into(">II", data, 0x100 + 8 * i, entries["caller_a"], stub.TOCS["a"])
    elf = os.path.join(folder, "t.elf")
    synth_elf.make_elf(elf, [(stub.BASE, text, synth_elf.PF_R | synth_elf.PF_X),
                             (stub.DATA, bytes(data), synth_elf.PF_R | synth_elf.PF_W)])
    with open(elf, "r+b") as f:
        f.seek(24)
        f.write(struct.pack(">Q", stub.DATA + 0x100))
    with open(os.path.join(folder, "f.json"), "w") as f:
        json.dump(funcs, f)
    with open(os.path.join(folder, "imports.json"), "w") as f:
        json.dump([{"library": "lib", "nid": hex(stub.NID), "stub": hex(entries["stub"])}], f)
    with open(os.path.join(folder, "overrides.txt"), "w") as f:
        f.write(f"# the host replaces singles\n{entries['singles']:08X}\n")
    with open(os.path.join(folder, "insn.json"), "w") as f:
        json.dump({"patches": [{"addr": hex(entries["singles"] + 4), "orig": hex(STFS), "new": "0x60000000",
                                "guard": "g_test_guard"}]}, f)
    site = entries["singles"]
    with open(os.path.join(folder, "hooks.json"), "w") as f:
        json.dump({"hooks": [{"addr": hex(site), "handler": "t_site_hook", "mode": "before", "ppu_pin": PIN,
                              "code": hashlib.sha256(text[site - stub.BASE:site - stub.BASE + 4]).hexdigest()}]}, f)
    with open(os.path.join(folder, "names.json"), "w") as f:
        json.dump({hex(entries["singles"]): {"label": "singles_named"}}, f)
    global EXTRA
    EXTRA = {"overrides": (["--overrides", os.path.join(folder, "overrides.txt")], b"__lifted"),
             "setjmp": (["--setjmp", hex(entries["sj"])], b"/* --setjmp */"),
             "longjmp": (["--setjmp", hex(entries["sj"]), "--longjmp", hex(entries["lj"])], b"longjmp"),
             "insn-patches": (["--insn-patches", os.path.join(folder, "insn.json")], b"g_test_guard"),
             "site-hooks": (["--site-hooks", os.path.join(folder, "hooks.json"), "--site-hooks-pinned", PINNED],
                            b"t_site_hook(ctx)"),
             "names": (["--names", os.path.join(folder, "names.json")], b"singles_named"),
             "weak": (["--weak"], b"__attribute__((weak))"),
             "symbol-prefix": (["--symbol-prefix", "t_"], b"t_func_")}
    return [elf, "--functions", os.path.join(folder, "f.json"), "--code-end", hex(stub.BASE + len(text)),
            "--hle-stubs", os.path.join(folder, "imports.json"), "--chunks", "3"]


def lift(folder, inputs, options, jobs, lifter=LIFTER):
    """Lifts into folder/lift; returns {file name: bytes}."""
    out = os.path.join(folder, "lift")
    r = subprocess.run([sys.executable, "-I", "-B", lifter] + inputs + ["-o", out, "--jobs", str(jobs)] + options,
                       capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise AssertionError(r.stdout + r.stderr)
    files = {}
    for name in sorted(os.listdir(out)):
        with open(os.path.join(out, name), "rb") as f:
            files[name] = f.read()
    return files


OPTIONS = {"none": [], "trap-dropped": ["--trap-dropped"], "keep-nan-bits": ["--keep-nan-bits", "all"],
           "both": ["--trap-dropped", "--keep-nan-bits", "all"]}
EXTRA = {}   # the other inputs, with a text each lift must contain; program() fills it


def lifter_without(folder, numbers):
    """A copy of the carried lifter with the given patches taken back out, newest first; returns its path."""
    tools = os.path.join(folder, "tools")
    shutil.copytree(os.path.dirname(LIFTER), tools)
    for number in sorted(numbers, reverse=True):
        found = [n for n in os.listdir(PATCHES) if n.startswith(f"{number}-")]
        if len(found) != 1:
            raise AssertionError(f"patch {number}: {found}")
        r = subprocess.run(["git", "apply", "-R", "--whitespace=nowarn", os.path.join(PATCHES, found[0])],
                           cwd=folder, capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(f"patch {number} does not come back out: {r.stderr}")
    return os.path.join(tools, "ppu_lifter.py")


class Jobs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lifter-jobs-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        os.mkdir(os.path.join(self.tmp, "in"))
        self.inputs = program(os.path.join(self.tmp, "in"))

    def lifts(self, name, options, lifter=LIFTER):
        one, two = (os.path.join(self.tmp, f"{name}-j{n}") for n in (1, 2))
        os.mkdir(one)
        os.mkdir(two)
        return lift(one, self.inputs, options, 1, lifter), lift(two, self.inputs, options, 2, lifter)

    def test_every_option_lifts_the_same_with_two_jobs(self):
        for name, options in OPTIONS.items():
            with self.subTest(options=name):
                one, two = self.lifts(name, options)
                self.assertEqual(sorted(one), sorted(two))
                for file in one:
                    self.assertEqual(one[file], two[file], f"{file} differs between --jobs 1 and --jobs 2")
                text = b"".join(one.values())
                self.assertEqual(b"ps3_dropped_branch(ctx," in text, "--trap-dropped" in options)  # the premise
                self.assertEqual(b"ppu_lfs(" in text, "--keep-nan-bits" in options)
                self.assertIn(b"ps3_hle_call(", text)

    def test_the_other_inputs_lift_the_same_with_two_jobs(self):
        every = [w for options, _ in EXTRA.values() for w in options]
        for name, (options, mark) in list(EXTRA.items()) + [("all", (every + OPTIONS["both"], b""))]:
            with self.subTest(options=name):
                one, two = self.lifts(name, options)
                self.assertEqual(sorted(one), sorted(two))
                for file in one:
                    self.assertEqual(one[file], two[file], f"{file} differs between --jobs 1 and --jobs 2")
                text = b"".join(one.values())
                self.assertIn(mark, text)   # the premise: the input changed the lift
                if name == "all":
                    for _, m in EXTRA.values():
                        self.assertIn(m, text)

    @unittest.skipUnless(shutil.which("git"), "no git")
    def test_options_off_is_the_lifter_before_3007_to_3009(self):
        for name, numbers in (("old", (3007, 3008, 3009)), ("older", (3006, 3007, 3008, 3009))):
            with self.subTest(lifter=name):
                old = lifter_without(os.path.join(self.tmp, name), numbers)
                for jobs in (1, 2):
                    new_dir, old_dir = (os.path.join(self.tmp, f"{name}-{side}-j{jobs}") for side in ("new", "old"))
                    os.mkdir(new_dir)
                    os.mkdir(old_dir)
                    new_files, old_files = lift(new_dir, self.inputs, [], jobs), lift(old_dir, self.inputs, [], jobs, old)
                    self.assertEqual(sorted(new_files), sorted(old_files))
                    for file in new_files:
                        new_lines, old_lines = new_files[file].splitlines(), old_files[file].splitlines()
                        if name == "old":
                            self.assertEqual(new_files[file], old_files[file], f"{file} at --jobs {jobs}")
                            continue
                        # without 3006, each import stub loses its TOC store line and nothing else
                        extra = [ln for ln in new_lines if ln not in old_lines]
                        self.assertEqual([ln for ln in new_lines if ln.strip() != TOC_STORE], old_lines, file)
                        self.assertTrue(all(ln.strip() == TOC_STORE for ln in extra), file)
                    self.assertIn(TOC_STORE, b"".join(new_files.values()))

    def test_workers_without_the_trap_setting_are_caught(self):
        with open(LIFTER, encoding="utf-8") as f:
            text = f.read()
        handed = '    lifter.trap_dropped = _WORKER_STATE.get("trap_dropped", False)\n'
        self.assertEqual(text.count(handed), 1, "the workers' trap setting's place is gone")
        tools = os.path.join(self.tmp, "plant", "tools")
        shutil.copytree(os.path.dirname(LIFTER), tools)
        planted = os.path.join(tools, "ppu_lifter.py")
        with open(planted, "w", encoding="utf-8") as f:
            f.write(text.replace(handed, ""))
        one, two = self.lifts("plant", ["--trap-dropped"], planted)
        self.assertNotEqual([one[k] for k in sorted(one)], [two[k] for k in sorted(two)])


if __name__ == "__main__":
    unittest.main()
