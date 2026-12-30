extends SceneTree
## Load one GLB through port_kit's viewer at a camera pose and write result.json (meshes, frustum candidates, geometry
## hash, camera) to $SCENE_CHECK_DIR; with SCENE_CHECK_RENDER=yes also frame.png, which must change when the meshes are
## hidden. scene_check.py starts it: godot --path PROJECT --script res://scene_probe.gd -- DIR/scene.glb --pose DIR/pose.json
## [--plan DIR/plan.json] (an animated scene's plan from pack/gltf/anim_plan.py).
## Moved from rc-godot tests/scene_probe.gd (tooling 015750d) under MIT.

func _initialize() -> void:
	run.call_deferred()

func run() -> void:
	var args := OS.get_cmdline_user_args()
	var folder := OS.get_environment("SCENE_CHECK_DIR")
	var expected := [folder+"/scene.glb","--pose",folder+"/pose.json"]
	if folder.is_empty() or (Array(args)!=expected and Array(args)!=expected+["--plan",folder+"/plan.json"]):
		quit(2)
		return
	var viewer := preload("res://addons/port_kit/viewer/viewer.gd").new()
	root.add_child(viewer)
	if not viewer.initialized:
		quit(2)
		return
	viewer.set_process(false)
	viewer.controls.hide()
	if not viewer.camera.is_current():
		quit(2)
		return
	var meshes: Array[MeshInstance3D] = []
	var candidates := 0
	var geometry := HashingContext.new()
	geometry.start(HashingContext.HASH_SHA256)
	for item in viewer.find_children("*","MeshInstance3D",true,false):
		var mesh_node := item as MeshInstance3D
		if not mesh_node.is_visible_in_tree() or not mesh_node.mesh or (mesh_node.layers & viewer.camera.cull_mask)==0:
			continue
		var box := mesh_node.global_transform * mesh_node.get_aabb()
		if not viewer.usable_bounds(box):
			quit(2)
			return
		var outside := false
		for plane in viewer.camera.get_frustum():
			if plane.is_point_over(box.get_support(-plane.normal)):
				outside = true
				break
		if not outside:
			candidates += 1
		meshes.append(mesh_node)
		geometry.update(var_to_bytes(mesh_node.global_transform))
		for index in mesh_node.mesh.get_surface_count():
			geometry.update(var_to_bytes(mesh_node.mesh.surface_get_arrays(index)))
	if candidates==0:
		printerr("No scene bounds in camera")
		quit(2)
		return
	var cam := viewer.camera
	var direction := -cam.global_basis.z
	var result := {
		"engine":Engine.get_version_info().string,
		"project":ProjectSettings.get_setting("application/config/name"),
		"meshes":meshes.size(), "candidates":candidates,
		"geometry":geometry.finish().hex_encode(),
		"eye":[cam.position.x,cam.position.y,cam.position.z],
		"direction":[direction.x,direction.y,direction.z],"fov":cam.fov
	}
	if OS.get_environment("SCENE_CHECK_RENDER")=="yes":
		for i in 3:
			await RenderingServer.frame_post_draw
		var image := root.get_texture().get_image()
		if image==null or image.get_size()!=Vector2i(1280,720):
			quit(2)
			return
		# Leave the sky, camera and lights alone. A frustum hit can be empty.
		for mesh in meshes:
			mesh.layers = 0
		for i in 3:
			await RenderingServer.frame_post_draw
		var background := root.get_texture().get_image()
		if background==null or background.get_size()!=image.get_size() or background.get_format()!=image.get_format():
			quit(2)
			return
		if background.get_data()==image.get_data():
			printerr("No mesh contribution to frame")
			quit(2)
			return
		result["mesh_frame_changed"] = true
		if image.save_png(folder+"/frame.png")!=OK:
			quit(2)
			return
	var file := FileAccess.open(folder+"/result.json",FileAccess.WRITE)
	if not file:
		quit(2)
		return
	file.store_string(JSON.stringify(result,"",true,true))
	file.close()
	print("Scene probe complete")
	quit()
