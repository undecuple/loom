#!/usr/bin/env python3
"""The behaviour check's test steps (test only), run by run_test.sh:

    python3 -I -B addons/port_kit/native/test/bcheck/bcheck_suite.py WORK [--only PLANT...] [--no-plants] [--no-san]

WORK must be a new or empty folder. In order: the reference runner (bcheck_ref.py) into WORK/ref; layout_check and
test_bcheck; the gate harness in the check-switch and the production-switch build; for every unit the twin gate and
the flip, noop, lifted, poison and repeat controls in both builds; the result files' identities checked with hashlib;
fpmode carried into the result; an empty record set; the native-body contract (nm -u); every plants.tsv row on a copy
of the sources, each asserting its named check (or a pass); the twin gates under ASan and UBSan. One line per step,
then "BCHECK PASS checks=N" or "BCHECK FAIL n/N"; exit 0 only on PASS. Compiles are cached by content under WORK/obj.
"""
import ast
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", "..", "..", "..", ".."))
REL_TEST = os.path.join("addons", "port_kit", "native", "test", "bcheck")
REL_GATE = os.path.join("addons", "port_kit", "native", "bcheck")  # what a port may use: record, layout, table tools
REL_PROG = os.path.join(REL_TEST, "gate")  # the gate's programs, which only the test and a developer tool build
REL_DEVJOBS = os.path.join("addons", "port_kit", "native", "devjobs")
RUNTIME = os.path.join(REPO, "lift", "ppu", "ps3recomp", "runtime", "ppu")
GATE_SRC = ["gate/pk_bc_arena.cpp", "gate/pk_bc_compare.cpp", "gate/pk_bc_gate.cpp", "bcheck/pk_bc_layout.cpp",
            "bcheck/pk_bc_record.cpp", "gate/pk_bc_rt.cpp", "gate/pk_bc_table.cpp"]
FLAGS = ["-std=gnu++17", "-O1", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off", "-fno-fast-math"]
LIFT_FLAGS = ["-std=gnu++17", "-O1", "-w", "-ffp-contract=off", "-fno-fast-math"]
CHECK_SW = ["-DPPU_NO_INLINE_LOADS", "-DPPU_NO_INLINE_STORES", "-DPPU_VMI_DISABLE"]
# -fno-sanitize=function: the lifter's trampoline slot calls void(ppu_context*) bodies through void(*)(void*) by design.
SAN = ["-fsanitize=address,undefined", "-fno-sanitize=function", "-fno-sanitize-recover=undefined", "-fno-omit-frame-pointer"]
# The environment and files, and the worker's verdict channel (fd 3): a body that could write to a descriptor or copy
# one could forge verdicts. The fortified (_chk, _2) forms are listed with their plain names. The list is open-ended:
# it names the C library's calls, so a call through another library or a system call in inline assembly isn't seen.
CONTRACT = ("getenv", "secure_getenv",
            "fopen", "fopen64", "freopen", "freopen64", "fdopen",
            "open", "open64", "openat", "openat64", "__open_2", "__open64_2", "__openat_2", "__openat64_2",
            "write", "__write_chk", "writev", "pwrite", "pwrite64", "pwritev", "pwritev2", "pwritev64", "pwritev64v2",
            "dprintf", "vdprintf", "__dprintf_chk", "__vdprintf_chk",
            "splice", "vmsplice", "tee", "sendfile", "sendfile64", "copy_file_range",
            "dup", "dup2", "dup3", "fcntl", "fcntl64", "syscall")
CONTROLS = ("flip", "noop", "lifted", "poison", "repeat")
REF_INPUTS = [os.path.join(REL_TEST, f) for f in ("bc_programs.py", "bcheck_ref.py", "bcheck_ref_harness.cpp.in")] + \
             [os.path.join(REL_GATE, f) for f in ("pkbc_records.py", "bcheck_table.py")] + \
             [os.path.join(REL_DEVJOBS, "pkjr.py")]

# Test hook for one plant: (find, replace) pairs applied to the production-switch build's copy of the lift chunk
# only, so a change there can be told from one in both builds.
PROD_LIFT_EDITS = []

CXX = os.environ.get("CXX") or shutil.which("clang++") or "clang++"
NM = os.environ.get("NM") or shutil.which("nm") or "nm"


class Suite:
    def __init__(self, work):
        self.work = work
        self.checks = self.fails = 0
        self.obj = os.path.join(work, "obj")
        os.makedirs(self.obj, exist_ok=True)

    def ok(self, good, what):
        self.checks += 1
        if not good:
            self.fails += 1
        print(f"{'PASS' if good else 'FAIL'} {what}", flush=True)
        return good


class StepError(Exception):
    pass


def sh(cmd, what, env=None, timeout=600):
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
    if r.returncode != 0:
        raise StepError(f"{what}: exit {r.returncode}\n{(r.stdout + r.stderr)[-3000:]}")
    return r.stdout


def file_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def dir_digest(d):
    h = hashlib.sha256()
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n)
        if os.path.isfile(p) and n.endswith((".h", ".hpp", ".cpp", ".inc")):
            h.update(n.encode() + b"\0" + file_sha(p).encode())
    return h.hexdigest()


def compile_obj(suite, src, flags, incs):
    """One object, cached by the command, the source and every header in the include folders."""
    h = hashlib.sha256(json.dumps([CXX, flags, [dir_digest(i) for i in incs], file_sha(src),
                                   os.path.basename(src)]).encode()).hexdigest()
    out = os.path.join(suite.obj, h[:24] + ".o")
    if not os.path.exists(out):
        tmp = out + ".part"
        sh([CXX, *flags, *[a for i in incs for a in ("-I", i)], "-c", src, "-o", tmp], f"compile {os.path.basename(src)}")
        os.replace(tmp, out)
    return out


class Tree:
    """A source tree: the repository, or a plant's copy of the three folders the check builds from."""

    def __init__(self, root):
        self.root = root
        self.test = os.path.join(root, REL_TEST)
        self.gate = os.path.join(root, REL_GATE)
        self.devjobs = os.path.join(root, REL_DEVJOBS)
        self.prog = os.path.join(root, REL_PROG)

    def src(self, name):
        """A GATE_SRC entry's path: bcheck/<file> under REL_GATE, gate/<file> under REL_PROG."""
        where, base = name.split("/")
        return os.path.join(self.gate if where == "bcheck" else self.prog, base)

    def incs(self):
        return [self.gate, self.prog]


def run_ref(tree, out):
    r = subprocess.run([sys.executable, "-I", "-B", os.path.join(tree.test, "bcheck_ref.py"), out], capture_output=True,
                       text=True, timeout=900)
    return r.returncode, (r.stdout + r.stderr).splitlines()


def build_twins(suite, tree, ref, gen, san=False):
    return compile_obj(suite, os.path.join(tree.test, "twins.cpp"), FLAGS + CHECK_SW + (SAN if san else []),
                       [os.path.join(ref, "lift"), RUNTIME, gen])


def build_harness(suite, tree, ref, out, switches, san=False):
    """The gate harness of one switch set: {exe, rows, native, twins}."""
    os.makedirs(out, exist_ok=True)
    gen = os.path.join(out, "gen")
    lift = os.path.join(ref, "lift")
    sh([sys.executable, "-I", "-B", os.path.join(tree.gate, "bcheck_table.py"), "harness", os.path.join(ref, "functions.json"),
        os.path.join(ref, "table.json"), "--out-dir", gen], "bcheck_table.py harness")
    twins = build_twins(suite, tree, ref, gen, san)
    native = file_sha(twins)
    with open(os.path.join(gen, "native_sha.cpp"), "w") as f:
        f.write(f'extern "C" const char pkbc_native_sha256[] = "{native}";\n')
    rows = os.path.join(out, "rows.txt")
    sh([sys.executable, "-I", "-B", os.path.join(tree.gate, "bcheck_table.py"), "compile", os.path.join(ref, "table.json"),
        "-o", rows, "--native", native], "bcheck_table.py compile")
    sw = CHECK_SW if switches == "check" else []
    extra = SAN if san else []
    chunk = os.path.join(lift, "ppu_recomp_000.cpp")
    if switches == "production" and PROD_LIFT_EDITS:
        with open(chunk) as f:
            text = f.read()
        for find, repl in PROD_LIFT_EDITS:
            if text.count(find) != 1:
                raise StepError(f"PROD_LIFT_EDITS: {find!r} is not in the lift exactly once")
            text = text.replace(find, repl)
        chunk = os.path.join(gen, "ppu_recomp_000_prod.cpp")
        with open(chunk, "w") as f:
            f.write(text)
    objs = [compile_obj(suite, chunk, LIFT_FLAGS + sw + extra, [lift, RUNTIME])]
    for s in GATE_SRC:
        objs.append(compile_obj(suite, tree.src(s), FLAGS + sw + extra, [lift, RUNTIME, *tree.incs()]))
    objs.append(compile_obj(suite, os.path.join(tree.devjobs, "pk_jrec.cpp"), FLAGS + extra, [tree.devjobs]))
    objs.append(compile_obj(suite, os.path.join(gen, "bc_table.cpp"),
                            FLAGS + sw + extra + ['-DPKBC_SWITCHES="production"' if switches == "production" else "-DPKBC_SWITCHES=\"check\""],
                            [lift, RUNTIME, *tree.incs(), gen]))
    objs.append(compile_obj(suite, os.path.join(gen, "native_sha.cpp"), FLAGS + extra, []))
    objs.append(twins)
    exe = os.path.join(out, "bc_harness")
    sh([CXX, *extra, *objs, "-o", exe], "link bc_harness")
    return {"exe": exe, "rows": rows, "native": native, "twins": twins}


def build_tool(suite, tree, ref, out, main_src, gate_srcs):
    lift = os.path.join(ref, "lift")
    objs = [compile_obj(suite, main_src, FLAGS + CHECK_SW, [lift, RUNTIME, *tree.incs()])]
    objs += [compile_obj(suite, tree.src(s), FLAGS + CHECK_SW, [lift, RUNTIME, *tree.incs()]) for s in gate_srcs]
    if "bcheck/pk_bc_record.cpp" in gate_srcs:
        objs.append(compile_obj(suite, os.path.join(tree.devjobs, "pk_jrec.cpp"), FLAGS, [tree.devjobs]))
    os.makedirs(out, exist_ok=True)
    exe = os.path.join(out, os.path.splitext(os.path.basename(main_src))[0])
    sh([CXX, *objs, "-o", exe], f"link {os.path.basename(exe)}")
    return exe


def run_exe(cmd, timeout=300):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env={}, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return 124, out.splitlines() + [f"TIMEOUT the command ran past {timeout} s"]
    return r.returncode, (r.stdout + r.stderr).splitlines()


def units(ref):
    with open(os.path.join(ref, "units.txt")) as f:
        return [tuple(line.split()) for line in f if line.strip()]


def gate(h, ref, name, unit, body="twin", control=None, results=None, recdir=None, timeout=300):
    cmd = [h["exe"], "gate", unit, recdir or os.path.join(ref, "rec", name), "--table", h["rows"], "--body", body]
    if control:
        cmd += ["--control", control]
    if results:
        cmd += ["--result-dir", results]
    return run_exe(cmd, timeout=timeout)


def last(lines, prefix="CHECK"):
    for line in reversed(lines):
        if line.startswith(prefix):
            return line
    return (lines or ["(no output)"])[-1]


def caught(lines, check):
    """The first line that fails with this check name in the verdict position, or None."""
    pat = re.compile(r"^(?:(?:R|C|L) \S+ (?:DIFF|ERROR|FAIL)|FAIL|TABLE FAIL) " + re.escape(check) + r"(?:\s|$)")
    for line in lines:
        if pat.match(line):
            return line
    return None


# ---- the plants ----

def unescape(s):
    """plants.tsv's escapes: \\n a newline, \\t a tab, \\\\ a backslash."""
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), s)


def read_plants(path):
    plants, order = {}, []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 7:
                raise StepError(f"plants.tsv line {n}: {len(parts)} columns, not 7")
            name, file, find, repl, run, expect, about = parts
            if name not in plants:
                plants[name] = {"edits": [], "run": run, "expect": expect, "about": about}
                order.append(name)
            p = plants[name]
            if (run, expect) != (p["run"], p["expect"]):
                raise StepError(f"plants.tsv line {n}: rows of {name} disagree on run or expect")
            if file != "-":
                p["edits"].append((file, unescape(find), unescape(repl)))
    return [(n, plants[n]) for n in order]


def plant_tree(work, name, edits):
    root = os.path.join(work, "plants", name)
    for rel in (REL_GATE, REL_DEVJOBS, REL_TEST):
        shutil.copytree(os.path.join(REPO, rel), os.path.join(root, rel),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    os.symlink(os.path.join(REPO, "lift"), os.path.join(root, "lift"))
    for rel, find, repl in edits:
        path = os.path.join(root, rel)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if text.count(find) != 1:
            raise StepError(f"{rel}: the text to change is there {text.count(find)} times, not once: {find!r}")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace(find, repl))
    return Tree(root)


def ref_changed(tree):
    for rel in REF_INPUTS:
        if file_sha(os.path.join(tree.root, rel)) != file_sha(os.path.join(REPO, rel)):
            return True
    return False


def run_plant(suite, base_ref, name, p):
    global PROD_LIFT_EDITS
    tree = plant_tree(suite.work, name, p["edits"])
    root = tree.root
    run, expect = p["run"], p["expect"]
    lines, rc = [], 0
    saved = PROD_LIFT_EDITS
    try:
        if run == "ref":
            rc, lines = run_ref(tree, os.path.join(root, "ref"))
        else:
            ref = base_ref
            if ref_changed(tree):
                rc, lines = run_ref(tree, os.path.join(root, "ref"))
                if rc != 0:
                    return report_plant(suite, name, p, lines, rc)
                ref = os.path.join(root, "ref")
            # the production-lift plant edits only the production build's lift chunk
            hook = os.path.join(tree.test, "bcheck_suite.py")
            with open(hook) as f:
                m = re.search(r"^PROD_LIFT_EDITS = (.*)$", f.read(), re.M)
            PROD_LIFT_EDITS = ast.literal_eval(m.group(1)) if m else []
            if run == "layout":
                exe = build_tool(suite, tree, ref, os.path.join(root, "b"), os.path.join(tree.test, "layout_check.cpp"),
                                 ["bcheck/pk_bc_layout.cpp"])
                rc, lines = run_exe([exe])
            elif run == "units":
                exe = build_tool(suite, tree, ref, os.path.join(root, "b"), os.path.join(tree.test, "test_bcheck.cpp"),
                                 [s for s in GATE_SRC if s != "gate/pk_bc_gate.cpp"])
                rc, lines = run_exe([exe])
            elif run == "contract":
                h = build_harness(suite, tree, ref, os.path.join(root, "check"), "check")
                rc, lines = contract(h["twins"])
            elif run.startswith("gate:"):
                spec, _, switches = run[5:].partition("@")
                parts = spec.split(":")
                fname, control = parts[0], parts[1] if len(parts) > 1 else None
                switches = switches or "check"
                h = build_harness(suite, tree, ref, os.path.join(root, switches), switches)
                unit = dict(units(ref))[fname]
                rc, lines = gate(h, ref, fname, unit, control=control, timeout=120)
            else:
                raise StepError(f"unknown run {run}")
    except StepError as e:
        lines, rc = str(e).splitlines(), 99
    finally:
        PROD_LIFT_EDITS = saved
    return report_plant(suite, name, p, lines, rc)


def report_plant(suite, name, p, lines, rc):
    expect = p["expect"]
    if expect == "pass":
        good = rc == 0 and re.match(r"^CHECK \S+ PASS ", last(lines)) is not None
        line = last(lines)
    elif expect == "tolerant":
        line = last(lines)
        good = (rc == 0 and re.match(r"^CHECK \S+ PASS-TOLERANT ", line) is not None and
                any(re.match(r"^R \S+ TOLERANT bcheck\.float ", x) for x in lines))
    else:
        check, _, times = expect.partition("*")
        line = caught(lines, check)
        good = line is not None
        if good and times:
            recs = [x.split()[1] for x in lines if caught([x], check)]
            good = len(recs) == int(times) == len(set(recs))
            line = f"{len(recs)} records, {len(set(recs))} different: {line}"
        if not good and (not times or line is None):
            line = last(lines)
    if not good:
        print("\n".join("     " + x for x in lines[-12:]))
    suite.ok(good, f"plant {name} ({p['about']}): expect {expect}: {line}")
    return good


def contract(twins):
    out = sh([NM, "-u", twins], "nm -u")
    bad = sorted({w for line in out.splitlines() for w in line.split()[-1:] if w.lstrip("_") in CONTRACT or w in CONTRACT})
    if bad:
        return 1, [f"FAIL bcheck.contract the native bodies call {', '.join(bad)}"]
    return 0, [f"CONTRACT PASS undefined={len(out.splitlines())} none of {', '.join(CONTRACT)}"]


# ---- the suite ----

def main(argv):
    args = argv[1:]
    if not args or args[0].startswith("-"):
        print(__doc__.strip().split("\n\n")[0], file=sys.stderr)
        return 2
    work = os.path.abspath(args[0])
    only = []
    if "--only" in args:
        only = args[args.index("--only") + 1:]
    if os.path.exists(work) and os.listdir(work):
        print(f"BCHECK FAIL {work} is not empty: give the suite a new folder")
        return 2
    os.makedirs(work, exist_ok=True)
    s = Suite(work)
    try:
        return steps(s, args, only)
    except StepError as e:
        s.ok(False, f"step: {e}")
        print(f"BCHECK FAIL {s.fails}/{s.checks}")
        return 1


def steps(s, args, only):
    base = Tree(REPO)
    ref = os.path.join(s.work, "ref")
    rc, lines = run_ref(base, ref)
    if not s.ok(rc == 0, f"reference: {last(lines, 'REF')}"):
        print("\n".join(lines[-20:]))
        print(f"BCHECK FAIL {s.fails}/{s.checks}")
        return 1
    with open(os.path.join(base.test, "bcheck_ref_harness.cpp.in")) as f:
        s.ok("pk_bc" not in f.read(), "independence: the reference template names no pk_bc file")
    if not only:
        exe = build_tool(s, base, ref, os.path.join(s.work, "tools"), os.path.join(base.test, "layout_check.cpp"),
                         ["bcheck/pk_bc_layout.cpp"])
        rc, lines = run_exe([exe])
        s.ok(rc == 0, f"layout: {last(lines, 'LAYOUT')}")
        exe = build_tool(s, base, ref, os.path.join(s.work, "tools"), os.path.join(base.test, "test_bcheck.cpp"),
                         [x for x in GATE_SRC if x != "gate/pk_bc_gate.cpp"])
        rc, lines = run_exe([exe])
        if not s.ok(rc == 0, f"units: {last(lines, 'UNITS')}"):
            print("\n".join(x for x in lines if x.startswith("FAIL")))
        builds = {sw: build_harness(s, base, ref, os.path.join(s.work, sw), sw) for sw in ("check", "production")}
        s.ok(builds["check"]["native"] == builds["production"]["native"], "drift: one native object in both builds "
             f"(sha256 {builds['check']['native'][:16]}...)")
        rc, lines = contract(builds["check"]["twins"])
        s.ok(rc == 0, f"contract: {lines[0]}")
        gates(s, ref, builds)
        identities(s, ref, builds["check"])
        fpmode(s, ref, builds["check"])
    if "--no-plants" not in args:
        plants = read_plants(os.path.join(base.test, "plants.tsv"))
        names = {n for n, _ in plants}
        for n in only:
            if n not in names and not n.startswith("-"):
                raise StepError(f"no plant {n}")
        for name, p in plants:
            if only and name not in only:
                continue
            run_plant(s, ref, name, p)
    if not only and "--no-san" not in args:
        h = build_harness(s, base, ref, os.path.join(s.work, "san"), "check", san=True)
        bad = []
        for name, unit in units(ref):
            for body, control in (("twin", None), ("lifted", "lifted")):
                rc, lines = gate(h, ref, name, unit, body=body, control=control)
                if rc != 0 or any("Sanitizer" in x or "runtime error" in x for x in lines):
                    bad.append(f"{name}/{control or 'twin'}: {last(lines)}")
                    print("\n".join("     " + x for x in lines[-12:]))
        s.ok(not bad, f"ASan and UBSan: twin gates and lifted controls of {len(units(ref))} units clean" +
             (f"; {bad}" if bad else ""))
    if s.fails:
        print(f"BCHECK FAIL {s.fails}/{s.checks}")
        return 1
    print(f"BCHECK PASS checks={s.checks}")
    return 0


def gates(s, ref, builds):
    for sw, h in builds.items():
        res = os.path.join(s.work, "results", sw)
        os.makedirs(res, exist_ok=True)
        for name, unit in units(ref):
            rc, lines = gate(h, ref, name, unit, results=res)
            good = rc == 0 and re.match(r"^CHECK \S+ PASS ", last(lines)) is not None
            if not s.ok(good, f"{sw} {name} twin: {last(lines)}"):
                print("\n".join("     " + x for x in lines if not x.endswith(" EXACT"))[-3000:])
            for c in CONTROLS:
                rc, lines = gate(h, ref, name, unit, body="lifted" if c == "lifted" else "twin", control=c, results=res)
                good = rc == 0 and re.match(r"^CHECK \S+ PASS ", last(lines)) is not None
                if not s.ok(good, f"{sw} {name} {c}: {last(lines)}"):
                    print("\n".join("     " + x for x in lines if " OK" not in x)[-3000:])


def identities(s, ref, h):
    """The result's identities, against hashlib: build, records_digest, table_digest; and its platform note."""
    res = os.path.join(s.work, "results", "check")
    name, unit = units(ref)[0]
    with open(os.path.join(res, unit.replace(":", "_") + ".json")) as f:
        j = json.load(f)
    recs = sorted(os.path.join(ref, "rec", name, n) for n in os.listdir(os.path.join(ref, "rec", name)))
    digest = hashlib.sha256("".join(sorted(f"sha256:{file_sha(p)}\n" for p in recs)).encode()).hexdigest()
    with open(os.path.join(ref, "rec", name, os.path.basename(recs[0])), "rb") as f:
        pin = re.search(rb"lifter_pin=([0-9a-f]+)", f.read()).group(1).decode()
    want = {"schema": "loom.behaviour-check/1", "unit": unit, "pass": True, "verdict": "PASS", "build": f"sha256:{file_sha(h['exe'])}",
            "records_digest": f"sha256:{digest}", "table_digest": f"sha256:{file_sha(h['rows'])}", "native_sha256": h["native"],
            "switches": "check", "lifter_pin": pin, "fpmode": "nearest", "platform": "linux-x86_64", "refused": 0,
            "label_coverage": None, "body": "twin", "records": len(recs)}
    bad = {k: (j.get(k), v) for k, v in want.items() if j.get(k) != v}
    s.ok(not bad, f"result identities of {unit} against hashlib ({len(want)} fields)" + (f": {bad}" if bad else ""))
    with open(os.path.join(s.work, "results", "production", unit.replace(":", "_") + ".json")) as f:
        s.ok(json.load(f).get("switches") == "production", "the production build's result names its switch set")
    with open(os.path.join(res, unit.replace(":", "_") + ".lifted.json")) as f:
        j = json.load(f)
    s.ok(j.get("body") == "lifted" and j.get("control") == "lifted", f"the lifted control's result names its body: {j.get('body')}")
    # a result for another body than the twin is written only under a control
    other = os.path.join(s.work, "results", "other-body")
    os.makedirs(other)
    for body in ("lifted", "noop"):
        rc, lines = gate(h, ref, name, unit, body=body, results=other)
        s.ok(rc != 0 and caught(lines, "bcheck.usage") is not None and not os.listdir(other),
             f"--body {body} --result-dir without a control is refused: {caught(lines, 'bcheck.usage') or last(lines)}")


def fpmode(s, ref, h):
    """fpmode round-trips from the records into the result when the record's MXCSR rounds that way; a record whose
    fpmode and MXCSR disagree is refused; records that disagree on it fail; an empty record set fails."""
    sys.path.insert(0, os.path.join(REPO, REL_DEVJOBS))
    import pkjr
    name, unit = "tb_read", dict(units(ref))["tb_read"]
    src = os.path.join(ref, "rec", name, f"{name}.0.pkjr")
    zero = os.path.join(s.work, "fpmode", "zero")
    mixed = os.path.join(s.work, "fpmode", "mixed")
    os.makedirs(zero)
    os.makedirs(mixed)
    lie = os.path.join(s.work, "fpmode", "lie")
    os.makedirs(lie)

    def variant(text, rc_bits):
        r = pkjr.read(src)
        out = []
        for n, fl, ea, d in r.blobs:
            if n == "meta.capture":
                d = d.replace(b"fpmode=nearest", text)
            elif n == "meta.fpenv" and rc_bits is not None:   # MXCSR RC (bits 13-14) at entry and at the end
                a, b = struct.unpack("<II", d)
                d = struct.pack("<II", (a & ~0x6000) | rc_bits << 13, (b & ~0x6000) | rc_bits << 13)
            out.append((n, fl, ea, d))
        r.blobs = out
        return r
    variant(b"fpmode=zero", 3).write(os.path.join(zero, "a.pkjr"))
    variant(b"fpmode=zero", 3).write(os.path.join(mixed, "a.pkjr"))
    shutil.copyfile(src, os.path.join(mixed, "b.pkjr"))
    variant(b"fpmode=zero", None).write(os.path.join(lie, "a.pkjr"))      # says zero, rounds to nearest
    variant(b"fpmode=nearest", 3).write(os.path.join(lie, "b.pkjr"))      # says nearest, rounds toward zero
    res = os.path.join(s.work, "fpmode", "results")
    os.makedirs(res)
    rc, lines = gate(h, ref, name, unit, recdir=zero, results=res)
    with open(os.path.join(res, unit.replace(":", "_") + ".json")) as f:
        got = json.load(f).get("fpmode")
    s.ok(rc == 0 and got == "zero", f"fpmode=zero with MXCSR RC=11 round-trips into the result: {got}; {last(lines)}")
    rc, lines = gate(h, ref, name, unit, recdir=lie)
    refused = [x for x in lines if caught([x], "bcheck.record") and "MXCSR" in x]
    s.ok(rc != 0 and len(refused) == 2, f"a record whose fpmode and MXCSR disagree is refused (2 of 2): "
         f"{refused[0] if refused else last(lines)}")
    rc, lines = gate(h, ref, name, unit, recdir=mixed)
    s.ok(rc != 0 and caught(lines, "bcheck.record") is not None, f"records of two fpmodes fail: {caught(lines, 'bcheck.record')}")
    empty = os.path.join(s.work, "fpmode", "empty")
    os.makedirs(empty)
    rc, lines = gate(h, ref, name, unit, recdir=empty)
    s.ok(rc != 0 and " FAIL " in last(lines), f"an empty record set fails: {last(lines)}")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
