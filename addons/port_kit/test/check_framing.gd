extends SceneTree

var failures := 0

func check(ok: bool, label: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL ",label)

func _initialize() -> void:
	run.call_deferred()

func run() -> void:
	var viewport := SubViewport.new()
	viewport.size = Vector2i(240,720)
	root.add_child(viewport)
	var viewer := preload("res://addons/port_kit/viewer/viewer.gd").new()
	viewport.add_child(viewer)
	var scene := Node3D.new()
	viewport.add_child(scene)
	var hidden := Node3D.new()
	scene.add_child(hidden)
	hidden.hide()
	var far_mesh := MeshInstance3D.new()
	far_mesh.mesh = BoxMesh.new()
	far_mesh.position.x = 10000
	hidden.add_child(far_mesh)
	check(not viewer.frame_scene(scene),"hidden parent")
	hidden.show()
	far_mesh.hide()
	check(not viewer.frame_scene(scene),"hidden mesh")
	far_mesh.show()
	far_mesh.layers = 2
	viewer.camera.cull_mask = 1
	check(not viewer.frame_scene(scene),"culled layer")
	var part := MeshInstance3D.new()
	var box := BoxMesh.new()
	part.mesh = box
	scene.add_child(part)
	scene.position = Vector3(20,4,-30)
	scene.rotation.y = 0.1
	for mode in [Camera3D.KEEP_HEIGHT,Camera3D.KEEP_WIDTH]:
		viewer.camera.keep_aspect = mode
		viewport.size = Vector2i(240,720) if mode==Camera3D.KEEP_HEIGHT else Vector2i(720,240)
		for size in [Vector3(100,1,1), Vector3(1,100,1)]:
			box.size = size
			check(viewer.frame_scene(scene),"valid mesh")
			check(viewer.camera.position.distance_to(scene.position)<400,"excluded distant bounds")
			for i in 8:
				var corner := part.global_transform * part.get_aabb().get_endpoint(i)
				check(viewer.camera.is_position_in_frustum(corner),"visible corner %d"%i)
	check(viewer.usable_bounds(AABB(Vector3.ZERO,Vector3(1,0,1))),"flat surface")
	check(not viewer.usable_bounds(AABB(Vector3.ZERO,Vector3.UP)),"line")
	check(not viewer.usable_bounds(AABB(Vector3.ZERO,Vector3.ZERO)),"point")
	check(not viewer.usable_bounds(AABB(Vector3.ZERO,Vector3(NAN,1,1))),"nonfinite bounds")
	print("Framing failures = ",failures)
	quit(1 if failures else 0)
