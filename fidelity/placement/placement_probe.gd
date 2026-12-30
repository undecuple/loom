extends SceneTree
## Placement identity at run time. Each GLB is read through port_kit's viewer (read_scene at 30 FPS: append flags 0,
## generate_scene untrimmed with constant tracks removed) and added under an identity parent; after one process frame
## the scene root and every descendant (owned or not, hidden or not, mesh or not) is recorded: its extras metadata,
## its parent, its global transform, its visibility and, for a mesh, a token for its live Mesh within this load with
## the mesh's surface arrays. Nothing is keyed, joined or deduplicated here; placement_id.py does that.
## placement_id.py starts it: godot --headless --path PROJECT --script res://placement_probe.gd -- CASES.json RESULT.json

const BAKE_FPS := 30.0

func _initialize() -> void:
	run.call_deferred()

func number(x: float):
	# JSON has no NaN or infinity: a non-finite value becomes null, and placement_id.py refuses it.
	return x if is_finite(x) else null

func vector(v) -> Array:
	var out := []
	for i in (4 if v is Color else 3):
		out.append(number(v[i]))
	return out

func world(node: Node):
	if not node is Node3D:
		return null
	var t: Transform3D = (node as Node3D).global_transform
	var b := t.basis
	# rows of the basis; b.x, b.y and b.z are its columns
	return {"basis": [[number(b.x.x), number(b.y.x), number(b.z.x)], [number(b.x.y), number(b.y.y), number(b.z.y)],
		[number(b.x.z), number(b.y.z), number(b.z.z)]], "origin": vector(t.origin)}

func surfaces(mesh: Mesh) -> Array:
	var out := []
	for i in mesh.get_surface_count():
		var arrays := mesh.surface_get_arrays(i)
		var colors = arrays[Mesh.ARRAY_COLOR]
		var indices = arrays[Mesh.ARRAY_INDEX]
		out.append({
			"primitive": "triangles" if mesh.surface_get_primitive_type(i) == Mesh.PRIMITIVE_TRIANGLES else "other",
			"vertices": Array(arrays[Mesh.ARRAY_VERTEX]).map(vector),
			"indices": null if indices == null else Array(indices),
			"colors": null if colors == null else Array(colors).map(vector)})
	return out

func observe(scene: Node3D) -> Dictionary:
	var nodes: Array[Node] = [scene]
	nodes.append_array(scene.find_children("*", "", true, false))
	var index := {}
	for node in nodes:
		index[node] = index.size()
	var tokens := {}
	var meshes := {}
	var records := []
	for node in nodes:
		var token = null
		if node is MeshInstance3D and (node as MeshInstance3D).mesh != null:
			var mesh: Mesh = (node as MeshInstance3D).mesh
			if not tokens.has(mesh):
				tokens[mesh] = tokens.size()
				meshes[str(tokens[mesh])] = surfaces(mesh)
			token = tokens[mesh]
		records.append({"index": index[node], "name": str(node.name), "class": node.get_class(),
			"extras": node.get_meta("extras", {}),
			"parent": index.get(node.get_parent(), -1) if node != scene else -1,
			"owned": node.owner != null, "world": world(node),
			"visible": (node as Node3D).is_visible_in_tree() if node is Node3D else true, "mesh": token})
	return {"read": true, "records": records, "meshes": meshes}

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
	var parent := Node3D.new()
	parent.name = "viewer_parent"
	root.add_child(parent)
	var identity := true
	var results := []
	for path in cases:
		var scene: Node3D = viewer.read_scene(path, BAKE_FPS)
		if scene == null:
			results.append({"read": false})
			continue
		parent.add_child(scene)
		await process_frame
		identity = identity and parent.global_transform == Transform3D.IDENTITY
		results.append(observe(scene))
		parent.remove_child(scene)
		scene.free()
	parent.free()
	viewer.camera.free()
	viewer.controls.free()
	viewer.free()
	var extensions := Array(GLTFDocument.get_supported_gltf_extensions())
	extensions.sort()
	var version := Engine.get_version_info()
	var route := {"engine": version.string, "engine_hash": version.hash,
		"precision": "double" if OS.has_feature("double") else "single", "extensions": extensions,
		"loader": "port_kit viewer read_scene", "append_flags": 0, "base_path": "", "bake_fps": int(BAKE_FPS),
		"trimming": false, "remove_immutable_tracks": true, "parent": "identity" if identity else "moved"}
	var out := FileAccess.open(args[1], FileAccess.WRITE)
	if not out:
		quit(2)
		return
	out.store_string(JSON.stringify({"route": route, "cases": results}, "", true, true))
	out.close()
	print("Placement probe complete")
	quit()
