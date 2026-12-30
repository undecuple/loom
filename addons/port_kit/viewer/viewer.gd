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

## The highest animation bake rate read_scene accepts, in Hz.
const MAX_BAKE_HZ := 120.0
## The animation plans plan_rate accepts (pack/gltf/anim_plan.py): a planned rate, or the engine's own call for a
## GLB the planner could not settle.
const PLAN_SCHEMA := "loom.animation-plan/1"
const PLAN_POLICY := "linear-grid-v1"
const PLAN_FALLBACK := "engine-default"
## The rates anim_plan.py always offers; a planned rate is one of these or a hint it recorded among its candidates.
const PLAN_BASE_RATES := [30, 60, 120]
## The key-time tolerance linear-grid-v1 plans with: 1e-5 s, or two float32 steps at the key's time when wider.
const PLAN_TIME_TOLERANCE_S := 0.00001
const PLAN_TIME_TOLERANCE_ULPS := 2

## Read a GLB into a scene. Godot's import samples every animation on one grid from time 0. bake_hz 0 keeps the
## engine's default rate (30 Hz in Godot 4.7), which drops keys between grid points; a rate in (0, MAX_BAKE_HZ]
## bakes on that grid, untrimmed, with constant tracks removed. Any other rate is refused.
func read_scene(path: String, bake_hz := 0.0) -> Node3D:
	if path.get_extension().to_lower() != "glb" or not FileAccess.file_exists(path):
		return null
	if not is_finite(bake_hz) or bake_hz < 0.0 or bake_hz > MAX_BAKE_HZ:
		printerr("Animation bake rate outside (0, ", MAX_BAKE_HZ, "] Hz: ", bake_hz)
		return null
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	if doc.append_from_file(path, state) != OK:
		return null
	if bake_hz == 0.0:
		return doc.generate_scene(state) as Node3D
	return doc.generate_scene(state, bake_hz, false, true) as Node3D

## [major, minor, patch] of an engine version "MAJOR.MINOR" or "MAJOR.MINOR.PATCH" (a missing patch is 0), or an
## empty array when the text is anything else.
static func engine_key(text: String) -> Array:
	var version := RegEx.create_from_string("^(0|[1-9][0-9]{0,5})\\.(0|[1-9][0-9]{0,5})(?:\\.(0|[1-9][0-9]{0,5}))?$")
	var found := version.search(text)
	# The whole text, as Python's fullmatch: "$" alone would also take a trailing newline.
	if found == null or found.get_string() != text:
		return []
	return [found.get_string(1).to_int(), found.get_string(2).to_int(), found.get_string(3).to_int()]

## The bake rate an animation plan from pack/gltf/anim_plan.py gives the GLB at path: under linear-grid-v1, 0 for a
## static scene and a whole number of Hz up to MAX_BAKE_HZ otherwise; under engine-default, 0 (the engine's own
## call, on any engine version). -1 when the plan is unreadable, was made for other bytes (its glb_sha256), names a
## malformed engine version (reported) or, under linear-grid-v1, another engine version (compared as numbers, a
## missing patch read as 0), has another schema or policy, other import flags, or a rate its policy does not allow
## (engine-default: only 0; linear-grid-v1: 0 or one of the plan's candidates, see planned_rate), or (linear-grid-v1)
## another key-time tolerance (planned_tolerance).
func plan_rate(path: String, plan_path: String) -> float:
	if not FileAccess.file_exists(path) or not FileAccess.file_exists(plan_path):
		return -1.0
	var plan = JSON.parse_string(FileAccess.get_file_as_string(plan_path))
	if not plan is Dictionary:
		return -1.0
	for key in ["schema", "policy", "glb_sha256", "engine"]:
		if typeof(plan.get(key)) != TYPE_STRING:
			return -1.0
	if plan.schema != PLAN_SCHEMA or not (plan.policy in [PLAN_POLICY, PLAN_FALLBACK]) \
			or plan.glb_sha256 != FileAccess.get_sha256(path):
		return -1.0
	var engine := engine_key(plan.engine)
	if engine.is_empty():
		printerr("Animation plan: malformed engine version ", plan.engine, " (expected MAJOR.MINOR[.PATCH])")
		return -1.0
	# A planned rate holds for the engine it was planned on; the engine's own call is the same on every version.
	var info := Engine.get_version_info()
	if plan.policy == PLAN_POLICY and engine != [info.major, info.minor, info.patch]:
		return -1.0
	if typeof(plan.get("trim")) != TYPE_BOOL or plan.trim \
			or typeof(plan.get("remove_immutable_tracks")) != TYPE_BOOL or not plan.remove_immutable_tracks:
		return -1.0
	var hz = plan.get("bake_hz")
	if typeof(hz) != TYPE_INT and typeof(hz) != TYPE_FLOAT:
		return -1.0
	var rate := float(hz)
	if not is_finite(rate) or rate < 0.0 or rate > MAX_BAKE_HZ or rate != floorf(rate):
		return -1.0
	if plan.policy == PLAN_FALLBACK and rate != 0.0:
		return -1.0
	if rate != 0.0 and not planned_rate(plan, rate):
		return -1.0
	if plan.policy == PLAN_POLICY and not planned_tolerance(plan):
		return -1.0
	return rate

## Whether a linear-grid-v1 plan was made with the key-time tolerance this viewer knows that policy by: numbers equal
## to PLAN_TIME_TOLERANCE_S and PLAN_TIME_TOLERANCE_ULPS (a whole number).
static func planned_tolerance(plan: Dictionary) -> bool:
	var seconds = plan.get("time_tolerance_s")
	var ulps = plan.get("time_tolerance_ulps")
	for value in [seconds, ulps]:
		if typeof(value) != TYPE_INT and typeof(value) != TYPE_FLOAT:
			return false
	return float(seconds) == PLAN_TIME_TOLERANCE_S and float(ulps) == float(PLAN_TIME_TOLERANCE_ULPS)

## Whether a planned rate is one the planner could have chosen: one of the plan's candidates, which are whole numbers
## in 1..MAX_BAKE_HZ holding the base rates (any other candidate is a hint the planner recorded).
static func planned_rate(plan: Dictionary, rate: float) -> bool:
	var candidates = plan.get("candidates")
	if not candidates is Array:
		return false
	var listed := []
	for c in candidates:
		if typeof(c) != TYPE_INT and typeof(c) != TYPE_FLOAT:
			return false
		var hz := float(c)
		if not is_finite(hz) or hz != floorf(hz) or hz < 1.0 or hz > MAX_BAKE_HZ:
			return false
		listed.append(int(hz))
	for base in PLAN_BASE_RATES:
		if not base in listed:
			return false
	return int(rate) in listed

## The command line after --: a GLB, then optionally --pose FILE and --plan FILE, each at most once. Returns
## {"glb", "pose", "plan"} with empty strings for what was not given, or an empty dictionary when malformed.
func scene_arguments(args: PackedStringArray) -> Dictionary:
	if args.is_empty() or args.size() % 2 != 1 or args[0].begins_with("--"):
		return {}
	var options := {"glb": args[0], "pose": "", "plan": ""}
	var seen := []
	for i in range(1, args.size(), 2):
		var key := args[i].trim_prefix("--")
		if not args[i].begins_with("--") or not (key in ["pose", "plan"]) or key in seen:
			return {}
		seen.append(key)
		options[key] = args[i+1]
	return options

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
	elif not scene_arguments(args).is_empty():
		var options := scene_arguments(args)
		var bake_hz := 0.0
		if options.plan != "":
			bake_hz = plan_rate(options.glb, options.plan)
			if bake_hz < 0.0:
				printerr("Invalid animation plan for this GLB and engine: ", options.plan)
				get_tree().quit(2)
				return
		var scene := read_scene(options.glb, bake_hz)
		if scene != null:
			add_child(scene)
		if scene == null or not frame_scene(scene):
			printerr("Expected a readable GLB with visible geometry: ",options.glb)
			get_tree().quit(2)
			return
		if options.pose != "" and not load_pose(options.pose):
			printerr("Invalid scene camera")
			get_tree().quit(2)
			return
	else:
		printerr("Pass a GLB path and optionally --pose FILE and --plan FILE after --")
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

## The port's prebuilt world.scn in folder, or with force_glb its station.glb read at bake_hz. A .scn keeps the
## animation tracks it was baked with: its producer must bake at the planned rate and rebuild it when the GLB, the
## plan (policy, rate) or the engine changes.
func world_scene(folder: String, bake_hz := 0.0) -> Node3D:
	if force_glb:
		return read_scene(ProjectSettings.globalize_path(folder+"station.glb"), bake_hz)
	var packed := load(folder+"world.scn") as PackedScene
	return packed.instantiate() as Node3D if packed else null
