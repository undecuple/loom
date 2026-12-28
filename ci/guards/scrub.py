#!/usr/bin/env python3
"""Key and decryption-code scrub gate (standard library only).

    python3 ci/guards/scrub.py [--root DIR] [--walk] [--allow FILE] [--extra FILE] [--public [--words FILE]]

Route B builds take the player's already-decrypted files: no keys or key handling in any repository or build tool.
This gate enforces that on a work tree (git's tracked plus untracked-not-ignored files) or, with --walk, on every
file under a folder (an export tree, a release bundle, a test copy). Lifted from kz3-godot's port_kit/scrub.py at
b47cc78 with the rules unchanged; this copy adds the command line and per-repository extra patterns.

Fails when a tree holds anything that looks like key material or decryption code:
  N  forbidden file names: known decryption and key-handling files of the PS3 toolchains, and any file whose name
     says it decrypts or handles licence keys;
  K  key identifiers in code and data files (licence-key names, console key names, key-file names);
  D  decryption code in code and data files (decrypt functions, cipher libraries);
  C  key-shaped constants in every text file: a run of exactly 32 or 64 hex digits (128- and 256-bit values) or
     16 and more byte literals in a row. A 64-digit run on a line that says it is a SHA-256, and a 32-digit run on
     a line that says MD5, are hashes, not keys, and pass.
  W  with --public only: private wording in any text file (code and documentation) or any file path (file and folder
     names) of a tree that will be public.
     The words are not in this file or anywhere in the tree: they are read from a list kept outside it (below).
Documentation (*.md) gets N and C only (and W with --public): it has to be able to name what was left out.

The N, K and D patterns are assembled from fragments, so this file does not trip its own gate. Exceptions go in an
allow file, one per line, each with a reason:  RULE  PATH_GLOB [removed-lines]  # reason  (RULE is N, K, D, C or W).
With removed-lines, the exception covers only a patch's removed lines (starting with one "-", not "---"), so anything
a patch adds is still checked. A line without a reason is an error. Extra patterns for one repository (its own tool
names, for example) go in an extra file, same layout: RULE  REGEX  # reason  (RULE is N, K or D; N matches file names,
K and D lines of code; case-insensitive).

The private-word list of --public: one  REGEX  # reason  per line, case-insensitive ((?-i:...) for exact case), blank
lines and lines starting with # skipped. It is the file --words names, else $LOOM_PRIVATE_WORDS, else
$XDG_CONFIG_HOME/loom/private-words.txt (~/.config without XDG_CONFIG_HOME). It must lie outside the scanned tree.
With --public, a list that is missing, empty, unreadable or has a bad line is an error: nothing passes unchecked.

The gate prints one line per finding and exits 1 when there is any, 0 when the tree is clean, 2 on bad usage or no
usable private-word list.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys

_D = "de" + "crypt"
_KL = "kli" + "c"

FORBIDDEN_NAMES = [re.compile(p, re.I) for p in (
    r"^ed" + r"at\.(c|h|cpp|py)$",
    r"^sdata_" + _D + r"\.h$",
    r"pkg_ex" + r"tract",
    r"pfd_" + _D,
    r"rpcs3_" + _D,
    r"^unf" + r"self\.py$",
    r"^extract_job" + r"mods\.py$",
    r"(^|[_.-])ed" + r"at([_.-]|$)",
    _D,
    _KL,
    r"un" + r"self",
    r"^(1164|5001|5002|5009)-.*\.patch$",
)]

KEY_WORDS = [re.compile(p, re.I) for p in (
    _KL + r"\w*",
    r"\b(rif|rap)_?key",
    r"\bid" + r"ps\b",
    r"\bact\.d" + r"at\b",
    r"\bnp_?o" + r"mac",
    r"\bo" + r"mac1?\b",
    r"\baes_?c" + r"mac",
    r"\bsys" + r"con\b",
    r"\be" + r"rk\b",
    r"\br" + r"iv\b",
    r"\b(e|s)d" + r"at_?key",
    r"\bnpdrm_?key",
    r"\bself_?key",
    r"\b(app|iso|met|lv1|lv2)l" + r"dr\b",
    r"\bvt" + r"rm\b",
    r"\bdev_?ha" + r"sh\b",
)]

CIPHER_CODE = [re.compile(p, re.I) for p in (
    r"\w+_" + _D + r"\w*",
    r"\b" + _D + r"_\w+",
    r"\b" + _D + r"(or|er)\b",
    r"\b[a-z]+" + _D.capitalize() + r"\w*",
    r"Crypto\.Ci" + r"pher",
    r"cryptography\.ha" + r"zmat",
    r"pycrypto" + r"dome",
    r"\bmbedtls_a" + r"es",
    r"\baes(128|256)?_(cbc|ctr|ecb|set_?key|" + _D + r"|en" + r"crypt)",
)]
CIPHER_CODE[3] = re.compile(r"\b[a-z]+" + _D.capitalize() + r"\w*")  # camelCase, case-sensitive

HEX32 = re.compile(r"(?<![0-9A-Fa-f])(?:0x)?[0-9A-Fa-f]{32}(?![0-9A-Fa-f])")
HEX64 = re.compile(r"(?<![0-9A-Fa-f])(?:0x)?[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
BYTE_LIST = re.compile(r"(?:0x[0-9A-Fa-f]{2}\s*,\s*){15}0x[0-9A-Fa-f]{2}\b")
BYTE_ESC = re.compile(r"(?:\\x[0-9A-Fa-f]{2}){16}")
SHA_LINE = re.compile(r"sha-?_?256", re.I)
MD5_LINE = re.compile(r"md5", re.I)

CODE_EXT = {".py", ".c", ".h", ".cc", ".cpp", ".hpp", ".hh", ".inc", ".inl", ".s", ".asm", ".gd", ".sh", ".bash",
            ".cmake", ".json", ".txt", ".toml", ".patch", ".diff", ".gdextension", ".tscn", ".tres", ".godot",
            ".cfg", ".ini", ".yml", ".yaml", ".nix", ".lock", ".gdshader", ".glsl", ".ps1", ".bat", ".iss", ""}
DOC_EXT = {".md", ".rst"}


def is_binary(data):
    return b"\0" in data[:8192]


def load_allow(path):
    rules = []
    if not path or not os.path.exists(path):
        return rules
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            body, _, why = s.partition("#")
            parts = body.split()
            scope = parts[2] if len(parts) == 3 else None
            if (len(parts) not in (2, 3) or parts[0] not in ("N", "K", "D", "C", "W") or not why.strip()
                    or scope not in (None, "removed-lines") or (scope and parts[0] == "N")):
                raise ValueError(f"{path}:{n}: expected 'RULE PATH_GLOB [removed-lines]  # reason'")
            rules.append((parts[0], parts[1], scope))
    return rules


def load_extra(path):
    """Extra patterns: {"N": [regex], "K": [...], "D": [...]} from lines 'RULE REGEX  # reason'."""
    extra = {"N": [], "K": [], "D": []}
    if not path:
        return extra
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            body, _, why = s.partition(" #")
            parts = body.split(None, 1)
            if len(parts) != 2 or parts[0] not in extra or not why.strip():
                raise ValueError(f"{path}:{n}: expected 'RULE REGEX  # reason' with RULE N, K or D")
            try:
                extra[parts[0]].append(re.compile(parts[1].strip(), re.I))
            except re.error as e:
                raise ValueError(f"{path}:{n}: bad pattern: {e}") from None
    return extra


def words_path(arg=None):
    """Where the private-word list of --public is: arg, else LOOM_PRIVATE_WORDS, else the user's config folder."""
    if arg is not None:
        return arg
    env = os.environ.get("LOOM_PRIVATE_WORDS")
    if env:
        return env
    config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(config, "loom", "private-words.txt")


def load_words(arg, root):
    """The patterns of rule W, from lines 'REGEX  # reason' of the list at words_path(arg). Raises ValueError when
    there is no such file, when it lies inside the scanned tree at root, when a line is bad or when it holds no
    pattern, so a public scan can't pass without its words. Messages never quote a line of the list."""
    path = words_path(arg)
    if not os.path.isfile(path):
        raise ValueError(f"--public: no private-word list at {path!r} (--words FILE or LOOM_PRIVATE_WORDS)")
    real, top = os.path.realpath(path), os.path.realpath(root)
    if os.path.commonpath([real, top]) == top:
        raise ValueError(f"--public: keep the private-word list outside the scanned tree: {path}")
    words = []
    with open(path, encoding="utf-8-sig") as f:  # -sig: a byte order mark would spoil the first pattern
        for n, line in enumerate(f, 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            body, _, why = s.partition(" #")
            if not body.strip() or not why.strip():
                raise ValueError(f"{path}:{n}: expected 'REGEX  # reason'")
            try:
                words.append(re.compile(body.strip(), re.I))
            except re.error:
                raise ValueError(f"{path}:{n}: bad pattern") from None
    if not words:
        raise ValueError(f"--public: the private-word list {path} is empty")
    return words


def removed_line(line):
    """A patch's removed line: one "-" at the start, not the "---" file header."""
    return line.startswith("-") and not line.startswith("---")


def allowed(allow, rule, rel, line=None):
    """Whether an allow entry covers this finding. A removed-lines entry covers only a patch's removed lines."""
    return any(r == rule and fnmatch.fnmatch(rel, g) and (scope is None or (line is not None and removed_line(line)))
               for r, g, scope in allow)


def scan_text(rel, text, kind, extra=None, private=()):
    """Findings in one file's text: [(rule, line_no, excerpt)]. private: rule W's patterns (load_words)."""
    extra = extra or {}
    words = KEY_WORDS + extra.get("K", [])
    cipher = CIPHER_CODE + extra.get("D", [])
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if kind == "code":
            for rx in words:
                m = rx.search(line)
                if m:
                    out.append(("K", n, m.group(0)))
                    break
            for rx in cipher:
                m = rx.search(line)
                if m:
                    out.append(("D", n, m.group(0)))
                    break
        for m in HEX32.finditer(line):
            if not MD5_LINE.search(line):
                out.append(("C", n, m.group(0)[:12] + "..."))
                break
        for m in HEX64.finditer(line):
            if not SHA_LINE.search(line):
                out.append(("C", n, m.group(0)[:12] + "..."))
                break
        for rx in (BYTE_LIST, BYTE_ESC):
            m = rx.search(line)
            if m:
                out.append(("C", n, m.group(0)[:24] + "..."))
                break
        for rx in private:
            m = rx.search(line)
            if m:
                out.append(("W", n, m.group(0)))
                break
    return out


def classify(rel):
    ext = os.path.splitext(rel)[1].lower()
    if ext in DOC_EXT:
        return "doc"
    if ext in CODE_EXT or os.path.basename(rel) in ("CMakeLists.txt", "Makefile", "Dockerfile"):
        return "code"
    return "other"


def scan_files(root, rels, allow=(), extra=None, private=()):
    extra = extra or {}
    names = FORBIDDEN_NAMES + extra.get("N", [])
    findings = []
    for rel in rels:
        base = os.path.basename(rel)
        for rx in names:
            if rx.search(base) and not allowed(allow, "N", rel):
                findings.append(("N", rel, 0, base))
                break
        for rx in private:  # W on the path too: a file or folder name is public
            m = rx.search(rel)
            if m and not allowed(allow, "W", rel):
                findings.append(("W", rel, 0, m.group(0)))
                break
        path = os.path.join(root, rel)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        with open(path, "rb") as f:
            data = f.read(16 << 20)
        if is_binary(data):
            continue
        kind = classify(rel)
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        for rule, n, ex in scan_text(rel, text, "code" if kind in ("code", "other") else "doc", extra, private):
            if not allowed(allow, rule, rel, lines[n - 1] if 0 < n <= len(lines) else None):
                findings.append((rule, rel, n, ex))
    return findings


def git_files(root):
    """Tracked plus untracked-not-ignored files of the work tree at root."""
    res = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "-z"], capture_output=True,
                         check=True)
    return sorted(p for p in res.stdout.decode().split("\0") if p)


def walk_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x != ".git")
        for f in sorted(files):
            if f == ".git":  # a worktree's or submodule's pointer to its git folder
                continue
            out.append(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return out


def summary(files, findings, private):
    """The result line; a public scan says how many patterns it looked for."""
    words = f", {len(private)} private-word patterns" if private else ""
    return f"scrub: {files} files, {findings} findings{words}: {'FAIL' if findings else 'PASS'}"


def report(findings):
    names = {"N": "forbidden file name", "K": "key identifier", "D": "decryption code", "C": "key-shaped constant",
             "W": "private wording"}
    return [f"SCRUB {rule} {rel}:{n}: {names[rule]}: {ex}" for rule, rel, n, ex in findings]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Key and decryption-code scrub gate")
    ap.add_argument("--root", default=".", help="the tree to scan (default: the current folder)")
    ap.add_argument("--walk", action="store_true", help="scan every file under --root instead of git's file list")
    ap.add_argument("--allow", help="exceptions: RULE PATH_GLOB  # reason")
    ap.add_argument("--extra", help="extra patterns: RULE REGEX  # reason")
    ap.add_argument("--public", action="store_true",
                    help="also fail on private wording (rule W), for a tree that will be public")
    ap.add_argument("--words", help="the private-word list of --public, outside the tree (default: LOOM_PRIVATE_WORDS, "
                                    "else ~/.config/loom/private-words.txt)")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"scrub: {args.root}: not a folder", file=sys.stderr)
        return 2
    for path in (args.allow, args.extra):
        if path and not os.path.isfile(path):
            print(f"scrub: {path}: no such file", file=sys.stderr)
            return 2
    if args.words is not None and not args.public:
        print("scrub: --words is only used with --public", file=sys.stderr)
        return 2
    try:
        private = load_words(args.words, root) if args.public else []
        allow = load_allow(args.allow)
        extra = load_extra(args.extra)
        files = walk_files(root) if args.walk else git_files(root)
    except (ValueError, OSError) as e:
        print(f"scrub: {e}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as e:
        print(f"scrub: cannot list files ({e}); use --walk", file=sys.stderr)
        return 2
    findings = scan_files(root, files, allow, extra, private)
    for line in report(findings):
        print(line)
    print(summary(len(files), len(findings), private))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
