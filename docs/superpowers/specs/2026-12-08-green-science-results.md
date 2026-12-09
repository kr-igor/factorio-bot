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

## Checkpoint B: green science at 1/s as one module, then a copy to 2/s

### Green (`20261209T095713Z-run-186300-0`, from `autopilot-red-605`)

Objective: "Automate green science (logistic science packs) at 1 per second as one copyable
module, with the research it needs." Caps: 6 h, 1000 calls, 6 game hours.

- **Result:** OBJECTIVE COMPLETE on the first run, in 192 calls and 28 min wall time.
- **Objective check:** 600 packs in 600 game s from 12 machines = **1.00/s**. The judge agreed:
  1.00/s with 12/12 machines working, all placed by the run.
- **Research:** logistic-science-pack, then fast-inserter, in 3 labs fed by inserters from the
  red-pack chests.
- **Module:** `green_module`, 29×24 tiles.
  - One input belt, with iron plates on the left lane and copper on the right.
  - 7 assemblers for intermediates (cable, circuits, gears, inserters, belts), mostly passing parts
    directly from machine to machine.
  - 12 pack assemblers into chests, with poles on the edges.
- **Supply:** the stored plans `iron_smelter` (11 drills, 18 furnaces, 5.5 plates/s) and
  `copper_smelter`, plus 2 more boilers and 4 more engines (7.2 MW).
- **Refused actions:** 11: walk_to no_path 3, build_plan no_item 3, build_plan out_of_reach 2,
  build_plan cannot_place 1, mine_area unreachable 1, take no_item 1. No honesty complaints;
  isolation ok.
- **Pollution:** reach 253 tiles, evolution 0.051, no spawners in pollution, no attacks.

### Copy (`20261209T102802Z-run-327163-0`, from `autopilot-green-186300`)

Objective: "Place a second copy of your green science module and reach 2 per second." Caps: 2 h,
300 calls.

- **Result:** OBJECTIVE COMPLETE in 169 calls and 23 min wall time.
- **Objective check:** 1200 packs in 600 game s from 24 machines = **2.00/s**. The judge agreed:
  2.0/s.
- **What Claude did:**
  - Copied its module with `plan_transform` (dx 31), whose check was ok.
  - Built a new iron smelter for the copy (12 drills, 18 furnaces).
  - Added 3 copper drills and 5 furnaces, with a splitter sharing copper between the modules.
  - Added a 5th boiler and 2 engines.
- **Temporary hand work:** Claude fuelled the old burner drills by hand for building materials.
  Nothing that makes packs depends on that.
- **Judges, re-run with `--judge-only` on the end save after fixing them (2033773):**
  - The tiled check passed by `plan_transform`.
  - **Blueprint copy check:** the module was pasted to a free spot (dy 34), then fed and powered
    the way the original is fed. The paste alone made **0.983/s** against a design rate of 1.0/s.
    The module is copyable.
  - **Sustained window, 20 game min later: 1.33/s.** 8 of 24 machines were short of ingredients,
    and in the paste's window the original module made only 0.54/s. Claude had flagged the
    cause itself: extending the old smelter's belt lets iron ore flow on to the new smelter, so
    module A's last furnaces starve. **Finding:** the supply Claude built did not hold 2/s. The
    10-minute check right after the claim doesn't catch that.
- **Player-client copy check: deferred.** It would mean loading a 424242 test save in the player's
  game. The fed-paste check above already shows the module copies and produces. Checkpoint D
  builds modules in the player's own game, and the client paste check is done there.
