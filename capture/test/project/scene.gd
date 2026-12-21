extends Node3D
# Synthetic capture fixture. An orthographic camera spans 2 units vertically, so at 640x360 one unit is 180 px
# and the origin is the frame centre (320, 180). Four unshaded 0.5-unit quads sit at known places:
#   red (-0.5, 0.5) -> px 185..275 x 45..135     green (0.5, 0.5)  -> px 365..455 x 45..135
#   blue (-0.5,-0.5) -> px 185..275 x 225..315   yellow (0.5,-0.5) -> px 365..455 x 225..315
# A row of lit, spinning cubes along y = 0 makes frames differ over time and gives the bench some work.

const CLEAR := Color8(16, 23, 31)
const QUADS := [
	[Vector2(-0.5, 0.5), Color8(208, 64, 64)],
	[Vector2(0.5, 0.5), Color8(64, 192, 96)],
	[Vector2(-0.5, -0.5), Color8(64, 96, 208)],
	[Vector2(0.5, -0.5), Color8(224, 192, 64)],
]
var camera: Camera3D
var spinners: Array[MeshInstance3D] = []

func _ready() -> void:
	camera = Camera3D.new()
	camera.projection = Camera3D.PROJECTION_ORTHOGONAL
	camera.size = 2.0
	camera.position.z = 5.0
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = CLEAR
	env.tonemap_mode = Environment.TONE_MAPPER_LINEAR
	camera.environment = env
	add_child(camera)
	for entry in QUADS:
		var quad := QuadMesh.new()
		quad.size = Vector2(0.5, 0.5)
		var material := StandardMaterial3D.new()
		material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		material.albedo_color = entry[1]
		quad.material = material
		var node := MeshInstance3D.new()
		node.mesh = quad
		node.position = Vector3(entry[0].x, entry[0].y, 0.0)
		add_child(node)
	var light := DirectionalLight3D.new()
	light.rotation_degrees = Vector3(-40.0, 30.0, 0.0)
	add_child(light)
	for i in 9:
		var cube := BoxMesh.new()
		cube.size = Vector3(0.12, 0.12, 0.12)
		var node := MeshInstance3D.new()
		node.mesh = cube
		node.position = Vector3(-0.8 + 0.2 * i, 0.0, 1.0)
		add_child(node)
		spinners.append(node)

func _process(delta: float) -> void:
	for i in spinners.size():
		spinners[i].rotate_y(delta * (1.0 + 0.2 * i))
		spinners[i].rotate_x(delta * 0.7)

# capture/bench.gd hook: two views, the whole layout and a 2x zoom on the centre.
func bench_view_count() -> int:
	return 2

func set_bench_view(index: int) -> void:
	camera.size = 2.0 if index == 0 else 1.0
