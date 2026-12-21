extends SceneTree
## The start menu: keys, pad and mouse, the Controls page, Esc back to the menu, and UI packs (accepted, another
## title's, a broken glyph). From rc-godot tests/check_menu.gd (adba1f2), with counted checks.

var failures := 0

func check(ok: bool, label: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL ", label)

func _initialize() -> void:
	run.call_deferred()

func key(code: Key) -> InputEventKey:
	var event := InputEventKey.new()
	event.keycode = code
	event.pressed = true
	return event

func run() -> void:
	var boot = preload("res://addons/port_kit/viewer/menu_viewer.gd").new()
	boot.use_command_line = false
	root.add_child(boot)
	await process_frame
	var m = boot.menu
	check(m.visible and not boot.controls.visible, "the menu shows first")
	m.handle(key(KEY_DOWN))
	check(m.selected == 1, "down selects Controls")
	m.handle(key(KEY_ENTER))
	check(m.instructions, "Enter opens Controls")
	var pad := InputEventJoypadButton.new()
	pad.pressed = true
	pad.button_index = JOY_BUTTON_B
	m.handle(pad)
	check(m.pad and not m.instructions, "pad B closes Controls and switches to pad prompts")
	m.handle(key(KEY_UP))
	check(not m.pad and m.selected == 0, "a key switches back; up selects Open viewer")
	var before: Transform3D = boot.camera.transform
	boot._process(0.5)
	check(boot.camera.transform == before, "no flying while the menu is open")
	m.handle(key(KEY_ENTER))
	check(not m.visible and boot.controls.visible, "Enter opens the viewer")
	boot._input(key(KEY_ESCAPE))
	check(m.visible and not boot.controls.visible, "Esc returns to the menu")

	var dir := "user://ui-fixture/"
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(dir))
	var file := FileAccess.open(dir + "menu.json", FileAccess.WRITE)
	file.store_string(JSON.stringify({"schema": 1, "title": "sample", "labels": {"start": "Inspect scene"}}))
	file.close()
	var image := Image.create(30, 18, false, Image.FORMAT_RGBA8)
	image.fill(Color.SEA_GREEN)
	check(image.save_png(dir + "pad_accept.png") == OK, "write a glyph")
	check(not m.read_pack(dir, "other"), "another title's pack is refused")
	check(m.read_pack(dir, "sample"), "the title's pack is read")
	check(m.labels.start == "Inspect scene" and m.glyphs.pad_accept.get_width() == 30, "its label and glyph")
	file = FileAccess.open(dir + "key_back.png", FileAccess.WRITE)
	file.store_8(0)
	file.close()
	check(not m.read_pack(dir, "sample"), "a broken glyph refuses the pack")
	check(m.labels.start == "Inspect scene" and m.glyphs.size() == 1, "and leaves the last good pack")
	file = FileAccess.open(dir + "menu.json", FileAccess.WRITE)
	file.store_string(JSON.stringify({"schema": 1, "title": "sample", "labels": {"start": "x".repeat(31)}}))
	file.close()
	check(not m.read_pack(dir, "sample"), "an over-long label is refused")
	print("Menu failures = ", failures)
	quit(1 if failures else 0)
