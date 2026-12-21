extends SceneTree
## port_pad.gd: button holds and release waits, stick holds and the newest-wins rule, trigger bits, comments, refusals.
## Run headless: godot --headless --path PROJECT --script res://addons/port_kit/test/check_pad.gd
## From rc-godot tests/check_port_pad.gd (tooling 015750d), with counted checks in place of asserts.

const Pad := preload("res://addons/port_kit/input/port_pad.gd")
var failures := 0

func check(ok: bool, label: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL ", label)

func _initialize() -> void:
	var p := Pad.new()
	check(p.parse("0:0x4000 0:0x4000 0:0x0008"), "parse three presses")
	var held := true
	for i in 40:
		held = held and p.poll(i * 0.25).mask == 0x4000
	check(held, "a press holds for 40 polls")
	check(p.poll(10).mask == 0, "then releases")
	check(p.poll(11).mask == 0x4000, "the repeat waits for the release")
	check(p.poll(11).mask == 0x4008, "the next press waits behind it")
	check(p.poll(10).is_empty(), "time going backwards is refused")
	check(p.parse("0:0,-1,1,0/3 1:0.5,0,0,0,0.5,0.4/1"), "parse two stick events")
	var first := p.poll(0)
	check(first.axes == PackedByteArray([128, 0, 255, 128, 0, 0]), "stick bytes")
	var latest := p.poll(1)
	check(latest.mask == 0x100 and latest.axes[0] == 192, "newest stick wins and L2 sets 0x0100")
	latest.axes[0] = 0
	check(p.poll(2).axes[0] == 192, "returned axes are copies")
	check(p.poll(2.01).axes == first.axes, "the older hold resumes")
	check(not p.poll(3.1).analog, "holds end")
	check(p.parse(" # comment\n1:0x0008/0.25\t1:0x4000/2"), "comments, tabs and durations")
	check(p.poll(5).mask == 8, "first press")
	check(p.poll(5.25).mask == 0x4008, "second press after the first one's poll")
	for invalid in ["", "@fs:example", "0:0x10000", "0:1,2", "0:0,1,0,0,-1,0", "1:0x0008/-1", "1:0x0008/NaN"]:
		check(not p.parse(invalid), "refused: " + invalid)
	check(p.poll(5.3).mask == 0x4000, "a refused parse keeps the old schedule")
	print("Pad failures = ", failures)
	quit(1 if failures else 0)
