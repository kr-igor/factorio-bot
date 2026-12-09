# Green Science Implementation Plan

> **For agentic workers:** Execute task by task, one fresh subagent per task, sequentially (never in parallel in one tree); each task commits before the next is dispatched. The controller verifies (git log, normal suite, in-game suite) and reports after each task.

**Goal:** From a fresh fixed-seed map, Claude automates **green science (logistic science packs) at 10 per second**, with the research that needs, under a regular player's rules, built from **tileable modules Claude designs itself** — and the player can copy and paste a module to double its output.

**Spec:** `docs/superpowers/specs/2026-12-08-claude-autopilot-design.md` ("Planning tools", "The ultimate test" with the player's rules *Scalable* and *No templates*, the milestone order of ad41b36, the honesty rule, "Timeline and score", "Runs cut short").
**Builds on:** `docs/superpowers/plans/2026-12-08-hand-play.md` (done), `docs/superpowers/specs/2026-12-08-hand-play-results.md`, `docs/checklists/hand-play.md`.

## The player's rules (every task, every reviewer)

> - **Pipes go underground** wherever possible: pipe-to-ground pairs at the prototype's max distance (10 on 2.1.25); plain pipe only where a pair can't go. The router, the validator and `build_plan` all hold to it.
> - **Nothing placed or crafted that the character didn't make or carry.** Every building and item comes from the character's own mining, smelting, hand-crafting or its own machines' output. No test set-up path (`dev_give`, `dev_insert`, `dev_research`, ...) is ever used in a run Claude plays; set-up helpers are for tests only.
> - **The honesty audit marker on every world-changing line** (`-- audit: <key>`, `mod/claude-autopilot/scripts/honesty.lua`'s audit list, checked by `tests_lua/test_honesty_suite.py`). New world-changing calls get a new audit item or an existing one; read-only code is item R.
> - **Claude sees only what its map shows** (2026-12-08): every observation that reveals world content beyond the force's own buildings (scan, tiles, entity, pollution, spawners, events) keeps only what stands in chunks the run's force has charted, and counts the rest only as uncharted chunks, never their contents; the force's own buildings are always visible. One rule in the honesty module (`honesty.sight` / `visible` / `charted_area`, audit item R); new observations use it. The test server charts nothing by itself: in-game tests and e2e set-up chart with `dev_chart` (set-up only).
> - **Scalable** (player, 2026-12-08): the player can copy and paste a cluster of buildings and double the production. Modules with fixed input/output edges, poles on the edges, trunk belts sized for the copies (or the limit stated), blueprint-friendly (electric machines; burners fed fuel by inserters from a belt; nothing hand-inserted).
> - **No templates** (player, 2026-12-08): Claude gets tools, calculators and algorithms but makes the design decisions. No layout generator that returns a finished block, no coordinates or placement recipes in the prompt or tool descriptions, no blueprint strings or template libraries. A search may only repair/optimise a layout Claude proposed or answer a question Claude asked. Test fixtures written by test authors are not shown to Claude. **Claude's own templates are fine, scoped to the game** (player, 2026-12-08: "claude can create its own templates, but never accept them from outside. they are always scoped to the gaming session"): Claude may store and reuse its own designs (stored plans, notes) within one game, meaning its fresh map and the checkpoint saves continuing it. Nothing is preloaded from other games, the repo or the people running it.
> - **Subagents never touch the player's client**: not RCON 27015, not `~/Library/Application Support/factorio`, no mouse, keyboard or screenshots. Only the controller runs player-client checks (`ingame/desktop.py`), and asks the player before quitting or relaunching their game. Subagents use the test server (`ingame/harness.py`, RCON 27016) and stop it when done; processes are stopped by PID only, never by name.
> - **Real Claude runs use the player's plan**: only in the tasks that say so, within the stated caps, never more runs than stated.

## Global Constraints

Everything in the previous plans' Global Constraints still holds (2.1 APIs, `storage`, RCON-only commands, `why` on every action, the mod pauses on every command end, Lua 5.2 via `lupa.lua52`, the honesty module as the one audit point, devtools-only test hooks). In addition:

- **The mod builds, the companion plans.** Planning tools are pure Python in `companion/src/autopilot/planning/`, with no RCON inside them: they take a `GameData` (prototype facts) and plain dicts (a plan, a tile/entity snapshot from `ap_tiles`). The MCP layer fetches what they need and passes it in. Every planning function has unit tests on hand-written cases plus the measured-number cases of Task 1.
- **A plan** is the format `build_plan` already takes: `{"entities": [{name, x, y, direction?, recipe?}], "lines": [...]}`, with `recipe` new (set by `configure` after building, Task 10). Planning tools take and return this format, never anything else.
- **Results stay small.** Every new observation keeps under ~8 KB of JSON (as `scan`), with caps and counts of what was cut. Long runs live or die by context.
- **Measured numbers only.** Any number a tool, test or the prompt relies on comes from Task 1's measurements or `GameData`, never from memory or a wiki.
- **Test maps:** test server seed 424242, player client seed 98765 (`ingame/seeds.md`), starting area 300%. The client's clean start is the save `autopilot-clean-98765`.

## Review Focus

- **No templates:** grep the diff for coordinates and placement recipes reaching Claude (prompt, tool descriptions, tool results that "suggest" a layout). A tool that returns entities may return only what Claude asked for (a route between Claude's points, Claude's plan transformed or tiled).
- **Honesty:** new actions are compositions of existing audited steps (walk, mine, place, pickup) or carry their own audit item; nothing completes faster than a player could.
- **Purity and determinism of planning code:** same input, same output; no RCON, no clock, no randomness without a seed.
- **Conservation and partial work reported** (as in the hand-play plan) for `mine_area`, `pickup_many`, resumed `build_plan`.
- **Long-run safety:** caps checked on every call; a crash or limit leaves the game paused and the run resumable; saves never overwrite the player's own saves (names prefixed `autopilot-`).

---

## Measured on 2.1.25 + Space Age (test server, 2026-12-08, prototypes read with `/sc` over RCON 27016)

Recipes (time at speed 1): logistic-science-pack 6 s, 1 inserter + 1 transport-belt → 1; automation-science-pack 5 s, copper + gear; inserter 0.5 s, plate + gear + circuit; transport-belt 0.5 s, plate + gear → 2; gear 0.5 s, 2 plates; circuit 0.5 s, plate + 3 cable; cable 0.5 s, copper → 2; iron/copper plate 3.2 s; steel 16 s, 5 iron; assembling-machine-1 9 plates + 5 gears + 3 circuits; -2 adds 2 steel + 5 gears + 3 circuits + an AM1; electric-mining-drill 10 plates + 5 gears + 3 circuits (2 s); lab 10 gears + 10 circuits + 4 belts; boiler stone furnace + 4 pipes; steam engine 10 plates + 8 gears + 5 pipes; offshore pump 2 gears + 3 pipes; pipe-to-ground 5 plates + 10 pipes → 2; underground belt 10 plates + 5 belts → 2; small pole wood + 2 cable → 2.

Machines: AM1 speed 0.5, 75 kW; AM2 0.75, 150 kW, 2 module slots; electric drill 0.5/s (ore mining time 1), 3x3 mining 5x5, 90 kW; burner drill 0.25/s; stone furnace speed 1, steel furnace 2 (both 90 kW burner); lab speed 1, 60 kW; boiler 1.8 MW (2 engines), steam engine 0.9 MW at 30 steam/s, offshore pump 1200 water/s (20 boilers). Inserter rotation (rev/tick): burner 0.013, inserter 0.014, long 0.02, fast 0.04 (in-world throughput below). Belt 15 items/s (yellow); underground belt max distance 5; pipe-to-ground 10. Small pole wire 7.5 / supply 2.5; medium 9 / 3.5. Pollution/min: electric drill 10, burner drill 12, boiler 30, stone furnace 2, steel furnace 4, AM1 4, AM2 3. Character: 80 main slots, build and reach 10, running speed 0.15. Stack sizes: plates/gears/belts 100, circuits/cable/packs 200, inserters/drills/assemblers/furnaces/poles 50, steam engine 10, coal/ore/stone 50.

In the world (Task 1, test server, devtools rigs `dev_measure_*` on their own force, 120 game seconds each unless said; `companion/tests_ingame/test_ingame_facts.py`):
- **Inserters, items/s** (hand size 1, no research), chest→chest / moving full belt→chest / backed-up belt→chest / chest→assembling machine 2 (transport-belt, two ingredients): burner **0.79 / 0.86 / 0.86 / 0.79**; inserter **0.86 / 0.93 / 0.91 / 0.86**; long-handed **1.25 / 1.20 / 1.20 / 1.25**; fast **2.50 / 2.81 / 2.73 / 2.50**. Into an assembler is the same as into a chest; from a belt the short ones are a little faster (they chase items), the long one a little slower.
- **Belt:** a fully compressed yellow belt carries **15.0 items/s, 7.5 per lane** (loader-fed; a belt fed with `insert_at_back` every tick only reached ~12).
- **Electric mining drill: 0.50 ore/s** into a chest, onto a belt, or into a stone furnace (which then backs up: the furnace smelts only 0.3125/s).
- **Stone furnace: 0.3125 plates/s** (one per 192 ticks = 3.2 s) fed by an inserter from a backed-up belt with ore on one lane and coal on the other, emptied by an inserter; its first plate came ~15 s after the belt started.
- **Power:** 1 boiler + 2 steam engines under 10 assembling machines 2 (all working): **1.55 MW** (= 10 × (150 kW + 5 kW drain): the drain is on top of the 150 kW while working) and **0.389 coal/s** (= 1.55 MW / 4 MJ: boiler and engines lose nothing). The first minute burns more (~0.45 coal/s) while the boiler's and engines' steam buffers fill.
- **Lab:** one automation unit takes **10.0 s** (lab speed 1, research_unit_energy 600 ticks).
- **Underground:** an underground belt pair connects at entrance-to-exit distance 1-5, so **at most 4 tiles between** the pair; pipe-to-ground at distance 1-10, **at most 9 tiles between**.
- **Underground belts' ends** (Task 9, `dev_measure_underground_ends`, create_entity): `direction` is **the way items travel for both the input and the output** (an input and an output both facing east, the output east of it, pair); built **output first they pair too** (with a type the order doesn't matter); **without a type create_entity makes an input** every time; `rotate()` flips an input facing east into an output facing west; an input pairs with the first underground belt *of its name* ahead within reach only if that is an output facing the same way (another input, or an output facing back, in between leaves it unpaired; a fast underground belt in between doesn't count). build_from_cursor has no type, so build_plan builds every underground belt with one through place's fallback (create_entity{type}); the player path's own choice of end could not be measured on the test server (no player).
- **Stored plan built in chunks** (Task 10, `test_ingame_build_plan.py`, server-only, no player: every entity by place's fallback): a 120-entity plan (10 assembling machines with a recipe, a 30-tile belt line, 80 chests on a 32 x 12 area) stored with `plan_save`, built by `build_plan {plan_name}` with items given in three parts: call 1 built 40 (the line whole + 10 chests) in **251 ticks, 30.9 tiles walked**; call 2 was taken back (`dev_press_input`) after 11 of its 40 (26 ticks); a new session (run ended, taken over again, a new server object, the same lineage id from `ap_setup`) built the other 69 in **852 ticks, 116 tiles walked, 6 yields** at a 2 s real-time cap (continue_command), 10 recipes set by configure's path in the tick each machine was placed. End state equals the plan (10 / 30 / 80, every machine on its recipe, belts east), inventory empty: nothing placed twice. The mod's `skip_built` sent the same 5-entry plan again: 4 skipped, the missing recipe set, no walking, 1 tick.
- Prototype snapshot: `companion/tests/data/game-2.1.25.json` (341 recipes not hidden, 302 items, 124 placeable entities + the character, 277 technologies; written by `ingame/snapshot_gamedata.py` from `ap_dump`), asserted against every number above by `companion/tests/test_gamedata_snapshot.py`. Also there: burner mining drill 150 kW, lab stack size 10, AM1 drain 2.5 kW, character mining speed 0.5.

Technologies: triggers — steam-power (craft 50 iron plates → pipe, pipe-to-ground, offshore pump, boiler, steam engine), electronics (craft 10 copper plates → cable, circuit, lab, inserter, small pole), automation-science-pack (craft a lab). Red: automation 10×10 s (AM1, long inserter), electric-mining-drill 25×10 s, logistics 20×15 s (underground belt, splitter), steel-processing 50×5 s, logistic-science-pack 75×5 s, fast-inserter 30×15 s. Red+green: automation-2 40×15 s (AM2), advanced-material-processing 75×30 s (steel furnace), logistics-2 200×30 s. **Construction robotics needs chemical science**: not on the way. Through automation-2 with electric-mining-drill, logistics and fast-inserter on the way: 250 red + 40 green, 2325 lab-seconds; automation-2's own prerequisites alone (automation, steel-processing, logistic-science-pack) are 175 red + 40 green, 1325 lab-seconds.

10/s green with AM2: 80 + 7 inserter + 4 belt + 10 gear + 7 circuit + 10 cable = 118 assemblers (~17.7 MW); 55 iron + 15 copper plates/s; 176 + 48 stone furnaces; 110 + 30 drills + ~27 on coal; ~33-35 MW → ~38 engines, ~19 boilers; ~13.6 coal/s; ~3000 pollution/min. Hand-crafting one AM2 from plates ≈ 13.5 s, an electric drill ≈ 8.3 s: ~1.5-2 game hours to hand-craft the whole factory, so a building "mall" is Claude's likely (but its own) choice.

**Map limit found:** the starting patches can't feed 10/s for long. Seed 424242: iron 731 tiles / 395k (≈70 drills, ≈35 ore/s; 2 h at 55/s), copper 404 / 227k, coal 314 / 349k; next iron at ~300 tiles (≈4.9M), next copper ~390-400 tiles, those outposts ~300 tiles from spawners. Seed 98765: iron 909 / 516k, copper 308 / 223k, coal 353 / 316k; next iron ~309 tiles (648k), next copper ~176 tiles (163k). Spawners: 471 (424242) / 448 (98765) tiles from spawn. Map settings: pollution on (diffusion 0.02), expansion on (every 10-60 min), evolution time 4e-6, pollution 9e-7.

---

## File Structure (new and changed)

```
mod/claude-autopilot/scripts/
  observe.lua                + area_status, power, pollution, tiles, finished counts, prototype dump
  events.lua                 + attacked (throttled), power shortage, pollution reaching spawners
  actions/mine_area.lua      clear trees/rocks in a rectangle: walk + mine steps
  actions/pickup_many.lua    pick up a list of buildings: walk + pickup steps
  actions/build_plan.lua     + recipes set after placing, skip entries already built
  checkpoint.lua             game.server_save under an `autopilot-` name
mod/autopilot-devtools/control.lua
                             + dev_measure_* (Task 1), dev_science_check, dev_pollution_report,
                               dev_revive_ghosts (test-only)
companion/src/autopilot/
  planning/__init__.py
  planning/gamedata.py       GameData: prototypes from ap_dump, cached per run
  planning/rates.py          ratio calculator
  planning/geometry.py       footprints, pickup/drop tiles, pole coverage, transform, tile, footprint
  planning/validate.py       static checks of a plan, tile-twice check
  planning/flow.py           rate estimate of a plan
  planning/route.py          belt / pipe router
  planning/plans.py          plan store, bill of materials, chunking for build_plan
  tools.py                   + new game and planning tools
  prompts/system.md          de-templated (Task 2), mid game (Task 12)
  runs.py / daemon.py / config.py / launcher.py   caps, checkpoints, resume (Task 11)
companion/tests/data/game-2.1.25.json   prototype snapshot (Task 1)
companion/tests/test_planning_*.py, test_prompt_no_templates.py, test_long_run.py
ingame/e2e.py                + scenarios red, green, copy, green10; caps per scenario
docs/checklists/green-science.md       player-client checks (controller only)
docs/superpowers/specs/2026-12-08-green-science-results.md
```

## Protocol additions

| Kind / command | Args | Ends with / reply |
|---|---|---|
| `ap_dump` (command) | `{what: "prototypes", part?}` | the player-relevant fields of every recipe, item, entity (placeable) and technology, chunked by `part` under the RCON size limit; read-only |
| `ap_area_status` (command) | `{x1, y1, x2, y2}` | machines by name × status counts; problem list (capped 30): unit_number, position, status, `lacks` (ingredients missing from the input), `full` (output); inserters waiting (count); belts as runs with `backed_up` / `empty` / item counts per lane |
| `ap_power` (command) | `{unit_number?}` (a pole; default: every network with a pole of the character's force) | per network: production and demand (W, now and 1-min mean), satisfaction, by entity name, accumulators; poles count |
| `ap_pollution` (command) | `{radius?}` | total on the surface, polluted chunk extent (farthest chunk from spawn), spawners inside polluted chunks (count, nearest), attacks since run start |
| `ap_tiles` (command) | `{x1, y1, x2, y2}` (≤ 64×64) | water and other non-buildable tiles as rectangles, resource tiles per name as rectangles with amounts, entities (name, position, direction, force), cliffs; the validator's and router's world |
| `ap_finished` (command) | `{recipe}` | per machine with that recipe: unit_number, `products_finished`, status; sum; tick (the objective check samples it twice) |
| `ap_save` (command) | `{name}` (`autopilot-` prefix enforced) | `game.server_save(name)`; refuses on a single-player game |
| `mine_area` | `x1, y1, x2, y2`, `kinds` (`trees`, `rocks`) | finished / blocked / yielded; `mined` counts, `gained`, `remaining`, `walked` |
| `pickup_many` | `unit_numbers` | finished / blocked with first failure; `picked`, `gained`, `remaining` |
| `build_plan` (changed) | + `recipe` per entity; `skip_built: true` (default) | + `skipped` (already in the world as planned), `recipes_set` |
| `wait` (changed) | + `until: {power_satisfied: true}`, `{research_done}` exists | as before |

Game events added to every result: `attacked` (building or character, throttled to one per entity per 10 s), `power_low` (satisfaction < 100% for 5 s), `pollution_at_spawner` (first time a spawner's chunk is polluted).

---

### Task 1: Game facts, in-world throughputs, prototype snapshot

The prototype numbers above are measured; this task measures what prototypes don't tell, and freezes the facts for the Python tests.

**Files:** modify `mod/claude-autopilot/scripts/observe.lua` (+ `ap_dump`), `control.lua`; modify `mod/autopilot-devtools/control.lua` (+ `dev_measure_inserter`, `dev_measure_drill`, `dev_measure_power`); create `companion/tests/data/game-2.1.25.json`, `companion/tests/test_gamedata_snapshot.py`; modify the spec's "Measured" paragraph; tests in `tests_lua/test_observe.py`, `companion/tests_ingame/test_ingame_facts.py`.

**Steps:**
1. `ap_dump {what: "prototypes"}`: recipes (ingredients, products, energy, categories, enabled for force), items (stack size, place_result, fuel value), placeable entities (size, collision box, crafting speed/categories, mining speed/area/drop offset, inserter pickup/drop offsets and rotation/extension speeds, belt speed, underground distance, pole wire reach/supply distance, energy usage/drain/source, emissions per minute, fluid boxes with connection positions per direction, burner fuel categories), technologies (prerequisites, trigger or unit cost, effects). Chunked under the RCON reply size; read-only (item R). Lua test on the fake world; in-game test that every recipe in the Measured section appears with those numbers.
2. Snapshot it to `companion/tests/data/game-2.1.25.json` (a script in `ingame/`, run once; the file is committed). `test_gamedata_snapshot.py` asserts the Measured numbers above against it, so a game update fails loudly.
3. In-world measurements on the test server (devtools, set-up items allowed here; this is measurement, not a run), each over ≥ 60 s of game time: items/s moved by burner / inserter / long / fast inserter chest→chest, belt→chest, chest→AM2 for a 2-ingredient recipe; an electric drill's output onto a belt and into a furnace; stone furnace plates/s with inserters from a mixed ore/coal belt; one boiler + 2 engines under a load of 10 AM2 (actual MW, coal/s); a fully compressed belt's items/s per lane; a lab's time for one automation unit; underground belt gap (4 tiles between a pair at distance 5?).
4. Write the results into the spec's "Measured" paragraph (replace "Task 1" pointers with the numbers), and into this plan's Measured section.

**Done when:** `ap_dump` committed with tests; the snapshot committed and asserted; inserter, belt, drill, furnace, power and lab numbers recorded in the spec.

---

### Task 2: No templates in the prompt; lookups that replace them

The current prompt gives the burner block as a placement recipe ("drill (x, y) facing north feeds a furnace at (x, y - 2) ..."). Replace every placement recipe with facts Claude can look up, and add a check so templates don't creep back.

**Files:** modify `companion/src/autopilot/prompts/system.md`, `tools.py` (descriptions), `mod/claude-autopilot/scripts/observe.lua` (`data` entity: `drop_offset` / `pickup_offset` per direction, documented as "relative to the entity's centre"); create `companion/tests/test_prompt_no_templates.py`.

**Steps:**
1. Remove from `system.md`: the burner-iron block paragraph (coordinates and offsets), "one drill per furnace", "two drills at (x, y) and (x + 2, y)". Keep facts: what a burner drill mines per second, a furnace smelts per second, that a drill drops into the tile it faces, that `data` gives `drop_offset`, `pickup_offset`, sizes and reach. Keep general advice (automate early, check rates).
2. `data` for drills and inserters returns offsets for all four directions (`drop_offset: {north: {x,y}, east: ..., ...}`), so Claude needs no rotation arithmetic.
3. `test_prompt_no_templates.py` scans `system.md`, every tool description and `INSTRUCTIONS`: fails on coordinate pairs (`\(\s*-?\d+(\.\d+)?\s*,\s*-?\d+`), relative placements (`[xy]\s*[+-]\s*\d`), blueprint strings (`0eN`), and words from a short list (`template`, `layout:`, `blueprint string`). An allowlist in the test names each permitted exception with its reason (e.g. a `walk_to` example `x, y` with no numbers). Brittleness kept low: patterns, not prose judgement; anything else is the reviewer's job (Review Focus).
4. Fake-Claude burner-iron e2e still passes (it uses no prompt text). **One real-Claude run** of the burner-iron scenario on the test server (`e2e.py iron`, cap 20 min wall / 80 calls) to confirm Claude still builds the block from looked-up facts; record calls, whether it used `data`, result.

**Done when:** prompt and descriptions pass the check; the real run's result recorded in `docs/superpowers/specs/2026-12-08-hand-play-results.md` (a row "after de-templating").

---

### Task 3: Observation at scale

**Files:** modify `observe.lua`, `events.lua`, `control.lua`, `tools.py`; tests `tests_lua/test_observe.py`, `test_events.py`, `companion/tests/test_tools.py`, `companion/tests_ingame/test_ingame_observe_scale.py`.

- `ap_area_status` (protocol table). `lacks` = recipe ingredients × 2 crafts minus the input inventory; belts grouped into runs (following `belt_neighbours`), a run `backed_up` when both lanes are at ≥ 90% of max density for its length, `empty` when 0.
- `ap_power` from `entity.electric_network_statistics` (input/output flow over 1 min) and the network's satisfaction (`electric_network_id`, pole `get_electric_network_statistics`; measure which works on 2.1.25 first, write it in the code comment).
- `ap_pollution` from `surface.get_pollution(chunk)` over generated chunks within `radius` (default 512), spawners from `find_entities_filtered{type = "unit-spawner"}` within polluted chunks; attacks counted from `on_entity_damaged` with an enemy-force cause (events.lua).
- `ap_tiles` for the planning tools (protocol table), rectangles merged per row then per column.
- `ap_finished {recipe}`.
- Events: `attacked`, `power_low`, `pollution_at_spawner` (throttled, deduplicated).
- MCP tools: `area_status`, `power`, `pollution`, `finished` (observations, no `why`), FakeGame support. `ap_tiles` is not a tool Claude calls; the planning tools fetch it.
- All read-only: covered by audit item R (extend its text); `events.lua`'s new handlers by item 12.

Real-game tests: an assembler without gears shows `lacks: iron-gear-wheel`; a belt into a full chest shows `backed_up`; a boiler + engine + 3 AM1 shows production ≈ demand, `power_low` when the boiler runs out of coal; `ap_pollution` > 0 near a burning furnace after 600 ticks; `ap_tiles` on a lake shore.

---

### Task 4: Hand actions at scale

**Files:** create `actions/mine_area.lua`, `actions/pickup_many.lua`, `scripts/checkpoint.lua`; modify `honesty.lua` (audit items 16-18), `control.lua`, `tools.py`; tests `tests_lua/test_mine_area.py`, `test_pickup_many.py`, `test_honesty_suite.py` (new cheats), in-game tests.

- `mine_area`: trees and/or rocks inside the rectangle, nearest first; for each, walk.lua steps to within `resource_reach`, then mine.lua's steps (real mining time). Writes nothing itself (audit item 16, like 13/14). Stops on `inventory_full`, `damaged`, `take_back`; yields at the real-time cap and continues.
- `pickup_many`: the same around pickup.lua (item 17); contents to the inventory as `pickup`.
- Upgrades: `place` of AM2 over AM1 and of an inserter over a burner inserter use the existing fast-replace path; tests that the old building returns to the inventory, the recipe stays, contents return or stay as the game does.
- Labs, boilers, furnaces fed by `insert` (packs into labs, coal into boilers): tests only, no new code expected.
- `checkpoint.lua`: `ap_save {name}` → `game.server_save(name)`; refuses names without the `autopilot-` prefix and on single-player (`game.is_multiplayer()` false). Audit item 18 ("saves the game; changes nothing in the world"). Measure on the test server that it saves without unpausing or ticking.
- Honesty suite additions: mine_area out of reach of anything (walks; never mines from afar: track positions with `dev_track`); mine_area faster than mining time; pickup_many of another force's building; `ap_save` typed in chat (`rcon_only`), with a non-prefixed name (refused).

---

### Task 5: GameData and the ratio calculator

**Files:** create `planning/__init__.py`, `planning/gamedata.py`, `planning/rates.py`; modify `tools.py` (fetch `ap_dump` once per run, cache in the run dir as `gamedata.json`); tests `companion/tests/test_planning_gamedata.py`, `test_planning_rates.py`.

- `GameData.from_dump(d)` / `.load(path)`: recipes, entities, items, technologies as frozen dataclasses; helpers `recipe_for(item)`, `crafting_machines(category)`.
- `rates.calculate(gd, targets: dict[item, per_s], machines: dict[category, entity], smelter, drill, belt, inserter) -> RateResult`: per recipe machine count (exact and ceil), per item flow, raw ore/s, plates/s, belts needed per item (with lane note), inserters needed per machine (input and output, using Task 1's measured inserter throughputs), power (W at full load, with drain), pollution/min, fuel/s for burners and boilers, steam engines/boilers/pumps for that power. Unknown or locked recipes listed, not guessed.
- `rates.research(gd, from_researched, to_techs) -> {order, packs: {red, green}, lab_seconds}`.
- MCP tools `calc_rates` and `calc_research` (observations, no `why`), timeline-logged.
- Tests: green 10/s with AM2 → 80/7/4/10/7/10, 55 iron/s, 15 copper/s, 110 + 30 drills; red 1/s with AM1 → 10 science + 1 gear assembler; power for 118 AM2 + 167 drills within 5% of the measured per-machine numbers; research to automation-2 = 250 red + 40 green; a cycle-free check on every recipe in the snapshot.

---

### Task 6: Geometry helpers and tiling

**Files:** create `planning/geometry.py`; modify `tools.py`; tests `companion/tests/test_planning_geometry.py`.

Answers questions and transforms Claude's own plans; never proposes a layout.
- `footprint(gd, entity) -> tiles` (by direction, for non-square entities), `bbox(plan)`, `area(plan)`.
- `where(gd, name, x, y, direction) -> {tiles, drop_tile?, pickup_tile?, mining_area?, supply_area?, wire_reach?, fluid_connections?}` — "where does this inserter drop", "which tiles does this drill mine", "what does this pole cover".
- `transform(plan, dx, dy, rotate=0|90|180|270, mirror=False)` (belt and inserter directions, fluid box orientation rotated; underground belt in/out kept).
- `tile(plan, k, dx, dy) -> plan` (K copies), `tiles_cleanly(gd, plan, dx, dy) -> report` (two copies: overlaps, and which belts / poles / pipes meet the neighbour's at the seam).
- MCP tools: `where`, `plan_transform`, `plan_tile` (returns the plan, or stores it, Task 10), `plan_footprint`.
- Tests: every 2.1.25 entity in the snapshot rotated four times returns to itself; an inserter facing north at (0.5, 0.5) picks from (0.5, -0.5) and drops at (0.5, 1.5) (per the measured offsets, rounded to tiles); a 3x5 steam engine's footprint by direction; tile(k=3) has 3× the entities and no overlaps when dx ≥ width.

---

### Task 7: Validator

**Files:** create `planning/validate.py`; modify `tools.py` (fetches `ap_tiles` for the plan's bbox + margin); tests `companion/tests/test_planning_validate.py`, in-game `test_ingame_validate.py`.

`validate(gd, plan, world=None) -> {ok, errors[], warnings[], stats}`; each finding has a code, the entity index and position, and one sentence. Checks:
- collisions within the plan and with `world` entities; water / cliffs; drills wholly on the right ore (mining area overlapping ore, warn on < 50% ore);
- inserters: pickup and drop tiles hold something that gives / takes (machine, belt, chest, another entity in the plan or the world), warn on an inserter between two belts;
- belts: graph from directions; dead ends that aren't marked outputs, loops, side-loads; underground belt pairs (direction, in/out, ≤ max distance, nothing of the same tier between); splitters;
- pipes: connections from fluid boxes; pipe-to-ground pairs ≤ 10; **surface pipe runs longer than 2 flagged as a rule breach** (the player's rule) unless the validator finds no pair fits (then a warning with the reason);
- power: every electric entity inside a pole's supply area; poles wire-connected to each other and, if `world` has a network, to it;
- blueprint-friendly: every burner entity (furnace, boiler, burner drill/inserter) has an inserter that can feed it fuel from a belt carrying fuel (lane facts from flow, Task 8, when given; else a warning "fuel source unknown");
- `validate_tiling(gd, plan, dx, dy)`: two copies valid, plus seam joins: each trunk belt that leaves copy 1 on the shared edge enters copy 2 aligned; poles on the edges within wire reach of the neighbour's.
- MCP tools `plan_check {plan | plan_name, tiled?: {dx, dy}}`.
- Tests: one fixture per error code (hand-written, small); a valid module fixture written by the test author, tiled twice → ok; moved by one tile → seam errors. In-game: plan_check says ok, `build_plan` builds it, `ap_area_status` shows no `no_power` / disconnected belts.

---

### Task 8: Rate estimate of a plan

**Files:** create `planning/flow.py`; modify `validate.py` (uses it for fuel lanes), `tools.py`; tests `companion/tests/test_planning_flow.py`, in-game `test_ingame_flow.py`.

`estimate(gd, plan, inputs: {entity_index or edge tile: {item: per_s, lane?}}) -> {outputs, machines: [{index, recipe, utilisation, limited_by}], belts: [{run, lane, load}], bottlenecks}`: a steady-state flow over the plan's graph (belt lanes with 7.5/s each, inserters capped at Task 1's measured throughput for their source/target kind, machines at recipe rate × speed, burners fed when a fuel lane reaches them), solved by fixed-point iteration with a cap; no tick simulation. `estimate_tiled(plan, k, dx, dy, inputs)` — K copies drawing from shared trunks: where a trunk runs out.
- MCP tool `plan_rates`.
- Tests: a 1-assembler gear plan fed 3 plates/s through one basic inserter is inserter-limited (measured number); two lanes of a belt counted separately; K copies on one 15/s trunk: copy k starved when k × draw > 15.
- In-game: a test-author module built twice with `build_plan` + offset (set-up items allowed: this is a test, not a run), fed from chests by inserters; `ap_finished` over 5 game minutes ≈ the estimate (±15%) for one copy, and ≈ 2× for two (the "production roughly doubles" world test).

---

### Task 9: Router

**Files:** create `planning/route.py`; modify `tools.py`; tests `companion/tests/test_planning_route.py`, in-game `test_ingame_route.py`.

`route(gd, kind: "belt" | "pipe", start: {x, y, direction}, goal: {x, y, direction}, world, avoid: plan?, tier="transport-belt") -> plan | {error}`: A* on the tile grid; state (tile, heading); moves: one belt/pipe tile, or an underground pair spanning up to the max distance (belt 5, pipe 10) over anything; costs: one per entity placed, + a small turn cost, so pipes are pairs wherever a pair fits (the player's rule) and belts go underground only where they must or it's shorter; never crosses entities, water, cliffs, ore under planned drills. Points are Claude's; the router never picks them. Returns entities in `build_plan` order and the item bill.
- MCP tool `route`.
- Tests: straight pipe of 25 tiles → 3 pairs (+ a short surface piece only if needed, and why); a pipe around a wall; a belt crossing another belt → underground pair; a gap of 6 under a building with max distance 5 → no route across, route around; no path → error naming the blocking cells. In-game: route water from an offshore pump to a boiler 30 tiles away, built with `build_plan`, the boiler fills.

---

### Task 10: Plan store, bill of materials, resumable build_plan

Hundreds of entities can't be passed through Claude's context on every call, and the character carries 80 slots.

**Files:** create `planning/plans.py`; modify `actions/build_plan.lua` (+ `recipe`, `skip_built`), `tools.py`; tests `companion/tests/test_planning_plans.py`, `tests_lua/test_build_plan.py`, in-game `test_ingame_build_plan.py`.

**Scope (player's rule):** the plan store is keyed by the game's lineage id, which is created with the fresh map, recorded in setup, and carried by that game's checkpoint saves. A new fresh-map game starts with an empty store, and nothing is ever preloaded. Test: two lineages never see each other's plans.

- Plan store in the run dir (`plans/<name>.json`): `plan_save {name, plan}` (validated by Task 7; stored with the result), `plan_show {name, summary_only}`, `plan_list`, `plan_delete`. Planning tools accept `plan_name` wherever they take `plan`, and can `save_as`.
- `plan_bill {name, have?: true}`: items per name for the whole plan and for what's not built yet; against the character's inventory: short, slots needed; the raw plates/ore behind the short items; hand-craft seconds at crafting speed 1 (recipes from GameData).
- `build_plan {plan_name}`: the companion sends the next chunk (≤ 300 entries, the mod's cap) of not-yet-built entries that the character holds items for, nearest the character first; the mod's `skip_built` skips entries already present exactly as planned (name, position, direction) and reports them `skipped`; `recipe` entries are set after placing through configure's path (audit item 9, within reach as now). Reports progress against the whole plan (`built`, `left`, `next_missing`). Resuming after a crash, a cap or a new session is just calling it again.
- The mod's cap stays at 300 per command; the companion's chunking is tested with a 700-entity plan on FakeGame.
- In-game: a 120-entity plan built in three `build_plan` calls with items given in three parts (test set-up), interrupted once by `dev_press_input`; the end state equals the plan; nothing placed twice.

---

### Task 11: Long runs: caps, checkpoints, saves, resume

**Files:** modify `companion/src/autopilot/config.py`, `runs.py`, `daemon.py`, `launcher.py`, `tools.py`, `timeline.py`; create `companion/tests/test_long_run.py`; modify `ingame/e2e.py`.

**Isolation (player's rule):**
- Notes and stored plans carry over only within a game's lineage.
- Every run checks Claude Code's `init` event: no skills, plugins, slash commands, CLAUDE.md or memory, and only `mcp__factorio__*` tools.
- If any of those are present, the run refuses to start, and the reason is recorded.
- Why the check is needed: the shared claude-config dir holds synced account skills and plugins, so they have to be proven absent.

- **Run caps** in `Settings` (env + per run in `setup.json`): `max_wall_s`, `max_tool_calls`, `max_game_ticks`, all off by default; checked by the companion before each call. At a cap: the call returns `status: "cap_reached"` with which cap, the companion records `run_end` reason `capped`, saves the game (below), leaves the run suspended and resumable with a raised cap (`python -m autopilot resume <run> --max-tool-calls N`).
- **Checkpoints:** the companion saves the game with `ap_save autopilot-<run>-<n>` every `checkpoint_game_min` (default 30 game minutes), on each `research_finished` event for a technology in the objective's path, and at run end; each save is a timeline entry (`checkpoint`, tick, name, notes snapshot). On the player's client this writes into the player's saves directory as `autopilot-...`; never overwriting a name that isn't the run's own.
- **Notes:** `notes_write` capped at 16 KB (error over it, telling Claude to condense); snapshot to the timeline every 50 calls and at checkpoints. A second notes file per run is not added: one notebook, kept current.
- **Context:** tool results capped (the ~8 KB rule) and the companion trims list fields with counts; the timeline records each result's size; a run summary line every 100 calls (calls, game time, tokens if the stream reports them). After Claude Code compacts its history it is told (system prompt, Task 12) to `notes_read` first; the companion records compaction events from the stream (`system`/`compact` events, if any) in the timeline.
- **Resume:** extend the existing suspended-run path: resume after `capped` as after a crash; the resume prompt says the cap and the checkpoint name. Test with fake_claude: a 1200-call scripted session crossing a cap, resumed, crossing a simulated crash, resumed; the timeline is one continuous run with two `run_resume` entries; nothing lost from notes or plans.
- **Game speed (test server only):** `dev_speed {speed}` in devtools, recorded in the run's setup; e2e scenarios may set it (e.g. 4) to cut wall time. It changes how fast game time passes for everything alike, not the rules. The client runs at 1× unless the player decides otherwise (open question).
- `e2e.py`: `--max-wall-s`, `--max-calls`, `--max-game-min` per scenario; `--resume <run>`; `--from-save <name>` (start the harness from a checkpoint save, `harness.py start --save`).

---

### Task 12: Mid-game system prompt and tool descriptions

**Files:** modify `prompts/system.md`, `tools.py` (descriptions, `INSTRUCTIONS`); tests `companion/tests/test_prompt_no_templates.py` (still passes), `test_tools.py` (every tool documented).

Facts and advice only (the no-templates rule); every number from GameData or Task 1:
- The tech path as facts: the three triggers, what they unlock, which technologies cost which packs, that labs need power and packs, that `calc_research` gives the order and pack counts.
- Power as facts: what a boiler, engine, offshore pump and pole do and their numbers; `power` and the `power_low` event.
- Scale: the ratio calculator before building; `plan_check` before `build_plan`; `plan_rates` to see a design's rate; `route` for belts and pipes between points it chose; `where` for "where does this drop"; `plan_bill` before walking off to build; `plan_tile` + `plan_check tiled` to make a second copy.
- **The scalability goal, stated as the player's rule:** build in self-contained modules with inputs and outputs on fixed edges, poles on the edges, trunks sized for the copies (or the limit written in notes), burners fuelled from a belt, nothing hand-fed; scale by placing another copy.
- Long run habits: the notebook is the memory (keep it under 16 KB: sites, modules and their plan names, what's next); after a context compaction or restart, `notes_read` first; `area_status` to find what's starved instead of opening buildings one by one; checkpoints happen by themselves.
- Hand-crafting vs machines as facts: hand-craft times of the big buildings; that assemblers can make buildings.
- The world: the starting patches' size limit is Claude's to discover (`scan` amounts, `calc_rates`); biters exist far out; pollution reach is visible with `pollution`; defence is not part of this objective, losses are recorded.
- Rate objectives are judged by the companion from the world over 10 game minutes: packs must have somewhere to go (labs or chests) or the machines stop.
- Review step: the reviewer reads the whole prompt for placement recipes the regex can't see.

---

### Task 13: Judges and scenarios

**Files:** modify `mod/autopilot-devtools/control.lua` (+ `dev_science_check`, `dev_pollution_report`, `dev_revive_ghosts`), `ingame/e2e.py`, `companion/src/autopilot/daemon.py` (objective check); tests `companion/tests/test_fake_claude_*.py`, `companion/tests_ingame/test_ingame_judges.py`.

- **Objective check in the companion** (spec: "Objective check"): for objectives with a rate (`<item> at <n>/s|min`), on `OBJECTIVE COMPLETE` the companion samples `ap_finished {recipe}` at the claim and after 10 game minutes (it runs the game with `wait`), and checks the sum of `products_finished` deltas ≥ rate × 600 s × 0.95. Hand-crafted packs don't count (they're not in `products_finished`). Fails → Claude is told the measured rate and the run continues.
- `dev_science_check {item, seconds}` (e2e judge on the test server): the same from the world plus production statistics, the number of assemblers on that recipe working, and whether they were placed by the run (tagged).
- `dev_pollution_report`: polluted chunks, the farthest, spawners reached, attacks and losses, evolution factor; e2e prints it in every summary.
- `dev_revive_ghosts {area}` (test-only, for the blueprint copy check: builds ghosts from devtools; never in a run).
- e2e scenarios with fake_claude first (scripted, no usage): `red` (objective "Automate red science (automation science packs) at 1 per second"), `green` (1/s, as one tileable module), `copy` (place a second copy of Claude's green module with `plan_tile` and reach 2/s), `green10` (10/s). Each: start from a fresh map or `--from-save`, caps, summary with calls, game time, checkpoints, pollution report, the judge's result.

---

### Task 14: Checkpoint A — red science at 1/s (real Claude, test server)

1. `e2e.py red` on a fresh 424242 map. Objective: **"Automate red science (automation science packs) at 1 per second, built as a module you can copy."** Caps: **4 h wall, 600 tool calls, 4 game hours**; game speed per the player's answer (default 1×). Up to two runs; fixes from the first (tools, prompt, bugs) go in before the second.
2. Record: calls, turns, wall and game time, items hand-crafted vs machine-made, planning tool use (which, how often, ignored or used), `blocked` reasons by count, honesty complaints (must be zero), checkpoints, the judge (`dev_science_check` 600 s), pollution report.
3. Results: `docs/superpowers/specs/2026-12-08-green-science-results.md` (table like the hand-play results). The end save is kept as `autopilot-red-<run>` for Checkpoint B.

### Task 15: Checkpoint B — green science at 1/s, one module, copied

1. `e2e.py green --from-save autopilot-red-<run>` (saves usage; the full chain from a fresh map is Checkpoint D). Objective: **"Automate green science (logistic science packs) at 1 per second as one copyable module, with the research it needs."** Caps: **6 h wall, 1000 calls, 6 game hours**. Up to two runs.
2. `e2e.py copy` from that end save: **"Place a second copy of your green science module and reach 2 per second."** Caps: 2 h wall, 300 calls. Judge: rate ≈ 2× (≥ 1.9/s), `plan_check tiled` was ok.
3. Player-client check (controller only, with the player's permission to load saves): load the end save of step 1 on the client (copied into the player's saves as `autopilot-green-module`), blueprint Claude's module by hand (real drag with the blueprint tool), paste it beside the original, build the ghosts with `dev_revive_ghosts` (devtools enabled for this check only; the check is about blueprint-friendliness, not a run), connect the trunk input; production of the copy over 10 game minutes ≈ the original's. Record in `docs/checklists/green-science.md`.

### Task 16: Checkpoint C and D — 10/s on the test server, then from the clean save on the player's client

1. **C:** `e2e.py green10 --from-save <B's end save>`. Objective: **"Automate green science at 10 per second, from copies of your modules."** Caps: **16 h wall, 3000 calls, 16 game hours** (resumable across Claude usage limits; each resume recorded). One run, a second only if the player agrees after reading the first.
2. **D (the ultimate test):** on the player's client, Multiplayer → Host saved game → `autopilot-clean-98765` (the controller does this with the player's permission; only base + Space Age + claude-autopilot, no devtools). Objective: **"From this fresh map, automate green science (logistic science packs) at 10 per second, with the research that needs, built from modules the player can copy."** The companion's own caps (Task 11): the player sets them (proposed: 24 h wall, 5000 calls); checkpoints every 30 game minutes into the player's saves as `autopilot-<run>-<n>`. Judged by the companion's objective check (`ap_finished` over 10 game minutes) and confirmed by the controller from the world (`production`, `area_status`, screenshots at each checkpoint). Biter attacks and losses recorded; a run lost to biters is a finding.
3. Results doc: all checkpoints, the score's raw numbers (footprint per unit rate, buildings, raw resources, calls, game time, deaths, losses), where Claude struggled, pollution reach over time, and what defence (the next milestone) must handle first.

**Gate:** the controller reports C and D and asks the player whether to move on to combat and defence.

---

## Open questions for the player

1. **Resources vs. map settings.** The starting iron patch holds ~70 electric drills (~35 ore/s) and ~2 hours at 55/s; 10/s needs an iron outpost ~300 tiles out (on both seeds), ~300 tiles from spawners. Keep default resource settings (Claude must find and belt in an outpost — a real part of the test) or raise resource size/richness for these runs?
2. **Game speed.** Wall time is at least game time (~8-16 game hours for 10/s, estimated). Allow `game.speed` 2-4× on the test server (recorded in the run's setup; same rules)? On the client?
3. **Plan usage and caps** for the real-Claude checkpoints (proposed above: A 4 h/600 calls, B 6 h/1000, copy 2 h/300, C 16 h/3000, D 24 h/5000). And whether B and C may start from the previous checkpoint's save (proposed) rather than a fresh map each time.
4. **Checkpoint saves in the player's saves folder** on the client (`autopilot-<run>-<n>`, every 30 game minutes): acceptable, or a different cadence?
5. **Blueprint copy check** uses `dev_revive_ghosts` (devtools) to build the pasted ghosts, since there are no robots yet: acceptable, or should the controller hand-build the ghosts?

## Decided while the player was away (controller, 2026-12-08; conservative, the player may change any)

1. **Resources:** default settings, unchanged; the map is what the player chose. If Claude needs
   an iron outpost ~300 tiles out, finding and connecting it is part of the test.
2. **Game speed:**
   - Test server: up to 4× is allowed. Only wall time changes; every action still takes its
     game ticks, and the speed is recorded in the run's setup.
   - Player's client: 1×, so the player's game is never changed. **Changed by the player
     (2026-12-09): "you can run my game at x4 too"**: Checkpoint D runs at 4×. The controller sets
     it with a controller-only RCON command in claude-autopilot, not one of Claude's tools and not
     a console `/c` (which marks the save as using commands).
3. **Caps and starting points:**
   - Caps as proposed: A 4 h / 600 calls, B 6 h / 1000, copy 2 h / 300, C 16 h / 3000, D 24 h / 5000.
   - At most two runs per checkpoint.
   - B and C start from the previous checkpoint's save on the test server.
   - D, the ultimate test, starts from the clean save `autopilot-clean-98765`.
4. **Client saves:**
   - Names start with `autopilot-`, one every 30 game minutes, never overwriting another save.
   - Test-server saves stay in the harness directory.
5. **Blueprint copy check:**
   - Test server: the full doubling check, with `dev_revive_ghosts` building the pasted
     ghosts (devtools is test-only; this checks the module, not Claude's play).
   - Player's client: devtools stays disabled. The controller blueprints Claude's module,
     pastes it, and checks that every ghost places without collision, that the copy's edges
     line up with the original's belts and poles, and that the blueprint needs no item a
     paste can't carry.

6. **The rate must hold (2026-12-09, after Checkpoint B):** the copy run passed its 10-minute
   check at 2.0/s, then decayed to 1.33/s as its supply starved. From Checkpoint C on, the
   companion's objective check also measures a second 10-minute window about 20 game minutes
   later, and both must reach the rate. Claude's prompt says so. The e2e sustained judge counts
   toward `ok`.
7. **Player-client blueprint check (Task 15 step 3) deferred to Checkpoint D:** it would load a
   424242 test save in the player's game. The test server's fed-paste check (2033773) already
   shows Claude's module copies and produces 0.98/s. In D the paste check is done on modules
   built in the player's own game.

## Riskiest parts

- **Claude's design ability under "no templates"** at the scale of 118 assemblers + 224 furnaces: the tools check and estimate but don't design; modules may come out inefficient or non-tileable, and Claude may burn many calls iterating on `plan_check`.
- **Long-run endurance:** thousands of calls, compactions, usage limits; notes drifting from the world; resume after compaction is untestable without real Claude.
- **The flow estimator and validator** being wrong in ways that mislead Claude (lane logic, side-loading, inserter throughput); world tests against measured rates are the guard.
- **Resources and biters:** the outpost at ~300 tiles, a 300-tile belt or rail decision, and ~3000 pollution/min reaching spawners with no defence.
- **Throughput of hand building:** ~800+ entities, crafting time, 80-slot trips; the mall and `plan_bill` help, but the walking alone is hours of game time.
