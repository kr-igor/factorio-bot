# Factory management: results

These are the measurements of `docs/superpowers/plans/2026-12-09-factory-management.md`. Every
number comes from a run's `timeline.jsonl` or the test server; none from memory.

## Task 1: baseline, how calls are spent today

Measured with `ingame/call_report.py` (read-only over a run's `timeline.jsonl`; tests in
`companion/tests/test_call_report.py`):

```
cd companion && uv run python ../ingame/call_report.py <run_dir>... [--json]
```

What it counts:

- **insert + take:** calls of those two tools, and their share of all calls.
- **Status calls:** a call of `power`, `area_status`, `production`, `entity`, `finished` or
  `observe_self` whose next tool call is not an acting action. The next call is another
  observation, a planning or notes call, a `wait` / `continue_command` / `cancel`, or the run
  ends. "of N" is every call of those tools; the rest went straight into an action.
- **Service-able sequences:** maximal runs of `insert` / `take` / `walk_to` with no other action
  between them. Observations, planning and notes don't break a run. A run counts when it has at
  least 2 calls and at least one `insert` or `take`. Each would be one `service` call, so the
  saving is its length minus one.
  - The saving is an upper bound. One sequence can mix rounds that Claude decided one after the
    other on what it saw: collect coal, then fuel with it. A `service` call fixes its items and
    targets up front.

### Checkpoints A and B (test server, seed 424242, 4×)

| | A run 2 (`20261209T092050Z-run-605-0`) | B green (`20261209T095713Z-run-186300-0`) | B copy (`20261209T102802Z-run-327163-0`) |
|---|---|---|---|
| Tool calls | 446 | 192 | 169 |
| insert / take | 155 / 100 | 20 / 36 | 16 / 42 |
| insert + take share | **57%** | 29% | 34% |
| Next most used | craft 41, walk_to 30, build_plan 20, plan_check 20 | craft 31, build_plan 15, walk_to 14, scan 9 | craft 24, walk_to 10, build_plan 10, scan 7, entity 7 |
| Status-tool calls | 23: observe_self 9, area_status 6, power 5, finished 2, entity 1 | 25: area_status 8, observe_self 6, finished 4, power 4, entity 3 | 24: entity 7, observe_self 6, area_status 5, finished 3, power 3 |
| Status calls (no action next) | **11**: area_status 3, observe_self 3, power 3, finished 2 | **17**: area_status 6, entity 3, finished 3, observe_self 3, power 2 | **15**: entity 5, area_status 3, finished 3, power 3, observe_self 1 |
| Service-able sequences | 26 (274 calls, longest 42) | 3 (61 calls, longest 41) | 6 (65 calls, longest 30) |
| Estimated saving with `service` | **248 calls (56%)** | **58 (30%)** | **59 (35%)** |

By checkpoint segment (calls before each checkpoint's entry; a sequence counts in the segment
where it starts):

| Run | Segment (tick) | Calls | insert + take | Status calls (of) | Sequences | Saving |
|---|---|---|---|---|---|---|
| A run 2 | to automation (58677) | 234 | 146 (62%) | 1 (5) | 16 | 139 |
| | to electric-mining-drill (71904) | 44 | 27 (61%) | 1 (3) | 3 | 25 |
| | to logistics (77731) | 21 | 14 (67%) | 0 (1) | 1 | 15 |
| | to run end (185763) | 147 | 68 (46%) | 9 (14) | 6 | 69 |
| B green | to logistic-science-pack (198936) | 72 | 38 (53%) | 4 (5) | 1 | 40 |
| | to fast-inserter (204115) | 5 | 0 | 0 (1) | 0 | 0 |
| | to run end (326627) | 115 | 18 (16%) | 13 (19) | 2 | 18 |
| B copy | to run end (455479) | 169 | 58 (34%) | 15 (24) | 6 | 59 |

### Other runs

| | A run 1 (`20261209T082641Z-run-616-0`, gave up) | green10 (`20261209T131429Z-run-456016-0`, gave up) | Player client, Checkpoint D, part 1 (`20261209T141604Z-run-17327-1`, live) |
|---|---|---|---|
| Tool calls | 248 | 114 | 598 (read while the run was still going) |
| insert / take | 85 / 33 (48%) | 0 / 0 | 253 / 126 (**63%**) |
| Status calls (of) | 2 (14) | 4 (6) | 5 (18) |
| Service-able sequences | 17 (136 calls, longest 26) | 0 | 29 (423 calls, longest 46) |
| Estimated saving | 119 (48%) | 0 | **394 (66%)** |

- green10 spent its calls on `walk_to` 55 and `scan` 41, exploring for ore, and gave up before
  any hand feeding.
- In the player-client bootstrap, the three research segments (automation, electric mining
  drill, logistics) were 61%, 62% and 72% `insert` + `take`.

### What the baseline says

- **Hand feeding and collecting is the largest cost in every bootstrap.** It is 57-72% of calls
  until steam power and the first belts are up (A run 2, the client run). In A run 2 a single
  sequence of 42 calls had no other action between them.
- **Once the factory runs on belts, it drops to 16-34%** (B green after logistic-science-pack,
  B copy). B copy still has 42 `take` calls: 33 from stone furnaces and 9 from wooden chests, which
  collected 1523 iron plates, 233 copper plates and 200 stone for building.
- **Status checks are few in number but frequent at the end of a run.** 11-17 per run are
  followed by no action. They cluster in the last segment, while Claude checks power and output
  before its claim (A run 2: 9 of 11; B green: 13 of 17). Most are `area_status`, `entity` and
  `power`.
- **The upper bound for `service`** in these runs is 248 / 58 / 59 calls, from 446 / 192 / 169.
  Tasks 11 and 12 measure what is really saved.
