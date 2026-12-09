# `plan_script`: results

These are the measurements of `docs/superpowers/plans/2026-12-09-plan-script.md`. Every number
comes from a run's `timeline.jsonl` or from the numeric fields of its `transcript.jsonl`; none
from memory.

## Task 1: the "before" baseline

Measured with `ingame/call_report.py` (tests in `companion/tests/test_call_report.py`):

```
cd companion && uv run python ../ingame/call_report.py <run_dir>... [--json] [--live-ok]
```

The transcript is read through a whitelist (`transcript_numbers`): event `type` / `subtype`, the
thinking estimates, `thinking_duration_ms`, timestamps, numeric `usage`, the model id, content
block types and `mcp__factorio__*` tool names. No message text, thinking text, tool input or
result, `cwd` or account field is read into the report; a canary test proves it. The report
refuses the transcript of a run with no `run_end` unless `--live-ok` is given.

### Which number is "thinking tokens"

On Checkpoint D part 2 (`20261209T145110Z-run-155425-1`):

| Measure | Value | What it is |
|---|---|---|
| Thoughts' `estimated_tokens` (last value of each rising run) | **188 452** in 188 thoughts | Claude Code's own running estimate while Claude thinks. **The report's measure**, labelled "estimated by Claude Code". |
| Sum of `estimated_tokens_delta` | 188 452 | The same number: the deltas add up to the thoughts' final values. |
| `result` event, `usage.output_tokens` | 273 856 | All output of the session: thinking plus tool inputs and text. The estimate is 69% of it. |
| Per-message `message.usage.output_tokens` | 9 568 over 757 entries | 2-24 per entry: a streaming-start count, not the message's output. Not a measure of thinking. |
| `thinking_duration_ms` | 1 857 787 ms (31 min) over 217 entries, max 527 447 ms | Time spent thinking. 217 entries against 188 thoughts: 29 thoughts were too short for an estimate event (under 50 tokens). |

The estimate runs at about 100 tokens per second of thinking (188 452 tokens over the thoughts'
1 844 s; the longest thought 102.8 tokens/s). It moves in steps of 50-150.

Across the completed runs the estimate is 38-69% of the `result` event's output tokens (A run 1
38%, A run 2 46%, B copy 51%, green10 60%, B green 69%, D part 2 69%). D part 1 has no `result`
event.

**The roadmap's 21 000 figure.** The longest thought of D part 2 was **54 200 estimated tokens
over 527 s (8.8 min)**. It ended in the `plan_save` of `gm-i2`, the green module. The roadmap's
"over 21 000 tokens, more than 3½ minutes" agrees with this thought seen while it was still
running: at its 102.8 tokens/s, 3½ minutes is about 21 600 tokens. No other thought of the run
exceeds 6 750 tokens.

### What it counts

- **Thinking:** estimated tokens, thoughts, the longest thought (tokens, ms, the tool after it),
  and the share before design tools (planning and script tools) and before actions. A thought is
  attributed to the call after it by time, so it falls in that call's checkpoint segment. On
  three runs checked, 360 of 365 thoughts matched the tool of that timeline call.
- **Entities placed:** `place` finished = 1; `place_line` = `report.placed`; `build_plan` =
  `report.built_now`, else `report.chunk.built`, else the length of `report.built`.
- **Entities planned:** the `entities` of each `plan_saved`.
- **Per module copy:** for each plan save, `design_calls` are the planning calls since the
  previous save, and `build_calls` are all the calls from the save to the `build_plan` that
  finished the plan (`progress.done`). Thinking is summed over the same windows. A copy is a plan
  saved by `plan_tile` / `plan_transform` / `script_run`, or a name saved before. This is an
  approximation: interleaved work is counted in the window where it happens.

### Per run

| Run | Calls | Thinking tokens (thoughts) | Longest thought: tokens / s / next tool | Before design / actions | Placed | Planned | **Tokens per placed** | Tokens per planned |
|---|---|---|---|---|---|---|---|---|
| A run 1 (`20261209T082641Z-run-616-0`, gave up) | 248 | 17 960 (59) | 1 050 / 14 / wait | 15% / 65% | 33 | 0 | 544 | - |
| A run 2 (`20261209T092050Z-run-605-0`) | 446 | 57 771 (103) | 8 350 / 84 / plan_rates | 41% / 49% | 609 | 429 | **95** | 135 |
| B green (`20261209T095713Z-run-186300-0`) | 192 | 64 453 (63) | 10 400 / 110 / set_research | 17% / 49% | 555 | 668 | **116** | 96 |
| B copy (`20261209T102802Z-run-327163-0`) | 169 | 39 956 (57) | 7 150 / 69 / notes_write | 29% / 31% | 517 | 1 262 | **77** | 32 |
| green10 (`20261209T131429Z-run-456016-0`, gave up) | 114 | 20 877 (30) | 6 400 / 67 / area_status | 13% / 35% | 0 | 0 | - | - |
| D part 1 (`20261209T141604Z-run-17327-1`) | 598 | 82 786 (120) | 10 600 / 105 / notes_write | 21% / 52% | 448 | 673 | **185** | 123 |
| D part 2 (`20261209T145110Z-run-155425-1`) | 472 | 188 452 (188) | **54 200 / 527 / plan_save** | **54%** / 32% | 2 008 | 2 019 | **94** | 93 |

Planned is higher than placed where plans were saved again or never built: a name saved twice
counts twice.

### Calls and thinking per module (means per plan save)

| Run | Originals: saves (built) | Design calls / thinking | Build calls / thinking | Copies: saves (built) | Design calls / thinking | Build calls / thinking |
|---|---|---|---|---|---|---|
| A run 2 | 4 (2) | 8.8 / 11 600 | 22.0 / 1 207 | 1 (0) | 2.0 / 9 650 | - |
| B green | 3 (2) | 4.0 / 17 231 | 21.0 / 2 237 | 1 (1) | 2.0 / 476 | 84.0 / 15 072 |
| B copy | 2 (0) | 1.0 / 5 981 | - | 6 (3) | 3.0 / 3 098 | 37.7 / 8 555 |
| D part 1 | 3 (1) | 7.3 / 23 528 | 37.0 / 596 | 3 (2) | 1.7 / 2 961 | 18.0 / 1 324 |
| D part 2 | 10 (8) | 3.5 / 13 139 | 21.6 / 5 841 | 4 (3) | 1.8 / 5 877 | 7.7 / 651 |

Calls per module copy (the design mean plus the build mean): B green 86, B copy 41, D part 1 20,
D part 2 9.5. Scripts: none written in any run (the tools don't exist yet).

### By checkpoint segment (D, the largest)

| Run | Segment (tick) | Calls | Thinking (thoughts) | Longest | Before design | Placed | Tokens per placed |
|---|---|---|---|---|---|---|---|
| D part 1 | to automation (58514) | 246 | 24 064 (62) | 2 000 | 23% | 45 | 535 |
| | to electric-mining-drill (73515) | 114 | 15 762 (17) | 6 050 | 1% | 38 | 415 |
| | to logistics (109498) | 214 | 40 236 (37) | 10 600 | 30% | 260 | 155 |
| | after the last checkpoint | 24 | 2 724 (4) | 2 300 | 0% | 105 | 26 |
| D part 2 | to logistic-science-pack (200527) | 185 | 116 087 (89) | **54 200** | 65% | 933 | 124 |
| | to fast-inserter (214624) | 56 | 32 664 (28) | 6 750 | 65% | 350 | 93 |
| | to steel-processing (240606) | 132 | 33 265 (54) | 4 900 | 13% | 725 | 46 |
| | to run end (261184) | 99 | 6 436 (17) | 1 250 | 0% | 0 | - |

### Snapshot of the live run (not part of the baseline)

Checkpoint D continuation `20261209T174811Z-run-281843-1` was still running when read (with
`--live-ok`): 158 calls, 27 103 tokens in 54 thoughts, longest 2 400 tokens / 26 s, 111 placed,
401 planned. The `plan_transform` copy `strip-s6` took 8 design calls and 18 360 tokens before
its save.

### What the baseline says

- **Design thinking is the cost that grows.** In D part 2, 54% of the thinking came before
  design tools. One thought, the green module `gm-i2`, was 54 200 tokens and 8.8 minutes: 29% of
  the run's thinking. Its build then took another 89 calls and 33 792 tokens.
- **Thinking is about 80-185 estimated tokens per placed entity** in the runs that built (A run 2
  95, B green 116, B copy 77, D part 1 185, D part 2 94). The bootstrap segments run 300-540 per
  entity (A run 2 to automation 316, D part 1 535 and 415), because little is placed while
  hand-feeding.
- **Copies are already cheaper when a transform applies.** Copies averaged 1.7-3.0 design calls,
  against 1.0-8.8 for originals (3.5-8.8 outside B copy), and fewer design tokens in all five runs
  (from 9 650 against 11 600 in A run 2 to 476 against 17 231 in B green). But copies that needed rethinking cost as much as originals:
  `col-cu1` 15 046 tokens and `strip-s6` (live) 18 360. B copy's `plan_transform` copy
  `green_b_east` took 91 build calls and 23 661 tokens.
- **The thinking time is the game's pause time.** D part 2 spent 31 of its 61 minutes in
  thinking (`thinking_duration_ms` against the `result` event's `duration_ms` of 3 658 777).
- Task 7 compares against these numbers: tokens per placed and per planned entity, the longest
  thought, and calls and thinking per module copy.
