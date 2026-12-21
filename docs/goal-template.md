# Goal · TITLE

A port's GOAL file says what "done" means for one title and records the evidence, check by check. Copy this file to
the port's `docs/GOAL.md`, replace TITLE, SERIAL and VERSION, and keep the seven checks in this order:
`ci/goals/status.py` reads them. A check is ticked (`[x]`) only with its evidence written under it. A blocked check
stays open with its reason. A partial result is kept, not deleted, when work is interrupted.

## Campaign acceptance

The target is a native Godot 4 PC game, built locally from the player's own copy, with nothing emulated at play time.

1. [ ] **Source and reference.** Identify the supplied material and exact build (SERIAL, VERSION) by digest. Record
   the starting save, inputs, camera and time window for the reference. Two clean local imports must agree by digest.
2. [ ] **First scene.** Show the title's own scene in a Godot capture at the matched camera, next to a matched
   reference (an off-line RPCS3 capture from the developer's own copy, or PS3 footage). Record geometry, material,
   lighting and UI differences. A missing scene, a fallback view, a lab render or another port's frame cannot pass.
   Keep source data and captures local.
3. [ ] **First playable checkpoint.** Record a continuous spawn-to-checkpoint run with movement, camera, collision
   and the relevant interactions. Confirm the checkpoint state after a cold restart. Repeat with keyboard and
   controller.
4. [ ] **Systems.** Check weapons, animation and audio timing, effects, AI, triggers, menus, prompts and glyph
   changes where they apply. Record each difference against matched evidence, approximations included.
5. [ ] **Campaign coverage.** List the required stages and transitions from verified references. For every stage
   record entry, exit, restart and the next stage. Require a fresh-profile start through the ending and a resumed run
   without a progression blocker. Count verified stages against the list.
6. [ ] **Native and performance checks.** Verify a clean launch with no emulator, guest runtime or original
   executable at play time. Record frame-time p50, p95 and p99, missed deadlines, peak memory and load times during
   combat and transitions. Evaluate optional extras (FOV, spatial audio, 1440p and 4K) separately.
7. [ ] **Independent sign-off.** Reproduce the final run from the documented revisions and local inputs. Record the
   remaining limits, the review result and the CI checks before marking the title complete.

For each check, add the revision, command, result, private evidence identifier, reviewer findings and the next open
check. Never commit raw inputs, saves or captures. Synthetic tests and tooling checks cannot satisfy these checks.

## Tooling checkpoints

Engineering steps that support the checks above (fixtures, viewers, converters) are recorded here, apart from the
acceptance section, so they never read as game progress.
