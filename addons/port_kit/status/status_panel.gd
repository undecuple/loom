@tool
extends VBoxContainer
## The port status panel: lift counts, SPU job status and import coverage from the port's own report files, one row
## each with its state, summary and details. port_kit's editor plugin shows it as the "Port status" dock; it is a
## plain Control, so a port's tools can also show it outside the editor.
##
## The reports come from the files and folders in the project setting port_kit/status/reports (a folder's *.json
## files are read; relative paths are relative to the project folder). The default, ../local/status, is the port
## repository's ignored local/ folder: write each tool's --json report there. The panel rereads when a file changes.

const Model := preload("status_model.gd")
const SETTING := "port_kit/status/reports"
const DEFAULT := ["../local/status"]
const STATE_TEXT := {"pass": "PASS", "fail": "FAIL", "info": "INFO"}
const STATE_COLOR := {"pass": Color(0.45, 0.8, 0.45), "fail": Color(0.95, 0.4, 0.4), "info": Color(0.6, 0.7, 0.9)}

var tree: Tree
var note: Label
var _signature := ""


func _init() -> void:
	name = "PortStatus"
	var bar := HBoxContainer.new()
	var button := Button.new()
	button.text = "Refresh"
	button.pressed.connect(refresh)
	bar.add_child(button)
	note = Label.new()
	note.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	note.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	bar.add_child(note)
	add_child(bar)
	tree = Tree.new()
	tree.columns = 2
	tree.hide_root = true
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.set_column_expand(0, false)
	tree.set_column_custom_minimum_width(0, 200)
	add_child(tree)
	var timer := Timer.new()
	timer.wait_time = 3.0
	timer.autostart = true
	timer.timeout.connect(_poll)
	add_child(timer)


func _ready() -> void:
	refresh()


static func entries() -> PackedStringArray:
	if ProjectSettings.has_setting(SETTING):
		return PackedStringArray(ProjectSettings.get_setting(SETTING))
	return PackedStringArray(DEFAULT)


func report_files() -> PackedStringArray:
	return Model.files(entries(), ProjectSettings.globalize_path("res://"))


func _poll() -> void:
	if is_visible_in_tree() and Model.signature(report_files()) != _signature:
		refresh()


func refresh() -> void:
	var paths := report_files()
	_signature = Model.signature(paths)
	var rows := Model.collect(paths)
	tree.clear()
	var root := tree.create_item()
	for row in rows:
		var item := tree.create_item(root)
		item.set_text(0, "%s  %s" % [STATE_TEXT[row["state"]], row["title"]])
		item.set_custom_color(0, STATE_COLOR[row["state"]])
		item.set_text(1, row["summary"])
		item.set_tooltip_text(1, "%s\n%s" % [row["file"], Time.get_datetime_string_from_unix_time(row["modified"], true)])
		for line in row["details"]:
			var sub := tree.create_item(item)
			sub.set_text(1, line)
		item.collapsed = row["state"] != "fail"
	if rows.is_empty():
		note.text = "No reports. Write lift_coverage, job_status and import_status --json reports into %s" % \
			", ".join(entries())
	else:
		var failed := rows.filter(func(r): return r["state"] == "fail").size()
		note.text = "%d reports, %d failing" % [rows.size(), failed]
