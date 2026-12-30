extends SceneTree
## The viewer on its own: the demo yard, poses from JSON, flying and the R reset, reading and framing a GLB, and the
## refusals. Run headless: godot --headless --path PROJECT --script res://addons/port_kit/test/check_viewer.gd

const Viewer := preload("res://addons/port_kit/viewer/viewer.gd")
var failures := 0

func check(ok: bool, label: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL ", label)

func _initialize() -> void:
	run.call_deferred()

func write_json(path: String, value) -> String:
	var file := FileAccess.open(path, FileAccess.WRITE)
	file.store_string(JSON.stringify(value) if typeof(value) != TYPE_STRING else value)
	file.close()
	return path

func run() -> void:
	var viewer: Node3D = Viewer.new()
	viewer.use_command_line = false
	root.add_child(viewer)
	await process_frame
	check(viewer.initialized, "initialised without arguments")
	check(viewer.camera.is_current(), "its camera is current")
	check(viewer.find_children("*", "MeshInstance3D", true, false).size() > 50, "the demo yard is built")
	check(viewer.camera.position.is_equal_approx(Vector3(0, 2, 15)), "the yard's starting camera")

	var home: Transform3D = viewer.camera.transform
	viewer.fly(Vector3.FORWARD, 0.5, false)
	var walked: Vector3 = viewer.camera.position
	check(not viewer.camera.transform.is_equal_approx(home), "flying moves the camera")
	viewer.camera.transform = home
	viewer.fly(Vector3.FORWARD, 0.5, true)
	check(is_equal_approx((viewer.camera.position - home.origin).length(), 4 * (walked - home.origin).length()),
		"Shift flies four times as far")
	viewer.camera.fov = 90
	var key := InputEventKey.new()
	key.physical_keycode = KEY_R
	key.pressed = true
	Input.parse_input_event(key)
	Input.flush_buffered_events()
	await process_frame
	check(viewer.camera.transform.is_equal_approx(home) and is_equal_approx(viewer.camera.fov, 70.0), "R resets")

	var pose := write_json("user://pose.json", {"eye": [1.0, 2.0, 3.0], "target": [4.0, 2.0, -3.0], "fov": 55.0})
	check(viewer.load_pose(pose), "a valid pose loads")
	check(viewer.camera.position.is_equal_approx(Vector3(1, 2, 3)) and is_equal_approx(viewer.camera.fov, 55.0),
		"the pose's eye and field of view")
	check((-viewer.camera.global_basis.z).is_equal_approx(Vector3(3, 0, -6).normalized()), "the pose's target")
	for bad in ['{"eye": [1.0, 2.0, 3.0], "target": [1.0, 9.0, 3.0], "fov": 55.0}',
			'{"eye": [0.0, 0.0, 0.0], "target": [0.0, 0.0, 0.0], "fov": 55.0}',
			'{"eye": [0.0, 0.0, 0.0], "target": [1.0, 0.0, 0.0], "fov": 0.5}',
			'{"eye": [0.0, 0.0], "target": [1.0, 0.0, 0.0], "fov": 55.0}',
			'{"eye": [0.0, 0.0, 0.0], "target": [1.0, 0.0, 0.0], "fov": "wide"}',
			'[1, 2, 3]', 'not json']:
		check(not viewer.load_pose(write_json("user://bad.json", bad)), "refused pose " + bad)
	check(not viewer.load_pose("user://missing.json"), "a missing pose file")

	var scene := Node3D.new()
	var part := MeshInstance3D.new()
	var box := BoxMesh.new()
	box.size = Vector3(4, 2, 6)
	part.mesh = box
	part.position = Vector3(30, 1, -20)
	scene.add_child(part)
	part.owner = scene
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	check(doc.append_from_scene(scene, state) == OK, "export a synthetic GLB")
	var glb := ProjectSettings.globalize_path("user://box.glb")
	check(doc.write_to_filesystem(state, glb) == OK, "write the GLB")
	scene.free()
	var read: Node3D = viewer.read_scene(glb)
	check(read != null, "read the GLB")
	if read != null:
		root.add_child(read)
		check(read.find_children("*", "MeshInstance3D", true, false).size() == 1, "one mesh in the GLB")
		check(viewer.frame_scene(read), "frame the GLB")
		var target := Vector3(30, 1, -20)
		check(viewer.camera.is_position_in_frustum(target), "the box is in view after framing")
	check(viewer.read_scene(ProjectSettings.globalize_path("user://pose.json")) == null, "a non-GLB path is refused")
	check(viewer.read_scene("/nonexistent/x.glb") == null, "a missing GLB is refused")

	# The command line after --: a GLB, then --pose FILE and --plan FILE, each at most once and in either order.
	var none := {"glb": "a.glb", "pose": "", "plan": ""}
	for good in [[["a.glb"], none],
			[["a.glb", "--pose", "p.json"], {"glb": "a.glb", "pose": "p.json", "plan": ""}],
			[["a.glb", "--plan", "q.json"], {"glb": "a.glb", "pose": "", "plan": "q.json"}],
			[["a.glb", "--plan", "q.json", "--pose", "p.json"], {"glb": "a.glb", "pose": "p.json", "plan": "q.json"}]]:
		check(viewer.scene_arguments(PackedStringArray(good[0])) == good[1], "arguments " + str(good[0]))
	for bad in [[], ["--pose", "p.json"], ["a.glb", "--pose"], ["a.glb", "--plan", "q.json", "--plan", "r.json"],
			["a.glb", "--other", "x"], ["a.glb", "pose", "p.json"], ["a.glb", "b.glb"],
			["a.glb", "--pose", "p.json", "--plan"]]:
		check(viewer.scene_arguments(PackedStringArray(bad)).is_empty(), "refused arguments " + str(bad))

	# Engine versions in animation plans: numbers, a missing patch read as 0, anything else malformed.
	check(viewer.engine_key("4.7.2") == [4, 7, 2] and viewer.engine_key("4.7.2") == viewer.engine_key("4.7.2"),
		"engine 4.7.2")
	check(viewer.engine_key("4.8") == viewer.engine_key("4.8.0"), "engine 4.8 is 4.8.0")
	check(viewer.engine_key("4.7.2") != viewer.engine_key("4.7.3"), "engine 4.7.2 is not 4.7.3")
	check(viewer.engine_key("10.0.12") == [10, 0, 12], "engine 10.0.12")
	for bad in ["4", "4.7.2.1", "4.7.x", "v4.7", "4.07", "4.7.2-stable", "", " 4.7", "4.7.2.stable.official",
			"4.7.2\n", "4.7\n", "4.7.2\n\n"]:
		check(viewer.engine_key(bad).is_empty(), "malformed engine " + bad.c_escape())

	# Planned rates: one of the plan's candidates, which hold the base rates (others are recorded hints).
	var base := {"candidates": [30.0, 60.0, 120.0]}
	var hinted := {"candidates": [25, 30, 60, 120]}
	for good in [[base, 30.0], [base, 60.0], [base, 120.0], [hinted, 25.0]]:
		check(viewer.planned_rate(good[0], good[1]), "planned rate " + str(good))
	for bad in [[base, 25.0], [base, 45.0], [base, 1.0], [hinted, 50.0], [{"candidates": [60]}, 60.0],
			[{"candidates": [25, 30, 60, 120, 130]}, 25.0], [{"candidates": [30, 60, 90.5, 120]}, 60.0],
			[{"candidates": "30,60,120"}, 60.0], [{}, 60.0], [{"candidates": [30, 60, 120, "45"]}, 60.0]]:
		check(not viewer.planned_rate(bad[0], bad[1]), "unplanned rate " + str(bad))

	# The key-time tolerance a linear-grid-v1 plan was made with: exactly the planner's (1e-5 s, two float32 steps).
	var tolerance := {"time_tolerance_s": 0.00001, "time_tolerance_ulps": 2}
	check(viewer.planned_tolerance(tolerance), "planned tolerance")
	check(viewer.planned_tolerance(JSON.parse_string('{"time_tolerance_s": 1e-05, "time_tolerance_ulps": 2}')),
		"planned tolerance as the planner writes it")
	for bad in [{"time_tolerance_s": 0.0001, "time_tolerance_ulps": 2}, {"time_tolerance_s": 0.00001,
			"time_tolerance_ulps": 3}, {"time_tolerance_s": 0.00001, "time_tolerance_ulps": 0},
			{"time_tolerance_ulps": 2}, {"time_tolerance_s": 0.00001}, {"time_tolerance_s": "1e-05",
			"time_tolerance_ulps": 2}, {"time_tolerance_s": 0.00001, "time_tolerance_ulps": 2.5}, {}]:
		check(not viewer.planned_tolerance(bad), "other tolerance " + str(bad))
	print("Viewer failures = ", failures)
	quit(1 if failures else 0)
