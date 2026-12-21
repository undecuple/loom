# Weft's one scene: a ring of pillars from the level the build derived, each one's height driven by a function lifted
# from the executable. Arguments after `--`: --data DIR (the derived level folder; or WEFT_DATA), --probe FILE (write
# a report of the lifted functions and the level, then quit).
extends Node3D

const PROBE_INPUTS := [0, 1, 7, 255, 123456789, 4294967295, 1 << 63]
const BEAT := 0.75

var lift: RefCounted
var pillars: Array = []
var beat := -1
var clock := 0.0
var camera: Camera3D


func _ready() -> void:
	var args := _args()
	if not ClassDB.class_exists("WeftLift"):
		_fail("the WeftLift extension is not loaded; build it first (samples/weft/build.py)")
		return
	lift = ClassDB.instantiate("WeftLift")
	var data: String = args.get("data", OS.get_environment("WEFT_DATA"))
	var level := _load_level(data)
	if level.is_empty():
		return
	_build(level)
	if args.has("probe"):
		_probe(args["probe"], level)


func _args() -> Dictionary:
	var out := {}
	var user := OS.get_cmdline_user_args()
	for i in user.size():
		if user[i].begins_with("--") and i + 1 < user.size():
			out[user[i].substr(2)] = user[i + 1]
	return out


func _fail(message: String) -> void:
	push_error("weft: " + message)
	print("weft: FAIL: " + message)
	get_tree().quit(1)


func _load_level(folder: String) -> Dictionary:
	var path := folder.path_join("pillars.json")
	if folder.is_empty() or not FileAccess.file_exists(path):
		_fail("no derived level at '%s'; pass --data or set WEFT_DATA" % path)
		return {}
	var level = JSON.parse_string(FileAccess.get_file_as_string(path))
	if typeof(level) != TYPE_DICTIONARY or level.get("schema") != "weft/level/1":
		_fail("%s is not a weft/level/1 level" % path)
		return {}
	return level


func _material(color: Array, emission := 0.0) -> StandardMaterial3D:
	var m := StandardMaterial3D.new()
	m.albedo_color = Color(color[0], color[1], color[2])
	m.roughness = 0.45
	if emission > 0.0:
		m.emission_enabled = true
		m.emission = m.albedo_color
		m.emission_energy_multiplier = emission
	return m


func _build(level: Dictionary) -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color(0.05, 0.04, 0.09)
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(0.45, 0.42, 0.62)
	env.ambient_light_energy = 0.6
	env.glow_enabled = true
	var world := WorldEnvironment.new()
	world.environment = env
	add_child(world)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-52, 35, 0)
	sun.light_energy = 1.1
	sun.shadow_enabled = true
	add_child(sun)
	var floor_data: Dictionary = level.get("floor", {"size": [16, 0.2, 16], "color": [0.1, 0.09, 0.16]})
	var floor_mesh := BoxMesh.new()
	floor_mesh.size = Vector3(floor_data["size"][0], floor_data["size"][1], floor_data["size"][2])
	floor_mesh.material = _material(floor_data["color"])
	var ground := MeshInstance3D.new()
	ground.mesh = floor_mesh
	ground.position.y = -floor_data["size"][1] / 2.0
	add_child(ground)
	for p in level["pillars"]:
		var mesh := BoxMesh.new()
		mesh.size = Vector3(p["size"][0], 1.0, p["size"][2])
		mesh.material = _material(p["color"], 0.35)
		var node := MeshInstance3D.new()
		node.name = p["name"]
		node.mesh = mesh
		node.position = Vector3(p["position"][0], 0.0, p["position"][2])
		add_child(node)
		pillars.append({"node": node, "base": float(p["size"][1]), "function": int(p["function"]) % lift.function_count(),
				"from": 1.0, "to": 1.0})
	camera = Camera3D.new()
	camera.fov = 55.0
	add_child(camera)
	_place_camera(0.0)


func _place_camera(t: float) -> void:
	var a := 0.6 + t * 0.12
	camera.position = Vector3(cos(a) * 15.5, 8.5, sin(a) * 15.5)
	camera.look_at(Vector3(0, 1.0, 0))


# Each beat, every pillar asks its lifted function for a new height; between beats it eases toward it.
func _process(delta: float) -> void:
	if pillars.is_empty():
		return
	clock += delta
	var now := int(clock / BEAT)
	if now != beat:
		beat = now
		for i in pillars.size():
			var p: Dictionary = pillars[i]
			var r: int = lift.call_function(p["function"], beat * 31 + i)
			p["from"] = p["to"]
			p["to"] = 0.45 + float(r & 0xFFFF) / 65535.0 * 1.1
	var k := smoothstep(0.0, 1.0, fmod(clock, BEAT) / BEAT)
	for p in pillars:
		var h: float = p["base"] * lerpf(p["from"], p["to"], k)
		p["node"].scale = Vector3(1, h, 1)
		p["node"].position.y = h / 2.0
	_place_camera(clock)


func _probe(path: String, level: Dictionary) -> void:
	var lines := PackedStringArray()
	lines.append("functions=%d" % lift.function_count())
	for f in lift.function_count():
		lines.append("addr %d %s" % [f, String.num_uint64(lift.function_address(f), 16)])
		for x in PROBE_INPUTS:
			lines.append("f%d %s %s" % [f, String.num_uint64(x, 16), String.num_uint64(lift.call_function(f, x), 16)])
	lines.append("pillars=%d nodes=%d" % [level["pillars"].size(), pillars.size()])
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		_fail("can't write the probe report to " + path)
		return
	file.store_string("\n".join(lines) + "\n")
	file.close()
	print("weft: probe written, %d functions, %d pillars" % [lift.function_count(), pillars.size()])
	get_tree().quit(0)
