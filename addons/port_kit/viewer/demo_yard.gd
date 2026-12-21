extends Node3D
## Moved from kz2-godot (yard.gd, a9a053e; the same in rc-godot) under MIT: original geometry, no game art.

# An original pump station with numbered bays and a service bridge.
func block(at: Vector3, size: Vector3, tint: Color, glow := false) -> void:
	var part := MeshInstance3D.new()
	var box := BoxMesh.new()
	box.size = size
	var mat := StandardMaterial3D.new()
	mat.albedo_color = tint
	mat.roughness = 0.75
	mat.emission_enabled = glow
	mat.emission = tint
	box.material = mat
	part.mesh = box
	part.position = at
	add_child(part)

func build() -> void:
	var slate := Color("344955")
	var concrete := Color("98a6a6")
	var amber := Color("ee7026")
	block(Vector3(0,-0.2,0), Vector3(32,0.4,48), concrete)
	for side in [-1, 1]:
		block(Vector3(8*side,3,0), Vector3(3,6,42), slate)
		block(Vector3(3*side,0.012,0), Vector3(0.14,0.02,44), amber)
		for i in range(6):
			var z := i*7-18
			block(Vector3(side*6,3.5,z), Vector3(1,7,1), concrete)
			block(Vector3(side*6,1,z), Vector3(1.04,0.45,1.04), amber)
			block(Vector3(side*5.45,4,z), Vector3(0.15,0.18,0.8), Color("ffdc98"), true)
			var label := Label3D.new()
			label.text = "%02d" % (i+1)
			label.font_size = 96
			label.pixel_size = 0.007
			label.position = Vector3(side*6,2.6,z+0.52)
			add_child(label)
		for i in range(4):
			block(Vector3(side*4.4,0.6,-12+i*6), Vector3(1.6,1.2,1.6), slate)
	block(Vector3(0,5,-7), Vector3(14,0.5,3), slate)
	for i in range(-6,7):
		block(Vector3(i,5.8,-5.6), Vector3(0.08,1.1,0.08), amber)
	block(Vector3(0,6.35,-5.6), Vector3(13,0.08,0.08), amber)
