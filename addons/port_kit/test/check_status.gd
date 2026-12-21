extends SceneTree
## The port status dock's model and panel on synthetic reports (no game data): each known schema's row and state,
## the newest report per schema, unknown files skipped, a broken file shown as failed, details capped, and the panel
## filled from a folder named in the project setting, and lift_coverage.py's audit verdicts agreeing with the dock.
## Run headless: godot --headless --path PROJECT --script res://addons/port_kit/test/check_status.gd

const Model := preload("res://addons/port_kit/status/status_model.gd")
const StatusPanel := preload("res://addons/port_kit/status/status_panel.gd")

var failures := 0


func check(ok: bool, label: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL ", label)


func write(path: String, data) -> void:
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(data if data is String else JSON.stringify(data))
	f.close()


## lift_coverage.py's own reports for a matching, a mismatched and an empty audit log (run_test.sh writes them with
## test_lift_coverage.py --status-cases): the dock's state must agree with the tool's exit code and last line.
func check_lift_cases(folder: String) -> void:
	if folder.is_empty():
		print("lift cases: skipped (PORT_KIT_LIFT_CASES is not set)")
		return
	var cases = JSON.parse_string(FileAccess.get_file_as_string(folder.path_join("cases.json")))
	check(cases is Array and cases.size() == 3, "three lift cases in %s" % folder)
	if not cases is Array:
		return
	var agree := 0
	for case in cases:
		var doc = JSON.parse_string(FileAccess.get_file_as_string(folder.path_join(case["name"] + ".json")))
		var state: String = Model.summarize(doc)["state"] if doc is Dictionary else "missing"
		var passed: bool = int(case["rc"]) == 0
		var ok: bool = state == ("pass" if passed else "fail") and (case["last"] == "LIFT-COVERAGE OK") == passed
		check(ok, "lift case %s: exit %d, last line %s, dock %s" % [case["name"], case["rc"], case["last"], state])
		agree += 1 if ok else 0
	print("lift cases: %d agree" % agree)


func _initialize() -> void:
	var lift := {"schema": "loom.lift-coverage/1", "counts": {"lifted functions": 9, "functions.json entries": 10,
		"gap": 2, "mid": 1, "markers": 0}}
	var row := Model.summarize(lift)
	check(row["state"] == "info" and row["summary"].begins_with("9 lifted of 10 listed"), "lift without a gate")
	lift["gate"] = {"failures": ["lifted functions 9 < min 10"]}
	row = Model.summarize(lift)
	check(row["state"] == "fail" and row["details"][0] == "lifted functions 9 < min 10", "lift gate failure")
	lift["gate"] = {"failures": []}
	check(Model.summarize(lift)["state"] == "pass", "lift gate pass")
	lift["gate"] = {}                                                          # planted: no failure list
	check(Model.summarize(lift)["state"] == "fail", "lift gate without a failure list")
	lift["gate"] = "ok"                                                        # planted: not an object
	check(Model.summarize(lift)["state"] == "fail", "lift gate that is not an object")
	check_lift_cases(OS.get_environment("PORT_KIT_LIFT_CASES"))

	var jobs := {"schema": "loom.job-status/1", "title": "demo", "milestone": "M3", "problems": [],
		"counts": {"layout": 10, "native": 1, "stopgap": 9, "null": 0, "null_zero": 0, "missing": 0}}
	row = Model.summarize(jobs)
	check(row["state"] == "pass" and row["title"] == "SPU jobs (demo)", "jobs pass")
	check(row["summary"] == "1 native, 9 stopgap, 0 null, 0 missing of 10 jobs; milestone M3", "jobs summary")
	var many := []
	for i in 60:
		many.append("02:%06x: missing native job" % i)
	jobs["problems"] = many                                                    # planted: 60 problems
	row = Model.summarize(jobs)
	check(row["state"] == "fail" and row["details"].size() == Model.MAX_DETAILS + 1, "jobs details capped")
	check(row["details"][-1] == "... and 10 more", "jobs cap line")

	var imports := {"schema": "loom.import-status/1", "title": "demo", "problems": [], "fatal": null,
		"counts": {"imports": 5, "native": 4, "reviewed_stub": 1, "missing": 0}}
	check(Model.summarize(imports)["state"] == "pass", "imports pass")
	imports["fatal"] = "import-unresolved cellFoo 0x12345678"                  # planted: a fatal boot report
	row = Model.summarize(imports)
	check(row["state"] == "fail" and row["details"][0].begins_with("Latest boot stopped on"), "imports fatal")
	check(Model.summarize({"schema": "loom.titles/1"}).is_empty(), "unknown schema gives no row")

	var dir := OS.get_user_data_dir().path_join("status-check")
	DirAccess.make_dir_recursive_absolute(dir.path_join("sub"))
	for name in DirAccess.get_files_at(dir):
		DirAccess.remove_absolute(dir.path_join(name))
	imports["fatal"] = null
	write(dir.path_join("a-old-jobs.json"), jobs)
	write(dir.path_join("imports.json"), imports)
	write(dir.path_join("baseline.json"), {"schema": "loom.lift-baseline/1"})  # a known tool's other file: skipped
	write(dir.path_join("broken.json"), "{not json")                          # planted: a broken report
	write(dir.path_join("notes.txt"), "not a report")
	write(dir.path_join("sub").path_join("lift.json"), lift)                  # subfolders are not read
	jobs["problems"] = []
	OS.delay_msec(1100)                                                       # modified times have 1 s steps
	write(dir.path_join("b-new-jobs.json"), jobs)
	var paths := Model.files(PackedStringArray(["status-check", "missing-folder"]), OS.get_user_data_dir())
	check(paths.size() == 5, "five JSON files in the folder, got %d" % paths.size())
	var rows := Model.collect(paths)
	var titles := rows.map(func(r): return "%s %s" % [r["state"], r["title"]])
	check(titles == ["pass SPU jobs (demo)", "pass Imports and syscalls (demo)", "fail broken.json"],
		"rows: %s" % [titles])
	check(rows[0]["file"].ends_with("b-new-jobs.json"), "the newest job report wins")
	check(rows[2]["summary"].begins_with("not valid JSON (line "), "broken: %s" % rows[2]["summary"])
	var before := Model.signature(paths)
	OS.delay_msec(1100)
	write(dir.path_join("imports.json"), imports)
	check(Model.signature(paths) != before, "a rewritten report changes the signature")

	ProjectSettings.set_setting(StatusPanel.SETTING, PackedStringArray([dir]))
	var panel = StatusPanel.new()
	root.add_child(panel)
	panel.refresh()
	var shown := 0
	var item: TreeItem = panel.tree.get_root().get_first_child()
	while item:
		shown += 1
		item = item.get_next()
	check(shown == 3, "the panel shows three rows, got %d" % shown)
	check(panel.note.text == "3 reports, 1 failing", "panel note: %s" % panel.note.text)
	ProjectSettings.set_setting(StatusPanel.SETTING, PackedStringArray([dir.path_join("nothing-here")]))
	panel.refresh()
	check(panel.note.text.begins_with("No reports."), "empty panel note")
	panel.queue_free()

	print("status checks: failures = ", failures)
	quit(1 if failures else 0)
