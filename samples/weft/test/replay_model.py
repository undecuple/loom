"""Weft replay's fixture and its independent model: the pad schedule, the expected packet for every tick, and the
replay transition over Weft's lifted functions. Standard library only.

The fixture is fixed: 120 ticks at 60 polls a second, polled at t / 60 seconds for t = 0..119, each time computed
directly from the integer tick. The packet is 9 bytes: mask low, mask high, analog present, then LX, LY, RX, RY, L2,
R2. The expected packets are written out by hand (RUNS), and model_packets() works them out again from the schedule
in exact rational arithmetic, so a mistake in one shows up against the other.

The replay transition, per tick t with packet bytes b0..b8 (all arithmetic modulo 2^64):
    x = state + t;  x = 257 * x + b  for each byte b
    y = r3 after function t % 8 runs on a zeroed context with r3 = x
    state = 33 * state + y + t;  signal = y & 0xFFFF
and each tick's record is "tick function x y state signal": two decimal fields, then lowercase zero-padded hex of
widths 16, 16, 16 and 4, single spaces, ASCII, one LF per record, no header.
"""
import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import make_disc  # noqa: E402

SCHEDULE = "0:0x4000 1:-1,1,0,0.5,1,0/0.5\n"
TICKS = 120
RATE = 60
FUNCTIONS = 8
M64 = (1 << 64) - 1
FIELDS = ("mask_lo", "mask_hi", "analog", "lx", "ly", "rx", "ry", "l2", "r2")
TRACE_FIELDS = ("tick", "function", "x", "y", "state", "signal")
NEUTRAL = (0, 0, 0, 128, 128, 128, 128, 0, 0)
# The expected packets by hand: (first tick, last tick, packet), inclusive.
RUNS = (
    (0, 39, (0, 64, 0, 128, 128, 128, 128, 0, 0)),      # button 0x4000: no duration, so 40 polls
    (40, 59, NEUTRAL),
    (60, 90, (0, 1, 1, 0, 255, 128, 192, 255, 0)),      # sticks and L2 from 1 s through 1.5 s inclusive; L2 sets 0x0100
    (91, 119, NEUTRAL),
)
BYTES = 9 * TICKS
ACTIVE = 71


def hand_packets():
    out = []
    for first, last, packet in RUNS:
        out += [packet] * (last - first + 1)
    if len(out) != TICKS:
        raise AssertionError("RUNS does not cover every tick")
    return out


def _events(schedule):
    """The schedule's events as exact numbers. Only the forms the fixture uses: AT:MASK and AT:AXES[/DURATION]."""
    events = []
    for token in schedule.split():
        at, value = token.split(":")
        duration = None
        if "/" in value:
            value, d = value.split("/")
            duration = Fraction(d)
        if "," in value:
            axes = []
            for i, v in enumerate(Fraction(s) for s in value.split(",")):
                scaled = v * 255 if i >= 4 else 128 + v * 128
                axes.append(min(255, int(scaled + Fraction(1, 2))))   # int() of a non-negative Fraction floors
            axes += [0] * (6 - len(axes))
            events.append({"at": Fraction(at), "mask": 0, "axes": axes,
                           "duration": Fraction(1) if duration is None else duration})
        else:
            events.append({"at": Fraction(at), "mask": int(value, 16), "axes": None, "duration": duration})
    return events


def model_packets(schedule=SCHEDULE, ticks=TICKS, rate=RATE):
    """Each tick's packet, from the schedule rules in exact arithmetic: an event starts on the first poll at or after
    its time (a button waits while it, or a button starting the same poll, is held); a button without a duration lasts
    40 polls; anything with a duration p/q, started at tick s, is active on tick t while (t - s) * q <= rate * p."""
    events = _events(schedule)
    order = 0
    previous = 0
    out = []
    for t in range(ticks):
        now = Fraction(t, rate)
        blocked = False
        mask = 0
        newest = 0
        axes = [128, 128, 128, 128, 0, 0]
        for e in events:
            if "start" not in e:
                if now < e["at"]:
                    continue
                if e["mask"]:
                    wait = blocked or (previous & e["mask"]) != 0
                    blocked = True
                    if wait:
                        continue
                order += 1
                e["order"], e["start"], e["left"] = order, t, 40
            if e["duration"] is None:
                if e["left"] == 0:
                    continue
                e["left"] -= 1
            else:
                d = e["duration"]
                if (t - e["start"]) * d.denominator > rate * d.numerator:
                    continue
            if e["mask"]:
                mask |= e["mask"]
            elif e["order"] > newest:
                newest, axes = e["order"], list(e["axes"])
        if axes[4] > 127:
            mask |= 0x0100
        if axes[5] > 127:
            mask |= 0x0200
        previous = mask
        out.append((mask & 255, mask >> 8, 1 if newest else 0, *axes))
    return out


def active(packet):
    return packet[0] != 0 or packet[1] != 0 or packet[2] != 0


def record(t, function, x, y, state, signal):
    return f"{t} {function} {x:016x} {y:016x} {state:016x} {signal:04x}"


def trace(packets=None, funcs=None):
    """The 120 replay records from the packets (default: the hand table) and Weft's functions (default: the
    disc's program, run through make_disc.model)."""
    packets = hand_packets() if packets is None else packets
    funcs = make_disc.program() if funcs is None else funcs
    if len(funcs) != FUNCTIONS:
        raise ValueError(f"the replay fixture needs {FUNCTIONS} functions, not {len(funcs)}")
    state = 0
    out = []
    for t, packet in enumerate(packets):
        x = (state + t) & M64
        for b in packet:
            x = (257 * x + b) & M64
        f = t % FUNCTIONS
        y = make_disc.model(funcs[f], x)
        state = (33 * state + y + t) & M64
        out.append(record(t, f, x, y, state, y & 0xFFFF))
    return out
