extends SceneTree
# Frame-time bench: per-frame interval, viewport CPU and GPU time, draw calls, primitives and video memory.
#
#   godot --path PROJECT --display-driver x11 --resolution 1920x1080 --rendering-method gl_compatibility \
#         --audio-driver Dummy --script capture/bench.gd -- \
#         --scene res://scene.tscn --out /abs/bench.json [--warmup 90] [--samples 240] [--label NAME]
#
# Never pass --fixed-fps: it paces frames and hides the real cost. Vsync is turned off and the frame rate is
# uncapped. If the scene's root has bench_view_count() and set_bench_view(index), each view is warmed up and
# sampled in turn; otherwise the scene is one view. A PNG of the last frame of each view is written beside the
# JSON, for checking that the views rendered what they should. Summarise with capture/bench_report.py.
# Sampled frames without window focus are counted (unfocused_frames); bench_report.py --require-focus rejects them.
# Exit 0 on success, 1 when a write failed, 2 on bad arguments.

func _initialize() -> void:
	run.call_deferred()

func option(args: PackedStringArray, name: String, fallback: String) -> String:
	var i := args.find(name)
	return args[i + 1] if i >= 0 and i + 1 < args.size() else fallback

func fail(code: int, text: String) -> void:
	printerr("bench.gd: ", text)
	quit(code)

func run() -> void:
	var args := OS.get_cmdline_user_args()
	var scene_path := option(args, "--scene", "")
	var out := option(args, "--out", "")
	var warmup := option(args, "--warmup", "90")
	var samples := option(args, "--samples", "240")
	if scene_path == "" or out == "" or not out.ends_with(".json"):
		return fail(2, "usage: -- --scene res://x.tscn --out /abs/bench.json [--warmup 90] [--samples 240]")
	if not warmup.is_valid_int() or not samples.is_valid_int() or int(warmup) < 0 or int(samples) < 10:
		return fail(2, "--warmup must be 0 or more and --samples at least 10")
	if DisplayServer.get_name() == "headless":
		return fail(2, "needs a display")
	if OS.get_cmdline_args().has("--fixed-fps"):
		return fail(2, "--fixed-fps paces frames; leave it out for a bench")
	var packed := load(scene_path) as PackedScene
	if packed == null:
		return fail(2, "cannot load " + scene_path)
	DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)
	Engine.max_fps = 0
	var rid := root.get_viewport_rid()
	RenderingServer.viewport_set_measure_render_time(rid, true)
	var start := Time.get_ticks_usec()
	var scene := packed.instantiate()
	root.add_child(scene)
	await process_frame
	var load_us := Time.get_ticks_usec() - start
	var views := 1
	if scene.has_method("bench_view_count") and scene.has_method("set_bench_view"):
		views = int(scene.bench_view_count())
	var report := {
		"label": option(args, "--label", scene_path), "scene": scene_path,
		"godot": Engine.get_version_info().string,
		"renderer": RenderingServer.get_current_rendering_method(),
		"driver": RenderingServer.get_current_rendering_driver_name(),
		"adapter": RenderingServer.get_video_adapter_name(),
		"api": RenderingServer.get_video_adapter_api_version(),
		"viewport": [root.size.x, root.size.y], "scale": root.scaling_3d_scale, "msaa": root.msaa_3d,
		"vsync": DisplayServer.window_get_vsync_mode(), "max_fps": Engine.max_fps,
		"warmup": int(warmup), "samples": int(samples), "load_us": load_us,
		"columns": ["interval_us", "cpu_ms", "gpu_ms", "draw_calls", "primitives", "video_bytes"],
		"views": [], "unfocused_frames": 0,
	}
	var base := out.get_basename()
	for view in views:
		if views > 1:
			scene.set_bench_view(view)
		for i in int(warmup):
			await process_frame
		var rows := []
		var prior := Time.get_ticks_usec()
		for i in int(samples):
			await process_frame
			var now := Time.get_ticks_usec()
			rows.append([now - prior,
				RenderingServer.viewport_get_measured_render_time_cpu(rid),
				RenderingServer.viewport_get_measured_render_time_gpu(rid),
				RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_TOTAL_DRAW_CALLS_IN_FRAME),
				RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_TOTAL_PRIMITIVES_IN_FRAME),
				RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_VIDEO_MEM_USED)])
			prior = now
			if not DisplayServer.window_is_focused():
				report.unfocused_frames += 1
		report.views.append(rows)
		await RenderingServer.frame_post_draw
		var image := root.get_texture().get_image()
		image.convert(Image.FORMAT_RGB8)
		if image.save_png("%s.view%d.png" % [base, view]) != OK:
			return fail(1, "cannot write the view image")
	var file := FileAccess.open(out, FileAccess.WRITE)
	if file == null:
		return fail(1, "cannot write " + out)
	file.store_string(JSON.stringify(report) + "\n")
	file.close()
	print("bench.gd: ", views, " view(s), ", samples, " samples each, unfocused frames ", report.unfocused_frames)
	quit(0)
