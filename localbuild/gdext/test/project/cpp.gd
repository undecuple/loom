extends SceneTree
# Run with --script after installing the godot-cpp probe: instantiate its class and call its bound method.
func _init() -> void:
	var probe = ClassDB.instantiate("PortProbeCpp")
	print("gdext cpp probe: answer=", probe.answer() if probe != null else "missing")
	quit(0)
