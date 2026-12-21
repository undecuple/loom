extends Control
## The viewer's start menu, drawn on a Control: Open viewer, Controls, Exit. Arrow keys, Enter, Esc, mouse clicks and
## controller A/B/D-pad; prompts switch between key and pad glyphs with the last device used. An optional UI pack
## (pack_folder/menu.json plus up to four PNG glyphs) replaces the labels and prompts; a pack for another title or a
## malformed one leaves the defaults. The default strings are drafts until intake words them.
## Moved from rc-godot (tooling adba1f2, menus/viewer_menu.gd) under MIT.

signal launched
## Folder of an optional UI pack (inert files only: menu.json and key_/pad_ accept/back PNGs). Empty: none.
@export var pack_folder := ""
## The title id the pack must name in its "title" field.
@export var title_id := ""
const DEFAULTS := {"start":"Open viewer","controls":"Controls","quit":"Exit","accept":"Select","back":"Back"}
const KEYS := ["start","controls","quit"]
var labels := DEFAULTS.duplicate()
var glyphs := {}
var selected := 0
var pad := false
var instructions := false
var heading := ""

func _ready() -> void:
	set_anchors_and_offsets_preset(PRESET_FULL_RECT)
	heading = str(ProjectSettings.get_setting("application/config/name")).trim_suffix(" • Tools")
	if pack_folder != "" and not read_pack(pack_folder.path_join(""), title_id):
		push_warning("UI pack rejected. Using the original viewer theme.")
	queue_redraw()

# Consume only fixed, inert filenames. No pack-provided paths, scripts or scenes.
func read_pack(folder: String, id: String) -> bool:
	var path := folder+"menu.json"
	if not FileAccess.file_exists(path):
		return true
	var data = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not data is Dictionary or data.get("schema")!=1 or data.get("title")!=id:
		return false
	var strings = data.get("labels")
	if not strings is Dictionary:
		return false
	var next := DEFAULTS.duplicate()
	for key in strings:
		if not next.has(key) or not strings[key] is String or strings[key].strip_edges().is_empty() or strings[key].length()>30:
			return false
		next[key] = strings[key]
	var textures := {}
	for key in ["key_accept","key_back","pad_accept","pad_back"]:
		var file: String = folder+key+".png"
		if not FileAccess.file_exists(file):
			continue
		var stream := FileAccess.open(file,FileAccess.READ)
		if not stream or stream.get_length()>1048576 or stream.get_length()<24:
			return false
		stream.big_endian = true
		stream.seek(16)
		var w := stream.get_32()
		var h := stream.get_32()
		if w<1 or h<1 or w>512 or h>512:
			return false
		stream.seek(0)
		var image := Image.new()
		if image.load_png_from_buffer(stream.get_buffer(stream.get_length()))!=OK:
			return false
		textures[key] = ImageTexture.create_from_image(image)
	labels = next
	glyphs = textures
	queue_redraw()
	return true

func open() -> void:
	Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	instructions = false
	show()
	queue_redraw()

func activate() -> void:
	if instructions:
		instructions = false
	elif selected==0:
		hide()
		launched.emit()
	elif selected==1:
		instructions = true
	else:
		get_tree().quit()
	queue_redraw()

func handle(event: InputEvent) -> void:
	if event is InputEventJoypadButton or event is InputEventJoypadMotion:
		if event is InputEventJoypadMotion and absf(event.axis_value)<0.2:
			return
		pad = true
	elif event is InputEventKey or event is InputEventMouseButton:
		pad = false
	var button: int = event.button_index if event is InputEventJoypadButton and event.pressed else -1
	if button==JOY_BUTTON_B or event.is_action_pressed("ui_cancel"):
		if instructions:
			instructions = false
		else:
			hide()
			launched.emit()
	elif button==JOY_BUTTON_A or event.is_action_pressed("ui_accept"):
		activate()
	elif not instructions:
		if button==JOY_BUTTON_DPAD_DOWN or event.is_action_pressed("ui_down"):
			selected = (selected+1)%3
		elif button==JOY_BUTTON_DPAD_UP or event.is_action_pressed("ui_up"):
			selected = (selected+2)%3
	if event is InputEventMouseButton and event.pressed and event.button_index==MOUSE_BUTTON_LEFT:
		var pos: Vector2 = event.position / (size/Vector2(1280,720))
		if instructions:
			instructions = false
		else:
			for i in 3:
				if row(i).has_point(pos):
					selected = i
					activate()
	queue_redraw()

func row(i: int) -> Rect2:
	return Rect2(60,302+i*72,390,58)

func text_at(value: String, pos: Vector2, font_size: int, ink: Color, limit: float=420) -> void:
	var font := ThemeDB.fallback_font
	while font_size>12 and font.get_string_size(value,HORIZONTAL_ALIGNMENT_LEFT,-1,font_size).x>limit:
		font_size -= 1
	draw_string(font,pos,value,HORIZONTAL_ALIGNMENT_LEFT,limit,font_size,ink)

func prompt(action: String, x: float, fallback: String) -> void:
	var key := ("pad_" if pad else "key_")+action
	var box := Rect2(x,617,56,34)
	if glyphs.has(key):
		var icon: Texture2D = glyphs[key]
		var dims := icon.get_size()*minf(56.0/icon.get_width(),34.0/icon.get_height())
		draw_texture_rect(icon,Rect2(box.get_center()-dims*0.5,dims),false)
	else:
		draw_rect(box,Color("98cacf"),false,1.5)
		draw_string(ThemeDB.fallback_font,Vector2(x,640),fallback,HORIZONTAL_ALIGNMENT_CENTER,56,15,Color.WHITE)
	text_at(labels[action],Vector2(x+68,641),18,Color.WHITE,115)

func _draw() -> void:
	draw_set_transform(Vector2.ZERO,0,size/Vector2(1280,720))
	var accent := Color("68e6cc")
	var muted := Color("abc4ce")
	var navy := Color("0c1c2a")
	draw_colored_polygon(PackedVector2Array([Vector2.ZERO,Vector2(565,0),Vector2(492,720),Vector2(0,720)]),Color("071622f5"))
	draw_rect(Rect2(60,81,36,5),accent)
	text_at("G O D O T     /     S C E N E   V I E W E R",Vector2(112,89),14,accent)
	var words := heading.split(": ",true,1)
	text_at(words[0],Vector2(60,174),44,Color.WHITE,419)
	text_at(words[1] if words.size()>1 else "Calibration yard",Vector2(60,219),29,muted)
	if instructions:
		for i in 4:
			text_at(["WASD    Move      Q / E    Height","Right mouse    Look","Shift    Boost      R    Reset","Esc or Start    Menu"][i],Vector2(60,342+i*45),20,Color.WHITE)
	else:
		for i in 3:
			var box := row(i)
			draw_rect(box,accent if selected==i else Color("1a3241"))
			text_at(labels[KEYS[i]],box.position+Vector2(22,38),24,navy if selected==i else Color.WHITE,325)
			if selected==i:
				draw_polyline(PackedVector2Array([Vector2(410,320+i*72),Vector2(421,331+i*72),Vector2(410,342+i*72)]),navy,3,true)
	draw_line(Vector2(60,589),Vector2(450,589),Color("385364"),1.5)
	prompt("accept",60,"A" if pad else "Enter")
	prompt("back",259,"B" if pad else "Esc")
