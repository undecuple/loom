extends SceneTree
## Load GLBs through port_kit's viewer at given animation bake rates and write what Godot imported: each
## animation's length and tracks (path, type, key count, and position tracks sampled at the case's times), the
## animation players and every Node3D's position. A case with "scn" is also packed, saved as user://caseN/world.scn,
## read back through the viewer's world_scene and recorded again. A case with "plan" takes its rate from the
## viewer's plan_rate (recorded as plan_rate) instead of "rate"; a refused plan (-1) reads nothing.
## test_anim_bake.py starts it: godot --headless --path PROJECT --script res://anim_probe.gd -- CASES.json RESULT.json

func _initialize() -> void:
	run.call_deferred()

func record(scene: Node, times: Array) -> Dictionary:
	var nodes := {}
	for node in scene.find_children("*", "Node3D", true, false):
		var p: Vector3 = node.position
		nodes[str(scene.get_path_to(node))] = [p.x, p.y, p.z]
	var animations := {}
	var players := scene.find_children("*", "AnimationPlayer", true, false)
	for player in players:
		for name in player.get_animation_list():
			var anim: Animation = player.get_animation(name)
			var tracks := []
			for i in anim.get_track_count():
				var row := {"path": str(anim.track_get_path(i)), "type": anim.track_get_type(i),
					"keys": anim.track_get_key_count(i)}
				if anim.track_get_type(i) == Animation.TYPE_POSITION_3D:
					var samples := []
					for t in times:
						var v := anim.position_track_interpolate(i, t)
						samples.append([v.x, v.y, v.z])
					row["samples"] = samples
				tracks.append(row)
			animations[str(name)] = {"length": anim.length, "tracks": tracks}
	return {"players": players.size(), "animations": animations, "nodes": nodes}

func rate_of(value) -> float:
	# JSON has no NaN or infinity; the test names them as strings.
	if value is String:
		return {"nan": NAN, "inf": INF}.get(value, -1.0)
	return float(value)

func run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() != 2:
		quit(2)
		return
	var cases = JSON.parse_string(FileAccess.get_file_as_string(args[0]))
	if not cases is Array:
		quit(2)
		return
	var viewer := preload("res://addons/port_kit/viewer/viewer.gd").new()
	viewer.use_command_line = false
	var results := []
	for item in cases:
		var rate := rate_of(item.rate)
		var row := {"read": true}
		if item.has("plan"):
			rate = viewer.plan_rate(item.glb, item.plan)
			row["plan_rate"] = rate
			if rate < 0.0:
				results.append({"read": false, "plan_rate": rate})
				continue
		# Rate 0 is the old one-argument call, made by name so this probe also runs against a viewer without
		# the rate argument (where the other calls fail at run time and read nothing).
		var scene: Node3D = viewer.callv("read_scene", [item.glb] if rate == 0.0 else [item.glb, rate])
		if scene == null:
			results.append({"read": false})
			continue
		root.add_child(scene)
		await process_frame
		row["glb"] = record(scene, item.times)
		if item.get("scn", false):
			var folder := "user://case%d/" % results.size()
			DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(folder))
			var packed := PackedScene.new()
			if packed.pack(scene) != OK or ResourceSaver.save(packed, folder + "world.scn") != OK:
				quit(3)
				return
			var reloaded := viewer.world_scene(folder)
			if reloaded == null:
				quit(3)
				return
			root.add_child(reloaded)
			await process_frame
			row["scn"] = record(reloaded, item.times)
			reloaded.free()
		scene.free()
		results.append(row)
	viewer.camera.free()
	viewer.controls.free()
	viewer.free()
	var out := FileAccess.open(args[1], FileAccess.WRITE)
	if not out:
		quit(2)
		return
	out.store_string(JSON.stringify({"engine": Engine.get_version_info().string, "cases": results}))
	out.close()
	print("Animation probe complete")
	quit()
