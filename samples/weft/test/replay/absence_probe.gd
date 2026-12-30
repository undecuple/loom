extends SceneTree
## Weft replay's absence probe, run against a staged player project (replay_variant.py):
##   godot --headless --path PLAYER_PROJECT --script ABS/absence_probe.gd -- X EXPECTED
## First it proves the player's extension loads normally (only res://weft.gdextension loaded, WeftLift with eight
## functions, and function 0 on X returning EXPECTED, both in hex). Then nothing of the test variant may be there:
## no WeftReplayProbe class, and WeftLift has no replay_step. Prints "weft absence: PASS ..." (exit 0) or
## "weft absence: FAIL: ..." (exit 1).


func _fail(message: String) -> void:
	print("weft absence: FAIL: " + message)
	quit(1)


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() != 2 or not args[0].is_valid_hex_number() or not args[1].is_valid_hex_number():
		_fail("usage: -- X EXPECTED (hex)")
		return
	if not ClassDB.class_exists("WeftLift"):
		_fail("the WeftLift extension is not loaded")
		return
	var loaded := GDExtensionManager.get_loaded_extensions()
	if loaded != PackedStringArray(["res://weft.gdextension"]):
		_fail("expected only the player's extension loaded, got %s" % [loaded])
		return
	var lift: RefCounted = ClassDB.instantiate("WeftLift")
	var y := String.num_uint64(lift.call_function(0, args[0].hex_to_int()), 16)
	if lift.function_count() != 8 or y != args[1]:
		_fail("WeftLift: %d functions, f0(%s) = %s, expected 8 and %s" % [lift.function_count(), args[0], y, args[1]])
		return
	if ClassDB.class_exists("WeftReplayProbe"):
		_fail("WeftReplayProbe is registered in the player's extension")
		return
	if lift.has_method("replay_step"):
		_fail("WeftLift has replay_step in the player's extension")
		return
	for name in ClassDB.get_class_list():
		if name.begins_with("WeftReplay"):
			_fail("%s is registered in the player's extension" % name)
			return
	print("weft absence: PASS (WeftLift loaded, 8 functions, f0(%s) = %s; no WeftReplayProbe, no replay_step)" % [
			args[0], y])
	quit(0)
