extends SceneTree
## The addon's plugin entry: plugin.cfg names Loom's version and a script that is an EditorPlugin, and the copy was
## installed by localbuild/use/install_addon.py (its stamp lists plugin.cfg).
## Run headless: godot --headless --path PROJECT --script res://addons/port_kit/test/check_plugin.gd

var failures := 0

func check(ok: bool, label: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL ", label)

func _initialize() -> void:
	var cfg := ConfigFile.new()
	check(cfg.load("res://addons/port_kit/plugin.cfg") == OK, "plugin.cfg loads")
	check(cfg.get_value("plugin", "name", "") == "port_kit", "plugin name")
	check(String(cfg.get_value("plugin", "version", "")).count(".") == 2, "plugin version is x.y.z")
	var path := "res://addons/port_kit/" + String(cfg.get_value("plugin", "script", ""))
	var script := load(path) as Script
	check(script != null, "plugin script loads")
	check(script != null and script.get_instance_base_type() == &"EditorPlugin", "plugin script extends EditorPlugin")
	var stamp := FileAccess.get_file_as_string("res://addons/port_kit/.loom-addon.json")
	var parsed = JSON.parse_string(stamp)
	check(parsed is Dictionary and parsed.get("files", {}).has("plugin.cfg"), "installed by install_addon.py")
	print("plugin checks: failures = ", failures)
	quit(1 if failures else 0)
