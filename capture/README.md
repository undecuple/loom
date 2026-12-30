# capture

A generic headless capture harness for the Godot ports: a hidden display, frame dumps, image sanity checks and a
frame-time bench with p99 reporting. Nothing in it knows about any title; scenes, paths and output folders are
arguments. Generalised from kz2-godot's capture.sh, ci/visual.sh, station_bench and station_report.

| File | What it does |
|---|---|
| `run.sh` | Runs a command on a hidden Xvfb display with Mesa software rendering (llvmpipe GL, or lavapipe Vulkan for Forward+), optionally under openbox |
| `frames.gd` | Godot `--script`: loads a scene and writes PNGs of chosen frames, plus `frames.json` |
| `checks.py` | Nonblank, spatial and known-region colour checks on PNG frames |
| `bench.gd` | Godot `--script`: samples frame interval, viewport CPU and GPU time, draw calls, primitives |
| `bench_report.py` | Percentiles (nearest rank) per view, a pass or fail against a p99 target, a Markdown table |
| `ride_blocks.py` | Compares alternating settings during one run and checks scene load and an untouched control |
| `test/` | A synthetic Godot project and `run_test.sh`, the end-to-end test; no game data |

Everything runs inside the shared shell: `nix develop ./nix`. Python parts use the standard library and
`fidelity/png.py`.

## Hidden display

```sh
capture/run.sh [--size 1920x1080] [--wm] [--vulkan | --gpu] [--mesa DIR] [--icd FILE] [--timeout 300] [--xvfb-wait 120] -- COMMAND [ARGS...]
```

- **Display:** run.sh starts Xvfb on a free display, which it gets from `-displayfd`, so parallel runs don't clash. It exports `DISPLAY`.
  It waits for the display while Xvfb is running, up to `--xvfb-wait` seconds (default 120), and prints how long the
  wait took (`capture/run.sh: Xvfb opened display :N after 0.2 s`) to stderr. An Xvfb that exits fails at once
  (`Xvfb exited before it opened a display`), and one still running without a display after the wait fails as
  `Xvfb is running but opened no display within N s`; both exit 2.
- **Software rendering:**
  - by default, GL goes to Mesa llvmpipe from `$PORT_MESA`, for the Compatibility renderer;
  - `--vulkan` makes Mesa lavapipe (`$PORT_VULKAN_ICD`, or `--icd FILE`) the only visible Vulkan driver, for Forward+ and Mobile. Pass Godot `--rendering-driver vulkan --rendering-method forward_plus`;
  - `--gpu` keeps the host's drivers, and can't be combined with `--vulkan`.
- **`--wm`:** starts openbox first, for tests that need focus, fullscreen or a window list.
- **Exit status:** run.sh returns the command's status, or 124 after `--timeout`, or 2 on its own bad options.
- **Cleanup:** it stops only the Xvfb and openbox it started.

## Frames and checks

```sh
capture/run.sh --vulkan -- godot --path PROJECT --display-driver x11 --windowed --resolution 640x360 \
  --rendering-driver vulkan --rendering-method forward_plus --fixed-fps 60 --audio-driver Dummy \
  --script "$PWD/capture/frames.gd" -- --scene res://scene.tscn --out /abs/out --frames 5,30
python3 capture/checks.py /abs/out/frame_00005.png --grid 4x4 --min-busy 6 \
  --expect clear:10,10,40,20=#10171f --expect marker:200,60,60,60=#d04040~6
```

- **Running the scripts:** `--script` takes the absolute path of a script outside the port's project, so a port uses these in place and needn't copy them.
- **Frame timing:** `--fixed-fps` makes frame N the same game time on every run.
- **`frames.json`:** records the renderer, driver, API version and adapter, so a check can require, for example, Forward+ on lavapipe (`"adapter": "llvmpipe ...`).
- **`checks.py` checks:**
  - **nonblank:** at least `--min-colors` colours and a luminance standard deviation of at least `--min-stddev`;
  - **spatial:** at least `--min-busy` grid cells holding more than one colour;
  - **expect:** the mean colour of each named rectangle is within the tolerance (default 8 per channel).
- **Exit codes:** 0 pass, 1 fail, 2 bad input. `--json` writes the details.

## Render spine (RenderingDevice textures through Texture2DRD)

A route B port draws natively into RenderingDevice textures and shows them in Godot through `Texture2DRD`. The same
tools check that path:
1. capture the port's scene with `frames.gd` on Forward+ (`run.sh --vulkan`);
2. check it with `checks.py`: the colour expectations where the port knows what it drew, `--grid`/`--min-busy` for
   "something was drawn", and `--min-colors` lowered for flat test patterns;
3. assert Forward+ and the adapter from `frames.json`.

The fixture `test/project/rd.tscn` is the reference. A compute shader on the main RenderingDevice writes four
quadrant colours, computed from the pixel position, into a 64x32 RGBA8 texture. A `TextureRect` shows it full
screen through `Texture2DRD`. The scene prints `rd.gd: Texture2DRD shown` once the texture is attached, or
`rd.gd: no RenderingDevice` under Compatibility, which has none.

## Frame-time bench

```sh
godot --path PROJECT --display-driver x11 --fullscreen --resolution 1920x1080 \
  --rendering-driver vulkan --rendering-method forward_plus --audio-driver Dummy \
  --script "$PWD/capture/bench.gd" -- --scene res://scene.tscn --out /abs/bench.json --warmup 90 --samples 240
python3 capture/bench_report.py /abs/bench.json --target-ms 16.7 \
  --expect-renderer forward_plus --expect-size 1920x1080 --require-focus
```

- **The target:** the default is the ports' bar: p99 at or under 16.7 ms at 1080p with Forward+ (the recomps' desktop renderer; Compatibility is not used for them). Pass `--expect-*` so a run at another size or renderer can't pass by accident.
- **Focus:** `--require-focus` fails a run with any sampled frame unfocused. It also refuses (exit 2) a report whose
  `unfocused_frames` is missing, null, not an integer or more than the sampled frames (samples times views), so a
  report can't claim focus it didn't measure. Without the flag, older reports without the count still give timings.
- **What bench.gd does:**
  - turns vsync off and uncaps the frame rate;
  - refuses `--fixed-fps` and headless runs;
  - counts frames sampled without window focus;
  - writes a PNG of each view beside the JSON, so you can check what was measured.
- **Several views:** if the scene's root has `bench_view_count()` and `set_bench_view(index)`, each view is warmed up and sampled in turn.
- **GPU timings:** they come from a real display on real hardware, not from run.sh. Book the GPU like any other GPU run. Under llvmpipe or lavapipe, a bench only shows that the pipeline works, though lavapipe does report GPU timestamps.

## Compare settings in one run

Switch settings several times during a timed run. Record the start and each switch in BLOCKS using the
same clock, in epoch seconds. Give each block an increasing number and a single-word label. Consecutive
labels must differ. The first label is the baseline.

```text
1000 start
1002 block 1 off
1012 block 2 on
1022 block 3 off
1032 block 4 on
1042 end
```

LOG has one sample a second, for example `tick t=4 cost=10 idle=3 draws=80 ready=1`. Use whitespace
between fields. The tool searches each line with `--line`, then reads numeric fields from that line.
Time `t` is increasing seconds since `start`. At a switch the new block owns the sample. Give the planned
end time as `EPOCH end` if the last block differs in length from its predecessor. Otherwise the tool
assumes the last two blocks have the same duration. Samples at or after the end are excluded.

```sh
python3 capture/ride_blocks.py LOG BLOCKS --line '^tick ' --measure cost --control idle --scene draws \
  --first-within 5 --settle 2 --where 'ready>=1' --where 'draws>=60' --ratio-bar 0.05 --scene-tol 0.05
```

Choose a control that times work the setting leaves untouched. Each of the three key lists accepts
comma-separated names. Keep the lists disjoint. Samples before the first block and the first
`--settle` seconds of **each** block are ignored (default 0). Every `--where` condition must pass.
Here the first usable sample in block 1 is at `t=4`.

Before filtering or settling, the first sample at or after the start must arrive by `--first-within` seconds after
`start` (optional). A measured line must fall in the last second of the final block, here
`41 <= t < 42`. The tool also checks the entire log for a failed start, including lines outside
`--line`. It recognizes messages such as `start failed` and `failed to launch` without regard to case.
Use `--failed-start REGEX` to replace this pattern for a different log. A failed start, late first
sample or missing final sample gives `VERDICT INCOMPLETE` with the reason and `CHECK FAIL` (exit 1).
The tool skips the comparison in these cases.

The `loom.ride-blocks/1` report gives each label's sample count and means, plus medians for measures
and controls. `RATIO` divides each mean by the first label's mean. Longer blocks contribute more samples.
`PAIR` compares the means on either side of each switch, always dividing the later-listed label by
the earlier-listed one, even on the return switch. An empty block skips both adjoining comparisons.
`AGREE` counts how often the sign of the change matches the overall change for those two labels.
A tie agrees only with a tie. Check these counts for drift before relying on the pooled result.

- Both thresholds are fractions of the absolute baseline mean and default to 0.05 (5%).
  A scene change above `--scene-tol` or a control change at or above `--ratio-bar` gives
  `VERDICT no verdict` with a reason and `CHECK FAIL` (exit 1). A moving control can indicate
  a change in machine load. A missing label's samples or a zero measure or control baseline also
  prevents a verdict. A zero scene baseline requires another zero.
- Otherwise, a change in either direction at or above `--ratio-bar` on any measure gives
  `VERDICT difference` with the comparisons that reached it. Smaller changes give
  `VERDICT no difference`. Both give `CHECK PASS` (exit 0). The pair counts are diagnostic.
- Invalid options, malformed schedules and missing or invalid required fields give exit 2.

## Tests

```sh
python3 -m unittest discover -s capture              # 17 synthetic tests, no display needed, about 15 s
python3 -W error::ResourceWarning -m unittest discover -s capture/test  # synthetic timed runs
nix develop ./nix -c capture/test/run_test.sh        # end to end on Xvfb, llvmpipe and lavapipe, about 11 s
```

**`test_run_wait.py`** runs run.sh with a stand-in Xvfb: one that takes 11 s (past the old fixed 10 s wait) is waited
for and the wait is reported; one that runs without a display fails by its message after `--xvfb-wait 2` and is
stopped (with the deadline removed, the test fails by name: `capture/run.sh was still waiting for Xvfb after 30 s`);
one that exits fails at once by its message; a non-numeric `--xvfb-wait` is refused.

**`run_test.sh`:**
- runs everything below twice: Compatibility on llvmpipe, and Forward+ on lavapipe;
- renders `test/project`: four unshaded colour quads at known pixel places, plus spinning lit cubes;
- dumps frames 5 and 30 and checks them, including every quad's colour;
- runs three negative controls: identical frames, a wrong colour, and an impossible busy-cell count;
- requires each run's `frames.json` to name the expected renderer and a Mesa software adapter;
- runs a two-view bench and its report, and checks that a wrong `--expect-renderer` fails;
- **render spine:**
  - captures `rd.tscn` on Forward+ (lavapipe), and requires the four quadrant colours exactly where the compute
    shader put them, Forward+ and llvmpipe in `frames.json`, and the scene's "shown" line;
  - runs the same scene under Compatibility, where there's no RenderingDevice, and requires the same checks to
    fail;
- checks that run.sh refuses `--vulkan` with `--gpu` and a missing ICD.

`nix flake check ./nix` runs the unit tests, and this end-to-end test as the check `capture`.

## Limits

- **Platform:** only Linux and X11 are tested.
- **What the checks catch:** they find blank, collapsed and misplaced output. Matching against a reference image is fidelity/'s job.
- **Not moved yet:** kz2-godot's KZ2-specific CI fixtures (check_visual's split panels, check_session, check_profile, check_desktop and others in moves.md step 3). They can be rebuilt on top of this harness. check_visual depends on the generation store, which moves with pack/ in step 5.
