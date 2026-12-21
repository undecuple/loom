extends Control
# Render-spine fixture: a compute shader writes a known pattern into a RenderingDevice texture, and the scene shows
# it through Texture2DRD, the path a port's native renderer takes into Godot. Four quadrant colours, computed on the
# GPU from the pixel position, so a capture proves the RD texture reached the screen. RD renderers only (Forward+,
# Mobile); under Compatibility there is no RenderingDevice and the screen stays at the clear colour.

const SHADER := """
#version 450
layout(local_size_x = 8, local_size_y = 8) in;
layout(rgba8, set = 0, binding = 0) uniform restrict writeonly image2D target;
void main() {
	ivec2 p = ivec2(gl_GlobalInvocationID.xy);
	ivec2 size = imageSize(target);
	if (p.x >= size.x || p.y >= size.y) return;
	bool right = p.x >= size.x / 2;
	bool bottom = p.y >= size.y / 2;
	vec3 c = bottom ? (right ? vec3(224, 192, 64) : vec3(64, 96, 208)) : (right ? vec3(64, 192, 96) : vec3(208, 64, 64));
	imageStore(target, p, vec4(c / 255.0, 1.0));
}
"""

var texture_rid := RID()
var rect := TextureRect.new()

func _ready() -> void:
	rect.set_anchors_preset(Control.PRESET_FULL_RECT)
	rect.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	rect.stretch_mode = TextureRect.STRETCH_SCALE
	rect.texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
	add_child(rect)
	if RenderingServer.get_rendering_device() == null:
		print("rd.gd: no RenderingDevice (", RenderingServer.get_current_rendering_method(), ")")
		return
	RenderingServer.call_on_render_thread(_fill)

func _fill() -> void:
	var rd := RenderingServer.get_rendering_device()
	var format := RDTextureFormat.new()
	format.width = 64
	format.height = 32
	format.format = RenderingDevice.DATA_FORMAT_R8G8B8A8_UNORM
	format.usage_bits = RenderingDevice.TEXTURE_USAGE_SAMPLING_BIT | RenderingDevice.TEXTURE_USAGE_STORAGE_BIT
	texture_rid = rd.texture_create(format, RDTextureView.new())
	var source := RDShaderSource.new()
	source.language = RenderingDevice.SHADER_LANGUAGE_GLSL
	source.source_compute = SHADER
	var spirv := rd.shader_compile_spirv_from_source(source)
	if spirv.compile_error_compute != "":
		printerr("rd.gd: compute shader: ", spirv.compile_error_compute)
		return
	var shader := rd.shader_create_from_spirv(spirv)
	var pipeline := rd.compute_pipeline_create(shader)
	var uniform := RDUniform.new()
	uniform.uniform_type = RenderingDevice.UNIFORM_TYPE_IMAGE
	uniform.binding = 0
	uniform.add_id(texture_rid)
	var uniforms := rd.uniform_set_create([uniform], shader, 0)
	var list := rd.compute_list_begin()
	rd.compute_list_bind_compute_pipeline(list, pipeline)
	rd.compute_list_bind_uniform_set(list, uniforms, 0)
	rd.compute_list_dispatch(list, 8, 4, 1)
	rd.compute_list_end()
	_show.call_deferred()

func _show() -> void:
	var texture := Texture2DRD.new()
	texture.texture_rd_rid = texture_rid
	rect.texture = texture
	print("rd.gd: Texture2DRD shown (64x32 from a compute shader)")
