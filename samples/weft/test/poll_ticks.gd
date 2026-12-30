extends SceneTree
## Weft replay's Godot pad driver: polls port_kit's port_pad.gd once per listed tick, at float(tick) / 60.0 seconds,
## and writes one row per poll: "tick b0 .. b8" in decimal (mask low, mask high, analog, LX, LY, RX, RY, L2, R2).
##   godot --headless --path PROJECT --script res://poll_ticks.gd -- SCHEDULE TICKS OUT
## TICKS holds the tick indices, whitespace-separated, in calling order. Exit 2 on bad arguments or a schedule that
## fails to parse. Test only: never part of a player build.

func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() != 3 or not FileAccess.file_exists(args[0]) or not FileAccess.file_exists(args[1]):
		quit(2)
		return
	var pad := preload("res://addons/port_kit/input/port_pad.gd").new()
	if not pad.parse(FileAccess.get_file_as_string(args[0])):
		quit(2)
		return
	var rows := PackedStringArray()
	for token in FileAccess.get_file_as_string(args[1]).replace("\n", " ").replace("\t", " ").split(" ", false):
		if not token.is_valid_int():
			quit(2)
			return
		var tick := token.to_int()
		var state: Dictionary = pad.poll(float(tick) / 60.0)
		if state.is_empty():
			rows.append("%d 0 0 0 128 128 128 128 0 0" % tick)
			continue
		var axes: PackedByteArray = state.axes
		rows.append("%d %d %d %d %d %d %d %d %d %d" % [tick, state.mask & 255, state.mask >> 8, int(state.analog),
				axes[0], axes[1], axes[2], axes[3], axes[4], axes[5]])
	var out := FileAccess.open(args[2], FileAccess.WRITE)
	if out == null:
		quit(2)
		return
	out.store_string("\n".join(rows) + "\n")
	out.close()
	quit(0)
