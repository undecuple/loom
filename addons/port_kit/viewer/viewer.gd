extends Node3D
## A scene viewer: a fly camera over a GLB given on the command line (godot ... -- scene.glb [--pose pose.json]),
## or over the procedural demo yard when no arguments are given. Framing fits every visible mesh in view, poses come
## from JSON {"eye": [x,y,z], "target": [x,y,z], "fov": degrees}, and R returns to the first camera.
## Moved from rc-godot (tooling/viewer.gd, 015750d) under MIT.

## Read the GLB path and pose from the command line. Turn off to embed the viewer in another scene or test.
@export var use_command_line := true

var camera := Camera3D.new()
var force_glb := false
var controls := Label.new()
var home: Transform3D
var home_fov := 70.0
var initialized := false
var speed := 7.0

func read_scene(path: String) -> Node3D:
	if path.get_extension().to_lower() != "glb" or not FileAccess.file_exists(path):
		return null
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	if doc.append_from_file(path, state) != OK:
		return null
	return doc.generate_scene(state) as Node3D

func set_pose(eye: Vector3, target: Vector3, vertical_fov: float) -> bool:
	if not eye.is_finite() or not target.is_finite() or not is_finite(vertical_fov):
		return false
	if vertical_fov < 1 or vertical_fov > 179:
		return false
	var direction := (target-eye).normalized()
	if not direction.is_finite() or direction.cross(Vector3.UP).length_squared() < 0.000001:
		return false
	camera.look_at_from_position(eye, target)
	camera.fov = vertical_fov
	return true

func usable_bounds(box: AABB) -> bool:
	if not box.is_finite() or not box.end.is_finite():
		return false
	# Flat meshes such as floors are valid. Points and lines are not.
	var size := box.size
	return size.x >= 0 and size.y >= 0 and size.z >= 0 and (int(size.x>0)+int(size.y>0)+int(size.z>0))>=2

func frame_scene(root: Node3D) -> bool:
	var bounds := AABB()
	var first := true
	var parts := root.find_children("*", "MeshInstance3D", true, false)
	if root is MeshInstance3D:
		parts.append(root)
	for part in parts:
		if part.mesh == null or not part.is_visible_in_tree() or (part.layers & camera.cull_mask)==0:
			continue
		var local_box: AABB = part.get_aabb()
		if not usable_bounds(local_box) or not part.global_transform.is_finite():
			return false
		var box: AABB = part.global_transform * local_box
		if not usable_bounds(box):
			return false
		bounds = box if first else bounds.merge(box)
		first = false
	var radius := bounds.size.length()*0.5
	var viewport_size := camera.get_viewport().get_visible_rect().size
	if first or not is_finite(radius) or radius <= 0.000005 or viewport_size.x <= 0 or viewport_size.y <= 0:
		return false
	# Fit a sphere inside the narrower of the two projection angles.
	var aspect := viewport_size.aspect()
	if camera.keep_aspect == Camera3D.KEEP_WIDTH:
		aspect = 1.0/aspect
	var half_angle := atan(tan(deg_to_rad(35.0))*minf(1.0,aspect))
	var offset := Vector3(0,0.55,2)
	var distance := radius*maxf(offset.length(),1.05/sin(half_angle))
	var center := bounds.get_center()
	if not set_pose(center + offset.normalized()*distance, center, 70):
		return false
	camera.near = radius*0.001
	camera.far = maxf(radius*100,distance+radius*2)
	speed = radius*0.5
	return true

func load_pose(path: String) -> bool:
	if not FileAccess.file_exists(path):
		return false
	var pose = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not pose is Dictionary or typeof(pose.get("fov"))!=TYPE_FLOAT:
		return false
	for key in ["eye","target"]:
		if not pose.get(key) is Array or pose[key].size()!=3:
			return false
		for n in pose[key]:
			if typeof(n)!=TYPE_FLOAT or not is_finite(n):
				return false
	var eye := Vector3(pose.eye[0],pose.eye[1],pose.eye[2])
	var target := Vector3(pose.target[0],pose.target[1],pose.target[2])
	return set_pose(eye,target,pose.fov)

func _ready() -> void:
	var world := Environment.new()
	world.background_mode = Environment.BG_SKY
	world.sky = Sky.new()
	world.sky.sky_material = ProceduralSkyMaterial.new()
	world.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
	camera.environment = world
	add_child(camera)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-42,-32,0)
	sun.shadow_enabled = true
	add_child(sun)
	add_child(controls)
	var args := OS.get_cmdline_user_args() if use_command_line else PackedStringArray()
	if args.is_empty():
		var yard := preload("demo_yard.gd").new()
		add_child(yard)
		yard.build()
		set_pose(Vector3(0,2,15), Vector3(0,2.8,-8), 70)
	elif args.size() == 1 or (args.size()==3 and args[1]=="--pose"):
		var scene := read_scene(args[0])
		if scene != null:
			add_child(scene)
		if scene == null or not frame_scene(scene):
			printerr("Expected a readable GLB with visible geometry: ",args[0])
			get_tree().quit(2)
			return
		if args.size()==3 and not load_pose(args[2]):
			printerr("Invalid scene camera")
			get_tree().quit(2)
			return
	else:
		printerr("Pass a GLB path and optionally --pose FILE after --")
		get_tree().quit(2)
		return
	camera.make_current()
	home = camera.transform
	home_fov = camera.fov
	var help := controls
	help.text = ProjectSettings.get_setting("application/config/name") + "   |    RMB  Look     WASD  Fly     Q/E  Down/Up     Shift  Boost     R  Reset     Esc  Exit"
	help.add_theme_color_override("font_outline_color", Color.BLACK)
	help.add_theme_constant_override("outline_size", 5)
	initialized = true

func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_RIGHT:
		Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if event.pressed else Input.MOUSE_MODE_VISIBLE
	if event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		camera.rotation.y -= event.relative.x*0.003
		camera.rotation.x = clampf(camera.rotation.x-event.relative.y*0.003,-1.56,1.56)
	if event.is_action_pressed("ui_cancel"):
		get_tree().quit()
	if event is InputEventKey and event.pressed and event.physical_keycode == KEY_R:
		camera.transform = home
		camera.fov = home_fov

func axis(positive: Key, negative: Key) -> int:
	return int(Input.is_physical_key_pressed(positive))-int(Input.is_physical_key_pressed(negative))

func fly(local: Vector3, delta: float, boost: bool) -> void:
	camera.position += camera.basis * local.limit_length() * speed * delta * (4 if boost else 1)

func _process(delta: float) -> void:
	fly(Vector3(axis(KEY_D,KEY_A),axis(KEY_E,KEY_Q),axis(KEY_S,KEY_W)),delta,Input.is_key_pressed(KEY_SHIFT))

func world_scene(folder: String) -> Node3D:
	if force_glb:
		return read_scene(ProjectSettings.globalize_path(folder+"station.glb"))
	var packed := load(folder+"world.scn") as PackedScene
	return packed.instantiate() as Node3D if packed else null
