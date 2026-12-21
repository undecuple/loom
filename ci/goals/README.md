# ci/goals: what "done" means for each title

Each port keeps a GOAL file built from [docs/goal-template.md](../../docs/goal-template.md): seven acceptance checks
in a fixed order, each ticked only with its evidence written under it. `status.py` reads them and prints the queue.

```sh
python3 ci/goals/status.py --roster roster.json        # titles in release order
python3 ci/goals/status.py docs/GOAL.md                # one title
python3 ci/goals/status.py --roster roster.json --json
```

A roster is `{"goals": [{"id": "kz3", "goal": "docs/GOAL.md"}, ...]}`, with paths relative to the roster file. The
output gives, per title, the checks done, then `DONE`, `NEXT` (the first unchecked check of the first unfinished
title) or `QUEUED`, and the check's name. These are errors (exit 2), because the queue never guesses:
- a missing or repeated `## Campaign acceptance` section;
- checks not numbered 1 to 7 (`--checks N` for another count);
- a `· NN / MM` header that disagrees with the title's place in the roster.

The status only reads what people recorded. It schedules nothing and signs nothing off.

**Origin:** rc-godot `campaign_status.py` and its seven-check GOAL files (integration 015750d), moved under MIT (project
decision, 2026-12-20). R&C's fixed ten-title roster became a roster file; the `· NN / MM` header became optional; the
template's references follow the route B rules (an off-line reference capture, nothing emulated at play time).

**Test:** `python3 -m unittest discover -s ci/goals`: 5 tests, including the template itself.
