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
	print("Viewer failures = ", failures)
	quit(1 if failures else 0)
