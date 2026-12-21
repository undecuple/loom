extends SceneTree
# Dump frames of a scene on a real (hidden or not) display.
#
#   godot --path PROJECT --display-driver x11 --windowed --resolution WxH --rendering-method gl_compatibility \
#         --fixed-fps 60 --audio-driver Dummy --script capture/frames.gd -- \
#         --scene res://scene.tscn --out /abs/folder --frames 5,30[,...] [--prefix frame]
#
# Writes PREFIX_NNNNN.png for each listed frame (counted in rendered frames after the scene is added) and
# frames.json with the renderer, adapter, window size and file list. Exit 0 on success, 1 on a failed save,
# 2 on bad arguments or a headless display. Use --fixed-fps so frame N means the same game time every run.

func _initialize() -> void:
	run.call_deferred()

func option(args: PackedStringArray, name: String, fallback: String) -> String:
	var i := args.find(name)
	return args[i + 1] if i >= 0 and i + 1 < args.size() else fallback

func fail(code: int, text: String) -> void:
	printerr("frames.gd: ", text)
	quit(code)

func run() -> void:
	var args := OS.get_cmdline_user_args()
	var scene_path := option(args, "--scene", "")
	var out := option(args, "--out", "")
	var prefix := option(args, "--prefix", "frame")
	var wanted: Array[int] = []
	for part in option(args, "--frames", "").split(",", false):
		if not part.is_valid_int() or int(part) < 1:
			return fail(2, "--frames takes positive whole numbers, e.g. 5,30")
		wanted.append(int(part))
	wanted.sort()
	if scene_path == "" or out == "" or wanted.is_empty():
		return fail(2, "usage: -- --scene res://x.tscn --out /abs/folder --frames 5,30")
	if DisplayServer.get_name() == "headless":
		return fail(2, "needs a display; run under capture/run.sh")
	if DirAccess.make_dir_recursive_absolute(out) != OK:
		return fail(2, "cannot create " + out)
	var packed := load(scene_path) as PackedScene
	if packed == null:
		return fail(2, "cannot load " + scene_path)
	root.add_child(packed.instantiate())
	var files := []
	var frame := 0
	for target in wanted:
		while frame < target:
			await RenderingServer.frame_post_draw
			frame += 1
		var image := root.get_texture().get_image()
		image.convert(Image.FORMAT_RGB8)
		var name := "%s_%05d.png" % [prefix, target]
		if image.save_png(out.path_join(name)) != OK:
			return fail(1, "cannot write " + name)
		files.append(name)
		print("frames.gd: ", name, " ", image.get_size())
	var info := {
		"scene": scene_path, "frames": wanted, "files": files,
		"renderer": RenderingServer.get_current_rendering_method(),
		"driver": RenderingServer.get_current_rendering_driver_name(),
		"adapter": RenderingServer.get_video_adapter_name(),
		"api": RenderingServer.get_video_adapter_api_version(),
		"godot": Engine.get_version_info().string,
		"size": [root.size.x, root.size.y],
		"fixed_fps": Engine.physics_ticks_per_second if OS.get_cmdline_args().has("--fixed-fps") else 0,
	}
	var file := FileAccess.open(out.path_join("frames.json"), FileAccess.WRITE)
	if file == null:
		return fail(1, "cannot write frames.json")
	file.store_string(JSON.stringify(info, " ") + "\n")
	file.close()
	quit(0)
