extends SceneTree
## Weft replay's positive probe, run in the test variant's project only (replay_variant.py):
##   godot --headless --path TEST_PROJECT --script res://replay_probe.gd -- SCHEDULE OUT FIRST_RECORD
## Checks that the test variant alone is loaded, with WeftLift and its eight functions and a callable
## WeftReplayProbe.replay_step, and that the first record is FIRST_RECORD. Then it runs the fixture's 120 ticks,
## polling port_pad.gd at float(t) / 60.0 for each tick's packet, under these controls, each of which must give the
## same 120 records: a clean run; a rerun after replay_reset(); 2 and 4 ticks per frame; a pause of several frames
## after tick 46 (no implicit step: the next tick stays 47); tick 39 sent twice and tick 61 sent in place of 60 (each
## refused as a sequence error, the state unchanged, and the run then completes). Writes the clean run's records to
## OUT and prints "weft replay probe: PASS ..."; exit 1 with "weft replay probe: FAIL: ..." otherwise.

const TICKS := 120
const PAUSE_FRAMES := 5

var pad
var probe: RefCounted
var schedule := ""
var failed := false


func _initialize() -> void:
	_run()


func _fail(message: String) -> void:
	if not failed:
		failed = true
		print("weft replay probe: FAIL: " + message)
		quit(1)


func _packet(t: int) -> PackedByteArray:
	var state: Dictionary = pad.poll(float(t) / 60.0)
	var packet := PackedByteArray([state.mask & 255, state.mask >> 8, int(state.analog)])
	packet.append_array(state.axes)
	return packet


func _step(t: int, packet: PackedByteArray, records: PackedStringArray) -> bool:
	var record: String = probe.replay_step(t, packet)
	if record.is_empty():
		_fail("tick %d refused: %s" % [t, probe.replay_error()])
		return false
	records.append(record)
	return true


# One run of the fixture. group: ticks per frame (0: all in one frame). pause_after: the tick after which the run
# waits PAUSE_FRAMES frames (-1: none). fault: "" or "repeat 39" or "skip 60".
func _replay(group: int, pause_after: int, fault: String) -> PackedStringArray:
	var records := PackedStringArray()
	probe.replay_reset()
	if not pad.parse(schedule):
		_fail("the schedule does not parse")
		return records
	for t in TICKS:
		var packet := _packet(t)
		if fault == "repeat 39" and t == 40:
			var again: String = probe.replay_step(39, packet)
			if not again.is_empty() or not probe.replay_error().begins_with("sequence error") \
					or probe.replay_next_tick() != 40:
				_fail("tick 39 sent twice was not refused as a sequence error")
				return records
		if fault == "skip 60" and t == 60:
			var skipped: String = probe.replay_step(61, packet)
			if not skipped.is_empty() or not probe.replay_error().begins_with("sequence error") \
					or probe.replay_next_tick() != 60:
				_fail("tick 61 in place of 60 was not refused as a sequence error")
				return records
		if not _step(t, packet, records):
			return records
		if t == pause_after:
			for i in PAUSE_FRAMES:
				await process_frame
			if probe.replay_next_tick() != pause_after + 1:
				_fail("the replay stepped during the pause")
				return records
		elif group > 0 and (t + 1) % group == 0:
			await process_frame
	return records


func _run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() != 3 or not FileAccess.file_exists(args[0]):
		_fail("usage: -- SCHEDULE OUT FIRST_RECORD")
		return
	schedule = FileAccess.get_file_as_string(args[0])
	var loaded := GDExtensionManager.get_loaded_extensions()
	if loaded != PackedStringArray(["res://weft_replay.gdextension"]):
		_fail("expected only the test variant loaded, got %s" % [loaded])
		return
	if not ClassDB.class_exists("WeftLift") or not ClassDB.class_exists("WeftReplayProbe"):
		_fail("WeftLift or WeftReplayProbe is not registered")
		return
	var lift: RefCounted = ClassDB.instantiate("WeftLift")
	if lift.function_count() != 8:
		_fail("WeftLift has %d functions, not 8" % lift.function_count())
		return
	probe = ClassDB.instantiate("WeftReplayProbe")
	if not probe.has_method("replay_step"):
		_fail("WeftReplayProbe has no replay_step")
		return
	pad = load("res://addons/port_kit/input/port_pad.gd").new()
	var clean := await _replay(1, -1, "")
	if failed:
		return
	if clean.size() != TICKS or clean[0] != args[2]:
		_fail("the first record is '%s', expected '%s'" % [clean[0] if clean.size() else "", args[2]])
		return
	var controls := {
		"rerun after reset": [1, -1, ""], "2 ticks per frame": [2, -1, ""], "4 ticks per frame": [4, -1, ""],
		"all in one frame": [0, -1, ""], "pause after tick 46": [1, 46, ""], "tick 39 sent twice": [1, -1, "repeat 39"],
		"tick 61 in place of 60": [1, -1, "skip 60"],
	}
	for name in controls:
		var c: Array = controls[name]
		var again := await _replay(c[0], c[1], c[2])
		if failed:
			return
		if again != clean:
			_fail("%s: the records differ from the clean run" % name)
			return
	var out := FileAccess.open(args[1], FileAccess.WRITE)
	if out == null:
		_fail("can't write " + args[1])
		return
	out.store_string("\n".join(clean) + "\n")
	out.close()
	print("weft replay probe: PASS (8 functions, %d records, %d controls agree)" % [clean.size(), controls.size()])
	quit(0)
