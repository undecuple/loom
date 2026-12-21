extends SceneTree
# Run with --script: the extension has loaded by now (or not); report and quit.
func _init() -> void:
	print("gdext probe: extensions ", GDExtensionManager.get_loaded_extensions())
	quit(0)
