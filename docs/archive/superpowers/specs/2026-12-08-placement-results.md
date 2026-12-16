# Placement path — measurements

Task 1 of `docs/superpowers/plans/2026-12-08-hand-play.md`. Step 1 (the checked fallback on the
test server) is measured here; step 2 (the player path, `build_from_cursor`, on the player's
client) is for the controller, see "To measure on the player's client" at the end.

## Setup

Test server (`ingame/harness.py`, Factorio 2.1.25, seed 424242 with `ingame/map-gen-settings.json`),
2026-12-08. The player-less test character only (no player exists). Measured with the dev-only
commands added to `autopilot-devtools` for this (test tooling, not the real mod):

- `dev_try_place {name, x, y, direction?, create?, consume?, require_checks?, opts?}` reports, for
  the test character: `surface.can_place_entity{name, position, direction, force, build_check_type}`
  for **every** `defines.build_check_type`, `character.can_place_entity{name, position, direction}`
  (LuaControl), `character.build_distance`, distance from the character to the entity's centre and
  to its collision box, and the item count. Then (if asked) `character.remove_item{name, count=1}`
  and `surface.create_entity{name, position, direction, force, raise_built=true, ...opts}`, the
  created entity, the inventory delta and the build events fired during the call
  (`on_built_entity`, `script_raised_built`, recorded by devtools handlers).
- `dev_give`, `dev_at`, `dev_spill`, `dev_find_offshore`, `dev_survey` for set-up.

Scripts (scratch, not committed) drove these over RCON; all numbers below are from those runs.

## API facts (2.1.25 `runtime-api.json`)

- `LuaSurface.can_place_entity`: `name, position, direction, force, build_check_type, forced,
  inner_name`. **`build_check_type` defaults to `ghost_revive`**, not `manual`; `force` defaults to
  `neutral`.
- `LuaControl.can_place_entity{name, position, direction}`: "can this character or player build
  the entity here". Measured: it is exactly the `manual` check **plus build reach**; it does **not**
  look at the inventory.
- `LuaSurface.create_entity` has `player` (sets `last_user`; the player whose undo queue gets the
  action; simulates fast replace for that player), `character` (simulates fast replace for that
  character), `fast_replace` (default false), `spill` (default true), `raise_built` (default false),
  `create_build_effect_smoke` (default true), `snap_to_grid` (default: snaps), `undo_index`,
  `move_stuck_players`, `item`, `preserve_ghosts_and_corpses`, `spawn_decorations`. There is no
  `player` on the test server, so `player=` could not be measured here.
- `on_built_entity` has `player_index`, `consumed_items`, `tags`; `script_raised_built` only
  `entity`.

## Results

`manual` / `ghost_revive` = `surface.can_place_entity` with that check type; `char` =
`character.can_place_entity`; reach = collision box within `build_distance` (10). "created" is
what `create_entity` did when called anyway ("unchecked" rows skip the checks on purpose, to see
what `create_entity` itself enforces). Events: only `script_raised_built` ever fired (no player).

| Case | manual | ghost_revive | char | created | consumed | matches a player? |
|---|---|---|---|---|---|---|
| Stone furnace, open ground, 2 tiles away | true | true | true | yes, at (3, 0) | 1 | yes |
| Furnace overlapping a furnace | false | false | false | — | — | yes (refused) |
| … same, `create_entity` unchecked | | | | **yes, overlapping** | 1 | no: `create_entity` does not check collisions |
| Furnace over a tree | false | false | false | — | — | yes (a player can't build over a tree) |
| … same, unchecked | | | | **yes, tree kept under it** | 1 | no |
| Furnace over a rock | false | false | false | — | — | yes |
| Furnace on water | false | false | false | — | — | yes |
| Furnace over an item on the ground (iron plate) | true | **false** | true | yes; the plate **stays under the furnace** | 1 | unknown — what does a player's build do with the item? (client list) |
| Burner drill on iron ore, each of N/E/S/W | true ×4 | true ×4 | true ×4 | yes (west, north tried); `status = no_fuel` | 1 | yes |
| Burner drill off ore, each of N/E/S/W | **false** ×4 | **true** ×4 | false | — | — | the manual check refuses a drill with no resource under it; whether a player can is for the client list |
| Transport belt N, then belt E on the same tile | true | false | true | plain `create_entity`: **nil** (nothing built, old belt kept) | (an item removed first is lost) | — |
| … `fast_replace=true, character=c` | | | | yes, belt now E | 1, and the old belt **back in the inventory** (net 0) | yes (a player's fast replace returns the old belt) |
| … `fast_replace=true`, no character | | | | yes, belt now E | 1; old belt **gone** (not returned, not spilled) | no: needs `character` |
| Belt N over a belt N (same direction) | false | false | false | — | — | yes (nothing to replace) |
| Wooden chest over a belt | false | false | false | — | — | yes |
| Offshore pump on open ground | **false** | **true** | false | — | — | yes for manual |
| Offshore pump on deep water (water all around) | false ×4 | false ×4 | false | — | — | yes |
| Offshore pump at the shore, the one direction that faces the water | true | true | true | yes | 1 | yes (direction auto-turn: client list) |
| … same spot, the other three directions | false | false | false | — | — | the manual check wants the exact shore direction |
| Furnace out of reach (box 10.3) | true | true | **false** | — | — | yes via `char` |
| … unchecked, 20 tiles away | | | | **yes** | 1 | no: `create_entity` ignores reach |
| Furnace with none in the inventory | true | true | **true** | — | — | `char` ignores the inventory: check it separately |
| … unchecked | | | | **yes, built from nothing** | 0 | no: `create_entity` ignores the inventory |
| Furnace with `raise_built=false` | | | | yes | 1 | fires no event at all |
| Cliffs | — | — | — | — | — | not measured: no cliff within 300 tiles of spawn on this seed |

### Build reach

`character.can_place_entity` against `build_distance` = 10, character at a known spot, steps of
0.1–0.5 tiles:

| Entity | centre distance | distance to collision box | char |
|---|---|---|---|
| chest (1×1, box ±0.35) | 10.0 | 9.652 | true |
| chest | 10.203 | 9.855 | true |
| chest | 10.402 | 10.055 | false |
| chest | 10.5 | 10.152 | false |
| furnace (2×2, box ±0.7) | 10.512 | 9.801 | true |
| furnace | 10.715 | 10.004 | false |
| furnace | 11.011 | 10.301 | false |
| chest, diagonal | 9.899 | 9.408 | true |
| chest, diagonal | 10.607 | 10.115 | false |

Every row fits **distance from the character's position to the entity's collision box ≤
`build_distance`**; the centre distance does not (a furnace at 10.51 is in reach, a chest at 10.40
is not).

### Position snapping

`create_entity` (default `snap_to_grid`) and `can_place_entity` both snap the position:

- 2×2 stone furnace: (6.3, 0.3) → (6, 0); (9.7, 0.7) → (10, 1). A furnace asked at 4.45 next to
  one at 3 (unsnapped it would just clear it) is refused by `can_place_entity`: it checked the
  snapped 4.
- 1×1 belt (3.3, 3.8) → (3.5, 3.5); chest at (5, 3) → (5.5, 3.5).

Rule (per axis, using the rotated tile size): **even size → `floor(v + 0.5)` (nearest tile
corner); odd size → `floor(v) + 0.5` (centre of the tile containing v)**. This is also how a
player's cursor snaps a building to the mouse position. The mod should snap the requested x, y
itself, use the snapped position for every check and for `create_entity`, and report it.

### Other differences from a player's build

- **Events:** `create_entity{raise_built=true}` fires `script_raised_built` only; a player's build
  fires `on_pre_build` and `on_built_entity` (with `player_index`, `consumed_items`). Other mods
  listening only to `on_built_entity` won't see fallback builds. (Irrelevant on the test server,
  which runs no other mods.)
- **`last_user`** stays nil (there is no player to name), and there is **no undo-queue entry**.
  With a player, `player=` would set both, but then the player path is available anyway.
- **Order of consumption:** `create_entity` can return nil (e.g. belt rotation without
  `fast_replace`); remove the item **after** a successful create, never before.
- **Fast replace** must be asked for: `fast_replace = true, character = c` when the manual check
  passes and an entity is already at the spot (otherwise nil, or the old belt vanishes).
- **Items on the ground** under the new building are left there (unreachable under the
  building); what a player's build does is not yet known.
- Build smoke is shown (`create_build_effect_smoke` defaults to true); no build sound is played
  for a scripted create (not audible on the server; unverified).

## Recommendation

**Player path when the run's player is attached; checked fallback only when there is no player
(test server).** Unchanged from the plan, for these reasons:

- The fallback, done right, **places exactly what the game's manual check allows**: in every case
  above `character.can_place_entity` (= manual check + build reach) agreed with the cases a player
  can and can't do (water, trees, rocks, buildings, same-direction belt, offshore pump off shore or
  facing wrong, out of reach). So test-server tests of `place` are meaningful and need not be
  limited.
- But `create_entity` itself enforces **nothing** (collision, reach, inventory all ignored), so
  the honesty module carries the whole check, and the remaining differences (events, `last_user`,
  undo, item-on-ground handling, maybe drills off ore) are differences a player and other mods can
  observe. With a player attached, `build_from_cursor` gets all of these from the game itself.

The checked fallback, as `honesty.can_place` + `place` should do it:

1. Snap x, y (rule above, using the direction-rotated size).
2. `character.get_item_count(item) >= 1` → else `no_item`.
3. Distance from the character to the snapped collision box `<= character.build_distance` → else
   `out_of_reach` (this is what `character.can_place_entity` uses; computing it ourselves lets the
   report say which check failed).
4. `surface.can_place_entity{name, position, direction, force, build_check_type =
   defines.build_check_type.manual}` → else `cannot_place`. **Never the default check type**
   (`ghost_revive` lets a drill go off-ore and an offshore pump onto land, and refuses spots with
   items on the ground).
5. Fast replace if an entity of the same `fast_replaceable_group` is at the spot.
6. `create_entity{name, position, direction, force, raise_built = true, fast_replace = <5>,
   character = c}`; if nil → `cannot_place`, nothing consumed.
7. Then `character.remove_item{name = item, count = 1}` (must be 1), and verify the entity exists.

## To measure on the player's client

With `spike_build`-style commands (cursor from inventory with `cursor_stack.transfer_stack`,
`can_build_from_cursor`, `build_from_cursor`, verify, clear the cursor), the player's character:

1. Stone furnace on open ground 5 tiles away: built, 1 consumed; events fired (`on_pre_build`,
   `on_built_entity` with `consumed_items`), `last_user`, an undo-queue entry.
2. Burner drill **off ore**: `can_build_from_cursor` and the result. (Manual check says no.)
3. Reach edge: furnace with collision box 9.8 and 10.3 tiles from the character (centre 10.5 /
   11.0 straight along x): built / not built?
4. Furnace over an item on the ground: what happens to the item (stays, spilled aside, picked up)?
5. Belt over a belt of another direction: fast-replaced, old belt back to the inventory? Same
   direction: refused?
6. Offshore pump at a shore asked with a wrong direction: refused, or turned to face the water?
7. Snapping: furnace asked at (x + 0.3, y + 0.3) and (x + 0.7, y + 0.7): where is it built?
8. From the plan's step 2: the same build while the player looks elsewhere / has the map open /
   holds something in the cursor (the cursor must come back exactly).

## Measured on the player's client (2026-12-08, by the controller)

The player's own Mac client (Factorio 2.1.25, Steam), hosted Freeplay on seed 98765 with Starting
area 300% (not public, Steam or LAN), mods: built-ins + claude-autopilot + autopilot-devtools.
`dev_player_build` (devtools) does the player path: the item's stack into the cursor with
`cursor_stack.transfer_stack` (remembering what the cursor held), `can_build_from_cursor`,
`build_from_cursor`, then restores the cursor; it reports events, `last_user`, the undo-stack
delta and the inventory delta. Real mouse/keyboard builds (pipette Q, left click) were used to
check what the **player** can do where the script call might differ. The survey matched
`ingame/seeds.md` (iron 28, copper 44, stone 38, coal 54, trees 44, water 45, no enemies within 200).

| Case | Player path (`build_from_cursor`) | Real click | Fallback (server) | Same? |
|---|---|---|---|---|
| Furnace on open ground | built; `on_built_entity` (player_index 1, `consumed_items`), `last_user` = player, undo +1, 1 consumed | – | built; `script_raised_built` only, no `last_user`, no undo | **events / last_user / undo differ** |
| Snapping: furnace (6.3, 0.3), belt (3.3, -3.8) | (6, 0), (3.5, -3.5) | – | same | yes |
| Burner drill off ore (N, E) | `can_build_from_cursor` false, nothing built | – | manual: refused | yes |
| **Reach** (box distance) | built at box **10.04, 10.1, 10.3, … 19.1**; refused at 20.1 | built at box **9.57, 9.61** (centre 10.12); **not** built at **10.04, 10.43, 12.1** | `character.can_place_entity`: box ≤ 10 | **script call is NOT a reach check**; real player = box ≤ `build_distance` |
| Furnace over an item on the ground | built; the item **picked up into the inventory** (+1 iron plate) | same (+1 iron plate) | built; the item stays under the building | **differs** |
| Belt east over belt north | fast-replaced, inventory net 0 (old belt back) | – | with `fast_replace` + `character`: same | yes |
| Belt over a same-direction belt; chest over a belt | refused | – | refused | yes |
| Offshore pump: shore, wrong direction (N/E/W) / right (S) / on land | refused / built / refused | – | same (manual) | yes (no auto-rotation on the script path) |
| No item in the inventory | refused (`can_build_from_cursor` false) | – | must be checked by the mod | – |
| Player holds 5 furnaces in the cursor | built a belt; the cursor came back with exactly 5 furnaces | – | n/a | ok |
| **Map open** (remote view) | `player.get_main_inventory()` is **nil**: the player path cannot run | – | n/a | **needs handling** |

Other observations:
- `player.build_distance` reads 10, yet `build_from_cursor` called from a script built at box
  distance 19.1. The spike's "fails silently out of reach" was beyond ~20 tiles. **The mod must
  check reach itself (box ≤ `build_distance`) on the player path too.**
- Synthetic key presses (Q, M, W) register, but a single held key-down does not walk the
  character; repeated key-down events (every 30 ms, like autorepeat) do. `ingame/desktop.py`'s
  `key NAME HOLD` should repeat while held.
- `dev_character` creates a test character when none exists, also on the player's client; don't
  call it there.

## Decision (step 3)

**Player path when the run's player is attached and in their character view; the checked
fallback otherwise (test server, or the player has the map open).** In both, the honesty module
does every check first, the same way:

1. Snap the position.
2. Item in the character's main inventory (`character.get_item_count`, not the player's,
   which is nil in map view) → else `no_item`.
3. Box distance ≤ `character.build_distance` → else `out_of_reach` (**also on the player path**:
   `build_from_cursor` does not enforce the player's reach).
4. Manual placement check (`can_place_entity`, `build_check_type.manual`; on the player path
   `can_build_from_cursor` as well) → else `cannot_place`.
5. Build: player path = cursor from inventory → `build_from_cursor` → restore the cursor exactly;
   fallback = `create_entity{raise_built = true, fast_replace, character}`, then pick up the items
   on the ground the building covers into the character (as a player's build does; what doesn't
   fit is reported, never lost), then remove 1 item.
6. Verify the entity exists; report `path` (`player` / `fallback`) in the result, so a run's
   record shows which path each build used.

The remaining fallback differences (`script_raised_built` instead of `on_built_entity`, no
`last_user`, no undo entry) are acceptable for the test server and for the map-open case, and
are listed in `honesty.lua`'s audit list.

## Picking up a building (Task 4, measured on the test server, 2026-12-08)

`selected` = a stone furnace and `mining_state = {mining = true, position}` held every tick on the
player-less test character (`/sc` probes on the harness server, not committed):

- **Time:** mining progress 1/24 per tick (mining time 0.2 s at character mining speed 0.5), the
  furnace gone on the 25th tick of holding. The `pickup` command reports 26 ticks: its first tick
  sets the state (the game acts on it the next tick) and it sees the furnace gone one tick after
  the last progress.
- **Reach:** mined at collision-box distance 9.80 and 9.90; **no progress at all** at 10.004, 10.05,
  10.10, 10.25, 10.80, 11.80 (selected all the same). `character.can_reach_entity` was true / false
  at exactly the same points, so building mining reach = box distance ≤ `reach_distance` (10), and
  the game enforces it itself. `honesty.reach_pickup` is `can_reach_entity`.
- **Contents:** furnace with 5 coal (fuel) and 10 iron ore (input), 3+ free slots: inventory got the
  furnace, 4 coal (one was burning) and 10 ore (the one being smelted comes back too).
- **Inventory too small:** 0 free slots: nothing moved, furnace stays, progress stalls. 1 free slot:
  the coal moved, furnace stays. 2 free slots: coal and 9 ore moved, furnace stays. The game moves
  what fits and keeps the building; `pickup` therefore checks the slots needed (item + contents,
  after partial stacks) before starting and refuses with `inventory_full`, moving nothing.
- **`game.get_entity_by_unit_number`** returns nil for a stone furnace (it only finds prototypes
  with the `get-by-unit-number` flag), so `place`'s unit_number could not be used to find the
  furnace. The mod looks the entity up among those within 64 tiles of the character instead
  (`scripts/target.lua`); `dev_remove` / `dev_insert` search the player force's entities.
- The fallback `place`: `create_entity{fast_replace = true, character}` for a belt turned east over
  a north belt gives a **new** entity (new unit_number), and the old belt comes back (net 0).

## The player path needs the game running (controller, player's client, 2026-12-08)

`can_build_from_cursor` and `build_from_cursor` **refuse while `game.tick_paused` is true**. During a
run the game is paused between commands, so the first `place` (which built inside the command's
start, same tick, still paused) returned `cannot_place` "the game refused it from the cursor" for a
furnace and belts on open ground in reach; `dev_player_build` at the same spot with the run ended
(unpaused) built normally. `create_entity` (the fallback) works while paused, so the test server
never showed it.

Fix: `place` runs the honesty checks at start (a refusal is still instant and changes nothing);
on the player path the command is accepted, the runner unpauses, and the build happens in the
command's first tick (checks again, cursor in, build, cursor restored, all in that tick); then it
ends and the game pauses: `ticks = 1`. Nothing is touched before that tick, so an interrupt in
between (take back, cancel) leaves cursor and inventory as they were; if the map was opened in the
meantime, that tick uses the fallback. The fallback still builds at start (`ticks = 0`).

## place_line (Task 7, measured on the test server, 2026-12-08)

`/sc` probes on the harness server (not committed), then the in-game suite
(`companion/tests_ingame/test_ingame_place_line.py`):

- **The character in the way:** with the character standing on the tile, the manual check (and
  `character.can_place_entity`) refuses a pipe, stone wall, small electric pole and stone furnace;
  a transport belt is allowed (and would then carry the character). `place_line` therefore walks
  aside (`honesty.in_the_way`) instead of building on the character, for every item.
- **Poles:** 2.1.25 has no separate wooden pole: `small-electric-pole` is the wooden-looking one.
  `get_max_wire_distance()`: small 7.5, medium 9, big 32, substation 18. Poles made by
  `create_entity` (the fallback) connect themselves like a player's build: two small poles 7 tiles
  apart were wired, 8 apart were not. `LuaEntity.neighbours` no longer exists in 2.1; wires are read
  with `get_wire_connector(defines.wire_connector_id.pole_copper, false).connections`
  (`.target.owner`). Spacing = floor(max wire distance): 7 / 9.
- **Rate:** one tile per game tick at most (a 20-belt line in reach takes 20 ticks), the same order
  as a player dragging the cursor along a belt line; the player path builds in a running tick as
  `place` does.
- **A line into a lake:** the first walking stance (8 tiles ahead, at the line's end) lay in the
  water: `no_path`; the next stance worked, and the line stopped at the first water tile with
  `cannot_place`, the water tiles reported as `remaining`.

## Underground pipes (place_line, the player's rule, measured on the test server, 2026-12-08)

- `prototypes.entity["pipe-to-ground"]`: 1x1; fluidbox 1 has a `normal` connection in the entity's
  direction and an `underground` one behind it with `max_underground_distance = 10` (also
  `layers = {empty_space, lava_tile}`: only those tiles stop it, water does not). A pipe-to-ground
  facing north has its open side north. Recipe `pipe-to-ground` enabled at the start: 10 pipe +
  5 iron-plate -> 2.
- 2.1 has no `LuaEntity.fluidbox`: `get_fluid_box_neighbours(i)`, `get_fluid_box_pipe_connections(i)`
  and `get_fluid_segment_id(i)`. Connections are joined on the game's next update: read right after
  `create_entity` they still show the old state.
- Pairs (entrance facing west at x, exit facing east at x + k): connected for k = 1, 9 and **10**;
  not for 11 and 12. So a pair covers at most 11 tiles inclusive.
- Between a pair: a plain pipe or a pipe-to-ground facing across the line does not interfere; a
  pipe-to-ground facing along the line (either way) takes the connection.
- An exit next to an entrance (open sides facing) connects; an exit's open side next to a plain
  pipe connects; an entrance's closed side next to a plain pipe does not.
- A 25-tile line from an offshore pump's outlet: 3 pairs (11 + 11 + 3), one fluid segment, and
  water (100) in the far end after 300 ticks.

## build_plan and the burner-iron block (Task 8, measured on the test server, 2026-12-08)

In-game suite `companion/tests_ingame/test_ingame_build_plan.py`, read with devtools' `dev_at`
(`drop_position` of a mining drill):

- **Burner mining drill drop position** (2x2, position on a tile corner), relative to the drill's
  centre: north (-0.35, -1.30), east (+1.30, -0.35), south (+0.35, +1.30), west (-1.30, +0.35).
  The point always lies inside the 2x2 whose centre is 2 tiles from the drill's centre on the side
  it faces. So a stone furnace (2x2) at drill + (0, -2) north, (+2, 0) east, (0, +2) south,
  (-2, 0) west takes the ore directly. (`LuaEntity.drop_target` read nil right after the build
  with the furnace in place; the drop position is what decides.)
- **The block from one command:** a free 4x4 iron-ore area with left-top tile corner (x0, y0)
  (seed 424242: (21, 18) or (20, 19) around the nearest patch): drills facing north at
  (x0 + 1, y0 + 3) and (x0 + 3, y0 + 3), furnaces at (x0 + 1, y0 + 1) and (x0 + 3, y0 + 1). Built
  from 14 tiles away: one walk (14.4 tiles) to a stance beside the nearest furnace, then all four
  from there (the order furnace, drill, drill, furnace by nearest neighbour), 102 ticks in all.
  5 coal into each drill and furnace by `insert`, then 900 ticks: 2 iron plates in each furnace.
- **A plan running into a lake** (wooden chests along a shore line, 5 dry then 3 water tiles):
  the 5 dry ones built, then blocked `cannot_place` at the first water tile, which is
  `report.failed` (index 6); entries 6..8 in `remaining`; their chests still in the inventory.
