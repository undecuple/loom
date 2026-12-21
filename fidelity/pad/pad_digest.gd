extends SceneTree
## Replay a pad schedule through port_kit's port_pad.gd at HZ for SECONDS and print "PAD hz events active sha256" of
## the 9-byte state stream (mask low, mask high, analog, 6 axes); exit 2 if the schedule fails to parse, any event
## never starts, or the pad is still active at the end.
##   godot --headless --path PROJECT --script res://pad_digest.gd -- SCHEDULE HZ [SECONDS]
## Moved from rc-godot tests/pad_digest.gd (tooling 015750d) under MIT.

func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() not in [2, 3] or not FileAccess.file_exists(args[0]) or not args[1].is_valid_int():
		quit(2)
		return
	var hz := args[1].to_int()
	var seconds := args[2].to_int() if args.size() == 3 and args[2].is_valid_int() else 330
	var p := preload("res://addons/port_kit/input/port_pad.gd").new()
	if hz not in [30, 60] or seconds < 1 or seconds > 3600 or not p.parse(FileAccess.get_file_as_string(args[0])):
		quit(2)
		return
	var hash := HashingContext.new()
	hash.start(HashingContext.HASH_SHA256)
	var count := 0
	var last_active := false
	for i in seconds * hz:
		var state := p.poll(float(i) / hz)
		var packet := PackedByteArray([state.mask & 255, state.mask >> 8, int(state.analog)])
		packet.append_array(state.axes)
		hash.update(packet)
		last_active = state.mask != 0 or state.analog
		if last_active:
			count += 1
	if p.sequence != p.events.size() or last_active:
		quit(2)
		return
	print("PAD ", hz, " ", p.sequence, " ", count, " ", hash.finish().hex_encode())
	quit()
