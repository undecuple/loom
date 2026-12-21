@tool
extends EditorPlugin
## port_kit's editor part: the "Port status" dock (status/status_panel.gd), showing the port's lift counts, SPU job
## status and import coverage from its own report files. Everything else in the addon (scenes, scripts, native
## sources) works whether or not the plugin is enabled.

const StatusPanel := preload("status/status_panel.gd")

var _dock: EditorDock


func _enter_tree() -> void:
	if not ProjectSettings.has_setting(StatusPanel.SETTING):
		ProjectSettings.set_setting(StatusPanel.SETTING, PackedStringArray(StatusPanel.DEFAULT))
	ProjectSettings.set_initial_value(StatusPanel.SETTING, PackedStringArray(StatusPanel.DEFAULT))
	ProjectSettings.add_property_info({"name": StatusPanel.SETTING, "type": TYPE_PACKED_STRING_ARRAY})
	_dock = EditorDock.new()
	_dock.title = "Port status"
	_dock.layout_key = "port_kit_status"
	_dock.default_slot = EditorDock.DOCK_SLOT_RIGHT_UL
	_dock.add_child(StatusPanel.new())
	add_dock(_dock)


func _exit_tree() -> void:
	if _dock:
		remove_dock(_dock)
		_dock.queue_free()
		_dock = null
