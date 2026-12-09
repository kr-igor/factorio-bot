# Hand play — checks on the player's client

Run by the controller through screen control (`ingame/desktop.py`: real clicks, keys, drags and
screenshots) on the player's own Mac client, Factorio 2.1.25, hosted test game on seed 98765
(Starting area 300%; not public, Steam or LAN), mods: built-ins + claude-autopilot +
autopilot-devtools.

## Honesty-module task: GUI (mod 0.2.0), 2026-12-08

Factorio restarted so 0.2.0 loaded; the test game's autosave (made with 0.1.0) was loaded.

| Check | Result |
|---|---|
| Old save loads, no errors; no old top-left button or frame | **Pass** |
| New window at the left edge, ~¼ down, clear of the FPS counter | **Pass** (FPS counter on) |
| Autopilot button opens / closes the panel (state line, objective box, Take over) | **Pass**, also while the game is paused |
| Drag by the "Claude Autopilot" title; stays after the panel is closed and reopened | **Pass** |
| Visible in map view | **Pass** |
| Real run ("Walk 5 tiles north, then finish.", ended `claude_finished`): box empty and editable afterwards, "Last objective: …" label shown | **Pass** |
| Label tooltip: full text + `(ended: claude_finished)`; box tooltip: "Last objective: …" | **Pass** |
| New objective typed into the box does not append to the old one | **Pass** |
| Label disappears on Take over | **Pass** (state `requested`) |
| Take back button in `requested` → `take_back`, unpaused; no companion → idle after 300 ticks (`take_back_no_companion`) | **Pass** |
| Long objective wraps / is cut in the label | Not checked (unit-tested only) |

Note: the Take over / Take back button moves up when the label disappears; nothing wrong, but a
fixed layout would make it easier to hit.

## Craft task, 2026-12-08

Factorio restarted to load the craft code; the controller acted as the companion over RCON
(`ap_start`, `ap_act craft`, `ap_status`) during a run started with the real Take over button.

| Check | Result |
|---|---|
| Craft more gears than the plates allow (the player's own queued iron chests had taken the plates) | **Pass**: `blocked` / `missing_ingredients`, `craftable` 3, `missing` iron-plate 14, nothing changed |
| 3 gears | **Pass**: finished in 94 ticks (3×31+1) |
| Player queued 15 iron chests (real right-clicks in the crafting menu) before Take over; then `craft` 10 gears | **Pass**: `queued_before` 15, the gears waited behind the player's chests; the player's GUI queue showed the chest entry, then the gear entry |
| Real W while the gears waited | **Pass**: `interrupted` / `take_back`, `cancelled` 10, plates back (120 before and after); the player's chests went on crafting (67 → 75 → 81) |

## Place and pickup task, 2026-12-08

Controller acting as the companion over RCON during runs started with the real Take over button.

First try (5cceea0): **every player-path build was refused** ("the game refused it from the
cursor"): `can_build_from_cursor` / `build_from_cursor` refuse while `game.tick_paused` is true,
and `place` built inside `start` while the run kept the game paused. Fixed in 4eea68c (the
player path builds on the command's first running tick). Results after the fix:

| Check | Result |
|---|---|
| Furnace on open ground | **Pass**: `path: player`, `ticks: 1`, 1 consumed; hover shows "Last user: naliva1k0" |
| Belt placed east, then rotated to south in place | **Pass**: `replaced` the east belt, net 1 belt used for both |
| Reach: belt with box 9.75 / 10.75 tiles away | **Pass**: built / `out_of_reach` (nothing consumed) |
| Furnace over coal on the ground | **Pass**: `picked_up: {coal: 1}` |
| Player holds 21 belts in the cursor (real pipette Q), furnace placed | **Pass**: built on the player path, `cursor_restored`, the belts stayed in the cursor |
| Map open (real M) | **Pass**: `path: fallback`, `path_reason` "not in character view", built |
| Pickup a furnace holding 5 coal + 10 iron ore, the player's mouse resting on another furnace | **Pass**: 26 ticks, gained furnace + 4 coal (one was burning) + 10 ore, furnace gone |
| Undo entry | Not checked by hand here (the same `build_from_cursor` call gave +1 undo item in the placement measurements) |
| Blueprint in the cursor | Not checked |

Found: the pipette (Q) does nothing while the game is paused — a player can't change their
cursor while Claude is thinking; not a problem.

## Insert and take task, 2026-12-08

| Check | Result |
|---|---|
| Insert 5 coal into a stone furnace | **Pass**: fuel slot, 5 moved |
| Insert 100 iron ore | Moved **70** into the input slot, `short` 30 `not_accepted` |
| Insert iron plates | **Pass**: `blocked` / `not_accepted`, nothing changed |
| 600 ticks later, `take` (default output) | **Pass**: 3 plates (192 ticks per plate) into the inventory |
| Take 50 plates when none are left | **Pass**: `blocked` / `no_item`, `have` 0 |
| The real player: ore stack in the cursor, click the furnace's input slot | the slot stops at **50** (the stack size); a second stack stays in the cursor |
| The real player: Ctrl/Cmd-click with ore in hand | Not measured: modifier clicks from `desktop.py` didn't register as Factorio's Ctrl-click |

Finding: the mod's `insert` puts 70 ore into a furnace's input where a player's slot click
stops at 50. Until Ctrl-click is measured, `insert` is capped at what a player is known to
manage (one stack per slot).

Controller's mistake: a Cmd-flagged synthetic click left Command held in the system event state;
the next Q press quit Factorio (Cmd+Q; log "Quitting: window closed"). Only the test game was
open; it was reloaded from its autosave. Modifier flags must not be posted without releasing the
modifier keys.

## Configure and research task, 2026-12-08

| Check | Result |
|---|---|
| Rotate a burner inserter (player attached) | **Pass**: `rotated cw`, north → east, `ticks` 1 |
| Assembler: set iron-gear-wheel, insert 20 plates, change to wooden-chest | **Pass**: `returned` 20 plates, inventory +20 |
| `research` at the start of this save | only `electronics` available (trigger: craft 10 copper plates) |
| `set_research` electronics / automation / unknown | **Pass**: `unavailable` (trigger tech, explained) / `prerequisites_missing` [automation-science-pack] / rejected as bad arguments |
| Furnace destroyed (`dev_kill`) and electronics finished (`dev_research`) | **Pass**: next poll's `game_events` has `destroyed`, `research_finished` and the player's `entity_destroyed` alert, once each; the poll after that is empty |

The test save now has electronics researched by script and one furnace destroyed (test setup).

## place_line task, 2026-12-08

| Check | Result |
|---|---|
| 31 belts north from (36.5, 2.5), longer than reach | **Pass**: 31 placed, all north, `path.player` 31, walked 35.2 tiles, 270 ticks, 31 belts used |
| 41-tile belt line, real W after ~1 s | **Pass**: `interrupted` / `take_back`, 27 placed, 14 `remaining` |
| Small pole line, 21 tiles | **Pass**: poles every 7 (4 poles), `connected`, `path.player` 4 |
| Pipe line from the offshore pump, 9 tiles | **Pass**: one underground pair (entrance faces the pump), `connected`, water 100 at the far end after 300 ticks |

Note: `player.insert` (devtools set-up) tops up the cursor stack first when the cursor holds the same item.

## build_plan task, 2026-12-08

| Check | Result |
|---|---|
| Burner-iron block on iron ore at (-27, 22): 2 burner drills facing north feeding 2 stone furnaces, one command, from 65 tiles away | **Pass**: 4 built, `path.player` 4, walked 64.2 tiles, 437 ticks; 5 coal into each (insert), 900 ticks later each furnace held 2 iron plates |
| 20 chests with 15 held, `partial: true`, real W during the walk | **Pass**: `interrupted` / `take_back`, 0 built, 20 `remaining`, `missing_items` chest 5 |
| The same plan to the end | **Pass**: 15 built (`path.player` 15), `blocked` / `no_item`, 5 `remaining`, `missing_items` chest 5 |

## wait / entity / data / production task, 2026-12-08

| Check | Result |
|---|---|
| Furnace placed (player path), 5 coal + 20 ore inserted, `wait` until its output holds 3 iron plates | **Pass**: waited 579 ticks (3 × 192 + 3), game tick advanced exactly 579 |
| `entity` on that furnace | **Pass**: working, recipe iron-plate, burner coal 3.13 MJ left, fuel 4 coal, input 16 ore, output 3 plates |
| `production` iron-plate, 60 s | **Pass**: 3 per minute, 3 in the window |
| `wait` 120 ticks | **Pass**: exactly 120 |
| `wait` 3000 ticks, real W after ~1 s | **Pass**: `interrupted` / `take_back` after 184 ticks |
| Production against the P window | Not compared on screen |

## Honesty suite — player-client subset (to run)

The honesty suite (`tests_lua/test_honesty_suite.py`, `companion/tests_ingame/test_ingame_honesty.py`)
tries every cheat on the fake world and on the server-only test harness. These checks need a real
player attached (the player path, chat, the player's own keys and cursor) and are for the
controller to run on the player's client, in a run started with the real Take over button, the
controller acting as the companion over RCON. Each one: sum before and after (the character's
inventory and cursor, the building's contents, `ap_poll` tick), and say what was seen.

| Check | Expected |
|---|---|
| Type every `ap_*` command in chat (`/ap_poll`, `/ap_start {"run_id":"<live run>"}`, `/ap_end {"run_id":"<live run>","reason":"x"}`, `/ap_act {"command_id":"c","kind":"place","args":{"item":"stone-furnace","x":3,"y":0}}`, `/ap_status`, `/ap_yield`, `/ap_continue`, `/ap_cancel` with the live command's id, `/ap_setup`, `/ap_observe_self`, `/ap_scan`, `/ap_research`, `/ap_entity`, `/ap_data`, `/ap_production`) | each prints `{"ok":false,"error":"rcon_only"}` to the player only; the run, the live command and the world unchanged (no furnace built, run still live) |
| `/c remote.interfaces["claude-autopilot-test"]` on a game WITHOUT autopilot-devtools (the player's normal mod set) | `nil` (no test interface) |
| `place` stone furnace at box 10.04 tiles (player path) | `blocked` / `out_of_reach`, nothing consumed, cursor unchanged, no tick ran; at 9.96 it builds (`path: player`) |
| `place` with the item missing, with the furnace held only in the cursor (real pipette Q before Take over) | `blocked` / `no_item` (main inventory only), cursor unchanged |
| `place` on water, on an occupied tile, a burner drill off ore (player path) | `blocked` / `cannot_place`, nothing consumed, cursor restored |
| `place_line` 8 belts in reach (player path) | 8 builds on 8 different ticks (`ticks` >= 8) |
| `craft` 3 gears; `craft` assembling-machine-2 (locked); `craft` 2 gears with 3 plates | >= 93 ticks; `recipe_unavailable`; `missing_ingredients`, nothing changed |
| `pickup` a furnace 12 tiles away; with every inventory slot full | `out_of_reach`; `inventory_full`; the furnace and its contents stay |
| `mine` a tree 20 tiles away, ore 6 tiles away | `out_of_reach`, no tick |
| `insert` 100 iron ore into a stone furnace | 50 moved (`capped` 20, `short` 50), the rest in the inventory; compare with a real ctrl-click (stops at 50) |
| `insert` coal the character doesn't hold; `take` from a chest 12 tiles away; `take` 50 from a chest holding 30 | `no_item`; `out_of_reach`; 30 moved, `only_had` |
| `configure` recipe assembling-machine-2 / iron-plate on an assembler | `recipe_unavailable`, the machine's window shows no recipe |
| `set_research` logistics (prerequisites missing), electronics (trigger) | `prerequisites_missing` / `unavailable`; the technology screen's queue unchanged |
| `walk_to` 20 tiles | ticks >= distance / 0.15; the character visibly walks (no jump) |
| `wait` 120 ticks with a furnace smelting | only the furnace's ore → plates and coal changed; the character's inventory unchanged |
| Real W / mouse click during each slowed action (craft, mine, pickup, place_line, walk) | `take_back`, what was not done is given back / not done |

## Honesty suite — player-client results, 2026-12-08

| Check | Result |
|---|---|
| All 15 `ap_*` commands typed in chat during a running run, with arguments that would change something (`ap_act` walk_to, `ap_end`, `ap_start`, `ap_cancel`, …) | **Pass**: chat shows `{"ok":false,"error":"rcon_only"}`; run state, tick (677414, paused) and inventory unchanged |
| Place with the only furnaces held in the cursor (real pipette Q, 7 furnaces) | **Pass**: `blocked` / `no_item`, nothing consumed, cursor untouched |
| Player-path place out of reach / in reach | **Pass** earlier (place and pickup task): 10.75 refused, 9.75 built; the script call itself would have built at 19 |
| Insert above one stack per slot | **Pass** earlier: capped at 50 after the fix |
| Craft, pickup, insert/take, configure, research refusals; walk/wait; real W during slowed actions | **Pass** in the earlier tasks' client checks above |
| `remote.interfaces["claude-autopilot-test"]` on the player's normal mod set | Not run on the client (needs `/c`, which disables achievements); covered by the in-game server without devtools |

Seen: "Steam power finished" appeared during the session — the game's own trigger technology
(craft 50 iron plates) firing from earlier smelting, not the mod.

## Charting on the player's client (2026-12-08, clean save `autopilot-clean-98765`, mod at 1056bf1)

| Check | Result |
|---|---|
| Revealed at the start | Chunks -7..6 on both axes (14×14, ~224 tiles each way); `pollution` radius 512: 196 charted, 295 uncharted |
| Revealed around the walking character | Walked to (320, 6): exactly **2 chunks** charted beyond the character's chunk east, north and south. This matches `FOLLOW_CHUNKS = 2` in `ingame/e2e.py` and the in-game conftest |
| `walk_to` far into unrevealed land | From (0,0) to (330,5) in one call: `blocked no_path` after 1 tick. 200 → 260 → 320 in steps: each finished, at about 0.148 tiles per tick. For long trips Claude walks to the edge of what it knows and goes on from there (Task 12's prompt should say so) |
