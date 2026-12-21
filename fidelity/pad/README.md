# fidelity/pad: the Godot pad against the port's own pad player

A recomp port drives scripted play (boot to menu, new game, save and load) from pad schedules. `compare_pad.py`
checks that port_kit's `input/port_pad.gd` replays a schedule exactly as the port's own C pad player does, poll by
poll. Then the same schedules can drive the Godot build.

```sh
python3 fidelity/pad/compare_pad.py --player PORT/libs/input/cellPad.c --header PORT/libs/input/pad_script_anchor.h \
    schedules/newgame-play.txt schedules/save-load.txt [--rates 30,60] [--seconds 330]
```

**How it works:**
1. The player's schedule code is cut from `--player`, between `--begin` (default: the line including the anchor
   header) and `--end` (default: the `/* HLE args are GUEST` comment).
2. It's built with `pad_host.c`, using clang by default (`--cc`), and polled at each rate for `--seconds`.
3. `pad_digest.gd` replays the same schedule through `port_pad.gd`, in a temporary project holding port_kit.
4. Both sides must report the same number of events, the same number of active polls, and the same SHA-256 of the
   state stream (9 bytes per poll: mask low, mask high, analog, six axes).

Exit 1 on any disagreement.

Nothing is booted and nothing is emulated: only the player's source is read and compiled into the host driver. That
works on a frozen port's checkout, read-only (run it in `sandbox/private.sh` with `--ref` binds). No port code is
copied into this repository.

**Test:** `fidelity/pad/test/test_compare_pad.py` (the flake's `pad` check), against `synthetic_player.c`. That's an
independent C version of the rules, written for this repository and laid out the way a port's player is cut. It
covers:
- agreement on two schedules at 30 and 60 Hz, with the active-poll counts worked out by hand;
- a one-rule change in the player (a 39-poll press) being caught;
- a missing cut mark;
- rc-godot's exact packet stream and its refusals;
- a bad rate.

**Origin:** rc-godot `tools/compare_pad.py`, `tests/pad_host.c`, `tests/pad_digest.gd` and `tools/test_port_pad.py`
(tooling 015750d), moved under MIT. The player paths, schedules, rates, duration, cut marks and compiler became
arguments, and the bwrap wrapper (`ci/compare_pad.sh`) gave way to `sandbox/private.sh`.
