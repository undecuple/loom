extends RefCounted
## A scripted pad: replays a schedule of button presses and stick moves, one state per host poll.
##
## Schedule text (the unanchored, whitespace-delimited subset of the PAD_SCRIPT v2 format the PS3 recomp ports use):
## tokens AT:VALUE[/DURATION], separated by spaces, tabs or newlines; "#" starts a comment. AT is seconds since the
## first poll.
## - VALUE as hex (0x4000) is a button mask of 1..0xFFFF. Without a duration it is held for 40 polls; a press of a
##   button that is still held, or behind another press starting the same poll, waits for the release.
## - VALUE as 4 or 6 numbers is the sticks (lx, ly, rx, ry in -1..1) and optionally the L2 and R2 triggers (0..1),
##   held for DURATION seconds (default 1). The newest analog event wins. A trigger over half sets 0x0100 or 0x0200.
## At most 1024 events; anything else (anchors such as @fs:, bad numbers) fails parse().
## poll(seconds) returns {"mask", "axes" (lx, ly, rx, ry, l2, r2 as bytes, sticks centred on 128), "analog"}, or {}
## for a time before the previous poll. Call it once per real host poll.
## Moved from rc-godot native/port_pad.gd (tooling 015750d) under MIT.

var events: Array[Dictionary] = []
var last_time := -1.0
var sequence := 0
var previous := 0

func parse(text: String) -> bool:
	var parsed: Array[Dictionary] = []
	for line in text.split("\n"):
		var body := line.get_slice("#",0).replace("\t"," ").replace("\r"," ")
		for token in body.split(" ",false):
			var parts := token.split(":")
			if parts.size()!=2 or not parts[0].is_valid_float():
				return false
			var at := parts[0].to_float()
			if not is_finite(at) or at<0 or parsed.size()>=1024:
				return false
			var fields := parts[1].split("/")
			var duration := -1.0
			if fields.size()>2:
				return false
			if fields.size()==2:
				if not fields[1].is_valid_float():
					return false
				duration = fields[1].to_float()
				if not is_finite(duration) or duration<0:
					return false
			var values := fields[0].split(",")
			var axes := PackedByteArray()
			var mask := 0
			if values.size()==1:
				if not fields[0].is_valid_hex_number(true) or fields[0].length()>6:
					return false
				mask = fields[0].hex_to_int()
				if mask<=0 or mask>65535:
					return false
			elif values.size()==4 or values.size()==6:
				axes.resize(6)
				for i in values.size():
					if not values[i].is_valid_float():
						return false
					var value := values[i].to_float()
					if not is_finite(value) or absf(value)>1 or (i>=4 and value<0):
						return false
					var scaled := value*255 if i>=4 else 128+value*128
					axes[i] = mini(255,int(scaled+0.5))
				if duration<0:
					duration = 1.0
			else:
				return false
			parsed.append({"at":at,"duration":duration,"axes":axes,"mask":mask,
				"order":0,"start":0.0,"remaining":40})
	if parsed.is_empty():
		return false
	events = parsed
	last_time = -1.0
	sequence = 0
	previous = 0
	return true

func poll(seconds: float) -> Dictionary:
	if events.is_empty() or not is_finite(seconds) or seconds<0 or seconds<last_time:
		return {}
	last_time = seconds
	var blocked := false
	var mask := 0
	var newest := 0
	var axes := PackedByteArray([128,128,128,128,0,0])
	for event in events:
		if event.order==0:
			if seconds<event.at:
				continue
			if event.mask!=0:
				var wait_for_release: bool = blocked or (previous & event.mask)!=0
				blocked = true
				if wait_for_release:
					continue
			sequence += 1
			event.order = sequence
			event.start = seconds
		if event.duration<0:
			if event.remaining==0:
				continue
			event.remaining -= 1
		elif seconds-event.start>event.duration:
			continue
		if event.mask!=0:
			mask |= event.mask
		elif event.order>newest:
			newest = event.order
			axes = event.axes.duplicate()
	if axes[4]>127:
		mask |= 0x0100
	if axes[5]>127:
		mask |= 0x0200
	previous = mask
	return {"mask":mask,"axes":axes,"analog":newest>0}
