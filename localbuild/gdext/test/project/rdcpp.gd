extends Control
# Native render target fixture: PortRdTarget (C++, godot-cpp) clears a target on the main RenderingDevice every
# frame and shows it through Texture2DRD. The clear colour switches at frame 15, so captures at frames 5 and 30
# prove the target is presented each frame, not once.
const FIRST := Color8(208, 64, 64)
const SECOND := Color8(64, 96, 208)

var target: Node
var rect := TextureRect.new()
var frame := 0

func _ready() -> void:
	rect.set_anchors_preset(Control.PRESET_FULL_RECT)
	rect.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	rect.stretch_mode = TextureRect.STRETCH_SCALE
	add_child(rect)
	target = ClassDB.instantiate("PortRdTarget")
	if target == null:
		printerr("rdcpp: PortRdTarget is not registered")
		return
	add_child(target)
	target.clear_color = FIRST

func _process(_delta: float) -> void:
	if target == null:
		return
	frame += 1
	if frame == 15:
		target.clear_color = SECOND
	target.present()
	if rect.texture == null and target.get_texture() != null:
		rect.texture = target.get_texture()
	if frame % 10 == 0:
		print("rdcpp: frame ", frame, " presented=", target.get_presented(), " rejected=", target.get_rejected())
