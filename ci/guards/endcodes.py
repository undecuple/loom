#!/usr/bin/env python3
"""Check shell test scripts for commands that hide a failed test."""
import argparse
from collections import Counter
import fnmatch
import json
import os
from pathlib import Path
import re
import sys
from typing import NamedTuple


NAMES = ("run.sh", "*test*.sh", "suites*.sh", "check*.sh")
FILTERS = {"tail", "head", "tee", "grep"}
# A runner can have any name. Exclude shell syntax, reporting and common setup.
OTHER = set("set trap export local readonly unset shift cd mkdir rm kill echo printf true : exit return "
            "then else fi do done for while case esac { } ( ) [ [[ fail pass cp cleanup".split())


class Command(NamedTuple):
    line: int
    before: str
    words: list

    @property
    def name(self):
        return self.words[0].rsplit("/", 1)[-1]


# Keep quoted arguments together. In particular, a pipe in a message is data.
TOKEN = re.compile(
    r"""#[^\n]*|&&|\|[|&]?|[;&()]|\\$|"""
    r"""(?:'[^']*'|"(?:[^"\\]|\\.)*"|\\.|[<>]&\d+|[$=]\((?:[^()]|\([^()]*\))*\)|[^\s'"\\;|&()])+"""
)
HEREDOC = re.compile(r"""(?<!<)<<-?\s*['"]?(\w+)['"]?""")


def commands(text):
    """Split simple lists and pipelines, retaining the first physical line of each command."""
    words = []
    before = ""
    delimiter = None
    for number, line in enumerate(text.splitlines(), 1):
        if delimiter:
            if line.lstrip("\t") == delimiter:
                delimiter = None
            continue
        continued = False
        for match in TOKEN.finditer(line):
            token = match.group()
            if token.startswith("#"):
                break
            if token == "\\":
                continued = True
                break
            if token in (";", "&&", "||", "|", "|&", "&", "(", ")"):
                if words:
                    yield Command(start, before, words)
                    words = []
                    before = ""
                if token in ("(", ")"):
                    yield Command(number, before, [token])
                    before = ""
                else:
                    before = token
                continue
            if token.startswith("<<") and (doc := HEREDOC.match(line, match.start())):
                delimiter = doc[1]
            if not words:
                start = number
            words.append(token[1:-1] if token[0] in "'\"" and token[-1] == token[0] else token)
        if words and not continued:
            yield Command(start, before, words)
            words = []
            before = ""
        if before == "&":
            yield Command(number, before, ["&"])
            before = ""


def options(args, enabled):
    """Track both signs, including combined forms like set -euo pipefail."""
    enabled = enabled.copy()
    args = iter(args)
    for arg in args:
        if not re.fullmatch(r"[-+][a-zA-Z]+", arg):
            break
        for flag in arg[1:]:
            name = next(args, "") if flag == "o" else ("errexit" if flag == "e" else "")
            if name in ("errexit", "pipefail"):
                enabled[name] = arg[0] == "-"
    return enabled


def clears_exit(args):
    if args[:1] == ["--"]:
        args = args[1:]
    return bool({"EXIT", "0"} & set(args[1:])) and any(
        cmd.words == ["exit", "0"] for cmd in commands(args[0]))


def wrapper_waits(script):
    """Follow $! and simple copies of it until another launch or assignment."""
    previous = None
    pids = {}
    for cmd in script:
        if cmd.before == "&":
            pids["!"] = previous
        previous = None
        words = cmd.words
        while words and words[0] in ("if", "while", "until", "do", "then", "!", "{", "command", "exec", "env"):
            words = words[1:]
        if words and words[0] in ("local", "declare", "readonly", "export"):
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[1:]
        while words and re.match(r"\w+=", words[0]):
            key, value = words[0].split("=", 1)
            value = value.strip('"')
            if value.startswith("$"):
                pids[key] = pids.get(value[1:].strip("{}"))
            else:
                pids.pop(key, None)
            words = words[1:]
        if not words:
            continue
        name = words[0].rsplit("/", 1)[-1]
        if name in ("setsid", "nohup"):
            previous = (name, cmd.line)
        if (name == "wait" or (name == "kill" and "-0" in words)
                or (name == "ps" and "-p" in words) or name == "tail"):
            for prior, arg in zip(words, words[1:]):
                if name == "tail" and prior != "--pid" and not arg.startswith("--pid="):
                    continue
                pid = arg.removeprefix("--pid=").strip('"')
                if pid.startswith("$") and (launch := pids.get(pid[1:].strip("{}"))):
                    yield cmd.line, f"{name} watches $! from {launch[0]} on line {launch[1]}, which may end early"
                    break


def findings(text):
    """Check pipelines and traps as seen. Defer checks that depend on the last test."""
    script = list(commands(text))
    yield from wrapper_waits(script)
    enabled = {"errexit": False, "pipefail": False}
    scopes = []
    branches = []
    last = conditional = subshell = pipeline = None
    dropped = reported = False
    tail = None
    for cmd in script:
        words = cmd.words
        if words[0] in ("if", "elif"):
            if words[0] == "if":
                branches.append({"handled": False})
            words = words[1:]
        elif words[0] in ("then", "else", "do"):
            words = words[1:]
        elif words[0] == "fi" and branches:
            branches.pop()
        while words and (words[0] in ("!", "command") or re.match(r"\w+=", words[0])):
            # An assignment alone takes the status of its command substitution.
            if len(words) == 1 and re.match(r'\w+="?\$\(', words[0]):
                break
            words = words[1:]
        if not words:
            continue
        cmd = cmd._replace(words=words)
        name = cmd.name
        if name == "(":
            scopes.append((enabled, last))
            continue
        if name == ")" and scopes:
            enabled, previous = scopes.pop()
            if last is not previous and enabled["errexit"]:
                subshell = last
                dropped = bool(tail)
            continue
        if subshell and re.match(r"\d*[<>]", words[0]):
            continue
        if name == "set":
            enabled = options(words[1:], enabled)
        if name == "trap" and clears_exit(words[1:]):
            yield cmd.line, "EXIT trap forces exit 0"
        if branches and (name in ("fail", "false") or (name in ("exit", "return") and words[1:] != ["0"])):
            branches[-1]["handled"] = True

        if cmd.before in ("|", "|&"):
            if pipeline and not reported and name in FILTERS and not enabled["pipefail"]:
                yield pipeline.line, f"pipeline into {name} without pipefail"
                reported = True
            elif subshell and not reported and not enabled["pipefail"]:
                dropped = True
            continue

        source = pipeline
        pipeline = None
        reported = False
        tail = None
        if subshell and words == ["wait"]:
            # With no job argument, wait returns zero even if the test failed.
            dropped = True
        elif name not in OTHER and name != "&":
            last = pipeline = cmd
            conditional = branches[-1] if branches and enabled["errexit"] else None
            subshell = None
        elif (source or subshell) and cmd.before == "||" and name in ("true", ":"):
            yield cmd.line, f"test status discarded by || {name}"
            subshell = None
        elif last and cmd.before != "&&" and (name in ("echo", "printf", "true") or words == ["exit", "0"]):
            tail = cmd
        elif name in ("exit", "return"):
            # After an unmatched if, $? is already zero.
            if words[1:] and words[1:] != ["$?"]:
                conditional = subshell = None
        elif cmd.before == "||" and name == "{":
            # A later explicit failure in the group can still propagate the status.
            dropped = words[1:] not in (["exit"], ["exit", "$?"], ["return"], ["return", "$?"])
        elif cmd.before == "||":
            conditional = subshell = None
        if subshell and (name in ("&", ":", "cleanup", "rm") or tail):
            dropped = True

    if conditional and not conditional["handled"]:
        yield last.line, "set -e does not check the final test in if"
    if subshell and dropped:
        yield subshell.line, "set -e subshell status discarded"
    if tail:
        ending = "exit 0" if tail.name == "exit" else tail.name
        yield tail.line, f"script ends with {ending} after a test"


def read_allow(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("schema") != "loom.endcodes-allow/1"
            or not isinstance(data.get("entries"), list)):
        raise ValueError(f"{path}: expected loom.endcodes-allow/1 with an entries list")
    allowed = {}
    for i, row in enumerate(data["entries"], 1):
        if not isinstance(row, dict) or row.keys() - {"occurrence"} != {"path", "line", "reason"}:
            raise ValueError(f"{path}: entry {i} needs path, line, reason and optionally occurrence")
        name, line, reason = row["path"], row["line"], row["reason"]
        occurrence = row.get("occurrence", 1)
        if (not isinstance(name, str) or not name.strip() or Path(name).is_absolute()
                or ".." in Path(name).parts or not isinstance(line, str) or not line.strip()
                or len(line.splitlines()) != 1 or type(occurrence) is not int or occurrence < 1
                or not isinstance(reason, str) or not reason.strip()):
            raise ValueError(f"{path}: entry {i} needs a relative path, line text, positive occurrence and reason")
        key = (name, line.strip(), occurrence)
        if key in allowed:
            raise ValueError(f"{path}: entry {i} duplicates entry {allowed[key]}")
        allowed[key] = i
    return allowed


def allowed_lines(name, text, pending):
    """Count physical lines, even when an earlier copy has no finding."""
    seen = Counter()
    matched = set()
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        seen[line] += 1
        if pending.pop((name, line, seen[line]), None) is not None:
            matched.add(number)
    return matched


def scripts(root, extra):
    def failed(error):
        raise error

    files = set()
    for folder, dirs, names in os.walk(root, onerror=failed):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in NAMES):
                files.add(Path(folder) / name)
    for path in extra:
        files.add(root / path)
    for path in sorted(files):
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError(f"{path}: expected a file inside the root")
        yield path


def incomplete(path):
    """Only a final END line marks a complete result, even if earlier runs were appended."""
    try:
        last = None
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    last = line.strip()
    except (OSError, UnicodeError) as exc:
        return str(exc)
    if last != "END":
        return "missing final END line"
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--allow", type=Path)
    parser.add_argument("--result-file", type=Path, action="append", default=[],
                        help="require a final END line in this result file (repeatable)")
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_intermixed_args(argv)
    root = args.root
    if root is None:
        root = args.paths.pop(0) if args.paths and args.paths[0].is_dir() else Path(".")
    count = problems = 0
    try:
        pending = read_allow(args.allow) if args.allow else {}
        root = root.resolve()
        for path in scripts(root, args.paths):
            count += 1
            name = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8")
            allowed = allowed_lines(name, text, pending) if pending else set()
            for line, message in findings(text):
                if line not in allowed:
                    print(f"ENDCODES {name}:{line}: {message}")
                    problems += 1
        for (name, text, occurrence), entry in pending.items():
            print(f"ENDCODES {name}: stale allow entry {entry}: missing occurrence {occurrence} of {text!r}")
            problems += 1
    except (OSError, ValueError) as exc:
        print(f"endcodes: {exc}", file=sys.stderr)
        return 2
    missing = 0
    for result in args.result_file:
        if reason := incomplete(result):
            print(f"ENDCODES INCOMPLETE {result}: {reason}")
            missing += 1
    results = f", {missing} INCOMPLETE of {len(args.result_file)} results" if missing else ""
    failed = problems or missing
    print(f"CHECK {'FAIL' if failed else 'PASS'} endcodes: {problems} findings in {count} scripts{results}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
