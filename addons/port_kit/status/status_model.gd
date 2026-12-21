@tool
extends RefCounted
## The port status dock's data: Loom's JSON reports turned into rows. Each row has a title, a state ("pass", "fail" or
## "info"), a one-line summary and details (problems or gate failures), plus the report's file and time.
##
## Known reports (each written by its tool's --json):
##   loom.lift-coverage/1  lift/ppu/lift_coverage.py   lift counts; pass or fail when it ran with --baseline or
##                                                     --audit-log (pass only with an empty gate.failures list)
##   loom.job-status/1     lift/spu/job_status.py      SPU jobs by kind; fails on any problem
##   loom.import-status/1  lift/imports/import_status.py  imports and syscalls by status; fails on any problem
## Other JSON files are skipped. A file that is not valid JSON shows as a failed row, so a broken report is never
## silently missing. Only report contents are read: counts, key numbers and names.

const SCHEMAS := ["loom.lift-coverage/1", "loom.job-status/1", "loom.import-status/1"]
const MAX_DETAILS := 50


static func summarize(doc: Dictionary) -> Dictionary:
	match String(doc.get("schema", "")):
		"loom.lift-coverage/1":
			return _lift(doc)
		"loom.job-status/1":
			return _jobs(doc)
		"loom.import-status/1":
			return _imports(doc)
	return {}


static func _n(counts, key: String) -> int:
	return int(counts.get(key, 0)) if counts is Dictionary else 0


static func _details(lines) -> PackedStringArray:
	var out := PackedStringArray()
	if not lines is Array:
		return out
	for i in mini(lines.size(), MAX_DETAILS):
		out.append(str(lines[i]))
	if lines.size() > MAX_DETAILS:
		out.append("... and %d more" % (lines.size() - MAX_DETAILS))
	return out


static func _lift(doc: Dictionary) -> Dictionary:
	var c = doc.get("counts", {})
	var row := {"title": "Lift", "state": "info", "details": PackedStringArray(),
		"summary": "%d lifted of %d listed functions; %d gap and %d mid-function targets; %d unhandled markers" % [
			_n(c, "lifted functions"), _n(c, "functions.json entries"), _n(c, "gap"), _n(c, "mid"), _n(c, "markers")]}
	var gate = doc.get("gate")
	if gate is Dictionary:
		var failures = gate.get("failures")
		if failures is Array:
			row["state"] = "fail" if failures.size() > 0 else "pass"
			row["details"] = _details(failures)
		else:                                       # a gate without a failure list proves nothing: never green
			row["state"] = "fail"
			row["details"] = PackedStringArray(["The report's gate has no failure list."])
	elif gate != null:
		row["state"] = "fail"
		row["details"] = PackedStringArray(["The report's gate is not an object."])
	else:
		row["details"] = PackedStringArray(["Not gated: lift_coverage.py ran without --baseline or --audit-log."])
	return row


static func _jobs(doc: Dictionary) -> Dictionary:
	var c = doc.get("counts", {})
	var problems = doc.get("problems", [])
	var title := "SPU jobs"
	if doc.get("title"):
		title += " (%s)" % doc["title"]
	var summary := "%d native, %d stopgap, %d null, %d missing of %d jobs" % [_n(c, "native"), _n(c, "stopgap"),
		_n(c, "null") + _n(c, "null_zero"), _n(c, "missing"), _n(c, "layout")]
	if c is Dictionary and c.has("native_gated"):
		summary += "; %d native with a passing gate" % _n(c, "native_gated")
	if doc.get("milestone"):
		summary += "; milestone %s" % doc["milestone"]
	return {"title": title, "summary": summary, "details": _details(problems),
		"state": "fail" if problems is Array and problems.size() > 0 else "pass"}


static func _imports(doc: Dictionary) -> Dictionary:
	var c = doc.get("counts", {})
	var problems = doc.get("problems", [])
	var title := "Imports and syscalls"
	if doc.get("title"):
		title += " (%s)" % doc["title"]
	var summary := "%d imports: %d native, %d reviewed stubs, %d missing" % [_n(c, "imports"), _n(c, "native"),
		_n(c, "reviewed_stub"), _n(c, "missing")]
	if c is Dictionary and c.has("syscalls"):
		summary += "; %d syscalls: %d native, %d reviewed stubs, %d missing" % [_n(c, "syscalls"),
			_n(c, "syscall_native"), _n(c, "syscall_reviewed_stub"), _n(c, "syscall_missing")]
	var details := _details(problems)
	if doc.get("fatal"):
		details.insert(0, "Latest boot stopped on: %s" % doc["fatal"])
	return {"title": title, "summary": summary, "details": details,
		"state": "fail" if (problems is Array and problems.size() > 0) or doc.get("fatal") else "pass"}


## The JSON files the entries name: a file as it is, a folder's *.json files (not its subfolders). A relative entry
## is relative to `base` (the project folder). Missing entries are skipped.
static func files(entries: PackedStringArray, base: String) -> PackedStringArray:
	var out := PackedStringArray()
	for entry in entries:
		var path: String = entry if entry.is_absolute_path() else base.path_join(entry).simplify_path()
		if DirAccess.dir_exists_absolute(path):
			var names := DirAccess.get_files_at(path)
			names.sort()
			for name in names:
				if name.get_extension() == "json":
					out.append(path.path_join(name))
		elif FileAccess.file_exists(path):
			out.append(path)
	return out


## A string that changes whenever a report file is added, removed or rewritten (for polling).
static func signature(paths: PackedStringArray) -> String:
	var parts := PackedStringArray()
	for path in paths:
		parts.append("%s@%d" % [path, FileAccess.get_modified_time(path)])
	return "\n".join(parts)


## Rows for every known report in `paths`, the newest file per schema and title, in SCHEMAS order.
static func collect(paths: PackedStringArray) -> Array:
	var newest := {}
	var broken: Array = []
	for path in paths:
		var parser := JSON.new()
		var error := parser.parse(FileAccess.get_file_as_string(path))      # quiet: no engine error per bad file
		var doc = parser.data if error == OK else null
		var modified := FileAccess.get_modified_time(path)
		if not doc is Dictionary:
			var why := "not a JSON object" if error == OK else "not valid JSON (line %d: %s)" % [
				parser.get_error_line(), parser.get_error_message()]
			broken.append({"title": path.get_file(), "state": "fail", "summary": why,
				"details": PackedStringArray(), "file": path, "modified": modified, "order": SCHEMAS.size()})
			continue
		var row := summarize(doc)
		if row.is_empty():
			continue
		row["file"] = path
		row["modified"] = modified
		row["order"] = SCHEMAS.find(String(doc["schema"]))
		var key := "%s|%s" % [doc["schema"], row["title"]]
		if not newest.has(key) or int(newest[key]["modified"]) < modified:
			newest[key] = row
	var rows: Array = newest.values() + broken
	rows.sort_custom(func(a, b): return a["title"] < b["title"] if a["order"] == b["order"] else a["order"] < b["order"])
	return rows
