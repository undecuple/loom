"""Check a port's register of stand-ins, switches and test-only code."""
import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key {key!r}")
        obj[key] = value
    return obj


def fields(obj, label, keys):
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    missing = set(keys) - obj.keys()
    extra = obj.keys() - set(keys)
    if missing:
        raise ValueError(f"{label} missing {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{label} unknown field {', '.join(sorted(extra))}")


def text(value, label):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{label} must be nonblank, single-line text")
    return value


def day(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(value)


def relative(name):
    path = Path(name)
    if path.anchor or ".." in path.parts or not path.parts:
        raise ValueError(f"expected a relative path inside the port, got {name!r}")


def rows_by_id(rows):
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    result = {}
    for i, row in enumerate(rows):
        fields(row, f"rows[{i}]", ("id", "kind", "hides", "where", "default", "player-build", "owner",
                                   "proof-missing", "ends-when", "review-by", "cost"))
        name = text(row["id"], f"rows[{i}].id")
        if name in result:
            raise ValueError(f"duplicate id {name!r}")
        for key, value in row.items():
            if key != "where":
                text(value, f"{name} {key}")
        if row["kind"] not in ("stand-in", "switch", "test-only"):
            raise ValueError(f"{name} unknown kind {row['kind']!r}")
        if row["player-build"] not in ("yes", "no"):
            raise ValueError(f"{name} player-build must be yes or no")
        if not re.fullmatch(r"unmeasured|[MG] \S.*", row["cost"]):
            raise ValueError(f"{name} cost needs an M or G tag and detail, or unmeasured")
        where = row["where"]
        fields(where, f"{name} where", ("file", "symbol"))
        relative(text(where["file"], f"{name} where.file"))
        text(where["symbol"], f"{name} where.symbol")
        try:
            review = day(row["review-by"])
        except ValueError as exc:
            raise ValueError(f"{name} review-by {exc}") from exc
        result[name] = (review, row)
    return result


def scan_config(scan):
    fields(scan, "scan", ("globs", "env", "options"))
    for key, values in scan.items():
        if not isinstance(values, list):
            raise ValueError(f"scan.{key} must be a list")
        for value in values:
            text(value, f"scan.{key}")
    patterns = []
    for pattern in scan["env"] + scan["options"]:
        regex = re.compile(pattern)
        if regex.groups > 1 or regex.match(""):
            raise ValueError(f"expected a nonempty match with at most one capture in {pattern!r}")
        patterns.append(regex)
    if not patterns or not scan["globs"]:
        raise ValueError("scan needs globs and at least one env or options pattern")
    return scan["globs"], patterns


def unregistered(path, source, rows, patterns):
    for number, line in enumerate(source.splitlines(), 1):
        for regex in patterns:
            for match in regex.finditer(line):
                name = match.group(1) if regex.groups else match.group()
                if not name or not name.strip():
                    raise ValueError(f"{path}:{number} empty switch name from {regex.pattern!r}")
                if name not in rows:
                    yield f"{path}:{number} unregistered switch {name!r}"


def check_sources(root, rows, globs, patterns):
    """Check every declared location, even those outside the source globs."""
    locations = {}
    for name, (_, row) in rows.items():
        where = row["where"]
        locations.setdefault(Path(where["file"]), []).append((name, where["symbol"]))

    sources = set()
    for glob in globs:
        relative(glob)
        matches = {p.relative_to(root) for p in root.glob(glob) if p.is_file()}
        if not matches:
            raise ValueError(f"scan glob {glob!r} matched no files")
        sources.update(matches)

    errors = []
    for path in sorted(sources | locations.keys()):
        file = root / path
        if not file.resolve().is_relative_to(root) or not file.is_file():
            errors.append(f"{path} is missing or outside the port")
            continue
        source = file.read_text(encoding="utf-8")
        for name, symbol in locations.get(path, ()):
            if not re.search(r"(?<!\w)" + re.escape(symbol) + r"(?!\w)", source):
                errors.append(f"{name} missing symbol {symbol!r} in {path}")
        if path in sources:
            errors.extend(unregistered(path, source, rows, patterns))
    return errors


def check(args):
    register = json.loads(args.register.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    fields(register, "register", ("schema", "scan", "rows"))
    if register["schema"] != "loom.switches/1":
        raise ValueError("expected schema loom.switches/1")
    rows = rows_by_id(register["rows"])
    globs, patterns = scan_config(register["scan"])
    errors = []
    if args.list or args.due is not None:
        print("REVIEW-BY   KIND       OWNER  ID  PLAYER-BUILD  DEFAULT  COST")
    for name, (review, row) in sorted(rows.items(), key=lambda item: (item[1][0], item[0])):
        days = (review - args.today).days
        if days < 0:
            errors.append(f"{name} review-by {review} expired")
        if args.list or (args.due is not None and days <= args.due):
            print(f"{review}  {row['kind']:<9}  {row['owner']}  {name}  {row['player-build']}  "
                  f"{row['default']}  {row['cost']}")
    errors.extend(check_sources(args.register.parent.resolve(), rows, globs, patterns))
    if not errors and not args.list and args.due is None:
        for name, (_, row) in sorted(rows.items()):
            if row["player-build"] == "no":
                print(f"PLAYER-DENY {name}")
    return len(rows), errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("register", type=Path, help="JSON register in the port root")
    parser.add_argument("--today", type=day, default=date.today(), metavar="YYYY-MM-DD")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--list", action="store_true", help="show all rows in review order")
    view.add_argument("--due", type=int, metavar="DAYS", help="show overdue rows and reviews within DAYS")
    args = parser.parse_args(argv)
    if args.due is not None and args.due < 0:
        parser.error("--due must be nonnegative")
    try:
        count, errors = check(args)
    except (OSError, ValueError, re.error, OverflowError, RuntimeError) as exc:
        errors = [str(exc)]
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        print(f"CHECK FAIL switches (errors: {len(errors)})")
        return 1
    print(f"CHECK PASS switches ({count} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
