extends "viewer.gd"
## The viewer behind its start menu: the menu shows first (unless a GLB was given on the command line), Open viewer
## starts flying, and Esc or Start returns to the menu. Moved from rc-godot (adba1f2, boot.gd).

@export var pack_folder := ""
@export var title_id := ""
var menu := preload("viewer_menu.gd").new()

func _ready() -> void:
	menu.pack_folder = pack_folder
	menu.title_id = title_id
	super()
	add_child(menu)
	controls.text = controls.text.replace("Esc  Exit","Esc  Menu")
	controls.hide()
	menu.launched.connect(controls.show)
	if use_command_line and not OS.get_cmdline_user_args().is_empty():
		menu.hide()
		controls.show()

func _input(event: InputEvent) -> void:
	if menu.visible:
		menu.handle(event)
		get_viewport().set_input_as_handled()
	elif event.is_action_pressed("ui_cancel") or (event is InputEventJoypadButton and event.pressed and event.button_index==JOY_BUTTON_START):
		controls.hide()
		menu.open()
		get_viewport().set_input_as_handled()

func _process(delta: float) -> void:
	if not menu.visible:
		super(delta)
