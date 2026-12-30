extends SceneTree
## Load one GLB through port_kit's viewer (with its animation plan when given: -- GLB --plan PLAN) and print a
## one-line report of what is visible; exit 2 when nothing is.
## Moved from rc-godot games/rc1/check_import.gd (015750d) under MIT.

func _initialize() -> void:
	run.call_deferred()

func run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size()!=1 and (args.size()!=3 or args[1]!="--plan"):
		quit(2)
		return
	var viewer := preload("res://addons/port_kit/viewer/viewer.gd").new()
	root.add_child(viewer)
	if not viewer.initialized or not viewer.camera.is_current():
		quit(2)
		return
	var meshes := 0
	var surfaces := 0
	var textured := 0
	var triangles := 0
	var bounds := AABB()
	for node in viewer.find_children("*","MeshInstance3D",true,false):
		var instance := node as MeshInstance3D
		if not instance.is_visible_in_tree() or not instance.mesh or (instance.layers & viewer.camera.cull_mask)==0:
			continue
		var box := instance.global_transform * instance.get_aabb()
		bounds = box if meshes==0 else bounds.merge(box)
		meshes += 1
		surfaces += instance.mesh.get_surface_count()
		for i in instance.mesh.get_surface_count():
			# Count triangle lists per placement, including repeated meshes.
			var mesh := instance.mesh as ArrayMesh
			if mesh and mesh.surface_get_primitive_type(i)==Mesh.PRIMITIVE_TRIANGLES:
				var count := mesh.surface_get_array_index_len(i)
				if count<=0:
					count = mesh.surface_get_array_len(i)
				triangles += floori(count/3.0)
			var mat := instance.get_active_material(i)
			if mat is BaseMaterial3D and mat.albedo_texture!=null:
				textured += 1
	if surfaces==0:
		quit(2)
		return
	print("Imported scene meshes=",meshes," surfaces=",surfaces," textured=",textured,
		" list_triangles=",triangles," bounds=",bounds.position,"..",bounds.end)
	quit()
