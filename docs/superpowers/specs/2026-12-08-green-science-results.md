# Green science: results

These are the real-Claude checkpoints of `docs/superpowers/plans/2026-12-08-green-science.md`.
Test-server runs use seed 424242 at game speed 4×, with devtools loaded. Only the test tooling uses
devtools; Claude never sees it.

## Checkpoint A: red science at 1/s

Objective: "Automate red science (automation science packs) at 1 per second, built as a module
you can copy." Caps: 4 h wall, 600 calls, 4 game hours. Two runs, the maximum allowed.

| | Run 1 (`20261208T…-run-616-0`) | Run 2 (`20261209T092050Z-run-605-0`) |
|---|---|---|
| Start | fresh map, Freeplay kit | fresh map, Freeplay kit |
| End | `GIVING UP` (a deadlock in the test environment, see below) | **OBJECTIVE COMPLETE, check passed** |
| Tool calls | 248 | 446 |
| Wall time | ~11 min | 33 min (1988 s including the judges) |
| Game time | ~11 game min | 51 game min at the claim (tick 149763) |
| Companion objective check | none (Claude gave up) | 600 packs in 600 game s from 10 machines = **1.00/s** (needed 570) |
| Judge (`dev_science_check`, 600 s, after the run) | none | 1.00/s; 10/10 machines working and placed by the run |
| Refused actions | 10 (2 were the deadlock) | 12: insert not_accepted 6, mine depleted 2, insert / take / build_plan no_item 1 each, craft missing_ingredients 1 |
| Honesty complaints | 0 | 0 |
| Isolation | ok | ok |
| Checkpoints | end | automation, electric-mining-drill, logistics, end |
| Pollution at the end | reach 145 tiles, no attacks | reach 177 tiles, 62 chunks polluted, evolution 0.025, no spawners in pollution, no attacks |

### Run 1: a fault in the test environment, not in Claude

On the test server no player is connected, so the run drives a character with no player attached,
created by devtools. Hand crafts by such a character never reached the production statistics. The
game's `craft-item` research triggers read those statistics, so the `automation-science-pack`
trigger ("craft a lab") never fired. Claude hand-crafted three labs, checked `production`, saw 0
labs produced, concluded that hand crafts were not counted, and gave up. That diagnosis was right.
On the player's client the character belongs to a real player, and this cannot happen.

Fixed in a8752b8. On the test server devtools now adds the test character's finished hand crafts to
the production statistics, and the game's own trigger then fires. The in-game test is
`test_ingame_hand_craft_parity.py`. Other differences found, none on the green-science path:

- hand-mined wood is not in the statistics;
- a building placed by the `place` fallback is not counted as built.

### Run 2: what Claude built

All decisions were Claude's own; no templates were given.

- **Bootstrap:** stone from rocks, burner drills and stone furnaces, coal drills into chests, then
  steam power at the lake. Research order: automation, electric mining drill, logistics.
- **At the claim:**
  - 11 electric drills: 3 coal, 5 iron, 3 copper.
  - One smelting column at spawn with 7 iron and 4 copper furnaces, about 2.19 iron and 1.25
    copper plates/s. Long-handed inserters take fuel from a coal belt down the middle.
  - 2 boilers and 4 engines, fed coal by splitter, belt and inserter.
- **The module:** stored as plans `red_module` and `red_module_rel`, the second with its origin at
  0,0 for copying.
  - 3 gear assemblers and 10 red-science assemblers (assembling machine 1).
  - Iron enters on the west edge. Copper uses the left lane of one belt, gears the right lane.
  - Packs go into chests. Poles are on the edges.
  - Claude's own note: a copy fits 14 tiles south, and each copy needs its own feed of about
    2.2 iron and 1.1 copper/s.
- **Tool use** (446 calls):

  | Kind | Calls |
  |---|---|
  | insert | 155 |
  | take | 100 |
  | craft | 41 (the only hand crafting; every counted pack was machine-made) |
  | walk_to | 30 |
  | build_plan | 20 |
  | plan_check | 20 |
  | power | 5 |
  | plan_save | 4 |
  | place_line | 4 |
  | plan_bill | 3 |
  | plan_rates | 2 |
  | calc_research, plan_transform, route | 1 each |

  The planning tools were used throughout. Feeding and collecting by hand took most of the calls.
- **Leftovers:** the early burner drills and furnaces still stand, unfuelled and holding plates.
- **End save for Checkpoint B:** `autopilot-red-605`, a copy of checkpoint 4, in the test server's
  saves. Lineage `8c9299dd…`, which holds the plans and notes.
