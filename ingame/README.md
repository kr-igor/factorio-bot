# In-game test harness

A dedicated Factorio test server (and, where possible, a windowed test client) that the controller
can drive over RCON to check mod work against the real game. The player's own game, config, saves
and mods are never touched.

**Server-only is the chosen mode (player's decision, 2026-12-08):** Steam blocks the test client
(see the end of this file). The server runs `claude-autopilot` with `autopilot-devtools`; what
needs a real player is on `docs/archive/checklists/plumbing.md`.

## Use

Run from `companion/` so the companion venv (and its `RconClient`) is used:

```
cd companion
uv run python ../ingame/harness.py start            # fresh fixed-seed map, server only (~3 s)
uv run python ../ingame/harness.py start --keep-map # reuse the last save (the server saves on stop)
uv run python ../ingame/harness.py status           # PIDs + dev_ping
uv run python ../ingame/harness.py rcon dev_ping ['{"json":"args"}']
uv run python ../ingame/harness.py logs server|client [-n 60]
uv run python ../ingame/harness.py screenshot [name] # needs the test client
uv run python ../ingame/harness.py stop
AUTOPILOT_INGAME=1 uv run pytest tests_ingame        # in-game tests, harness must be running
AUTOPILOT_INGAME=1 AUTOPILOT_INGAME_PERF=1 uv run pytest tests_ingame/test_ingame_perf.py  # opt-in
uv run python ../ingame/perf_bench.py synth --buildings 200000  # a synthetic base (fresh map)
uv run python ../ingame/perf_bench.py run --label NAME [--reps 3] [--json out.json]
uv run python ../ingame/call_report.py <run_dir>    # includes time per tool by phase (perf)
```

The perf benchmark and its numbers: `docs/archive/superpowers/specs/2026-12-09-perf-results.md`.

Pacing in tests: a run started with a raw `ap_start {run_id}` (most in-game tests) pauses the game
whenever no command runs, the mod's default when the option is left out, so tick counts stay exact.
`tests_ingame/test_ingame_running.py` starts its runs with `pause_while_thinking: false`, as the
companion does by default (`AUTOPILOT_PAUSE_WHILE_THINKING`, default `0`: the game keeps running
between commands, the player's decision of 2026-12-09); `test_ingame_long_run.py` builds its daemon
with `pause_while_thinking=True` (it checks that a capped run stands still). `e2e.py`'s daemon takes
the variable from the environment: set it to `1` for a scenario that needs nothing to move between
the model's calls.

The Claude model: the companion (and `e2e.py`'s daemon, which inherits the environment) passes
`--model claude-sonnet-5-5` by default (the player's decision, 2026-12-10);
`AUTOPILOT_CLAUDE_MODEL` names another, an empty value means the default. Fake Claude ignores it.

Python API (`ingame/harness.py`): `Harness().start(fresh_map=True, client=False)`,
`.rcon(cmd, args) -> dict`, `.rcon_raw(line) -> str`, `.screenshot(name) -> Path`,
`.server_log(n)`, `.client_log(n)`, `.status()`, `.stop()`.

`start` waits until RCON answers `dev_ping`, then spawns a player-less test character with
`dev_character`; with `client=True` it also waits for the test player `autopilot-test` to be
connected with a character. Failures raise `HarnessError` with the tail of the relevant log, and
stop whatever was started.

## Ports, dirs, processes

- RCON `127.0.0.1:27016`, game `127.0.0.1:34198`. The player's game keeps 27015 / 34197.
- The server runs the macOS Steam copy of Factorio unless `AUTOPILOT_FACTORIO_BIN` names another
  binary (for example a Linux install's `bin/x64/factorio`; untested off macOS).
- Everything under `~/.local/share/claude-autopilot/ingame/` (override `AUTOPILOT_INGAME_DIR`):
  `server-config.ini` / `client-config.ini` (`[path] write-data=` → `server/` / `client/`, which hold
  `factorio-current.log`, `script-output/`, the lock file), `mods/` (shared by server and client:
  `mod-list.json` enabling base, space-age, quality, elevated-rails, recycler and the repo mods in
  `DEV_MODS`; symlinks to `mod/claude-autopilot` and `mod/autopilot-devtools`),
  `saves/test.zip` (map seed and settings: see `ingame/seeds.md`), `rcon-password` (random, mode 600), `*.pid`, `*-stdout.log`.
- Server settings: `ingame/server-settings.json` (auto_pause off, not public, no verification, no
  game password, no autosave).
- Processes are stopped only by the PIDs in the pidfiles, and only if that PID's command line still
  names the harness's config file. Never by name.

## devtools mod (`mod/autopilot-devtools`)

RCON-only commands (typed in chat they print `{"ok":false,"error":"rcon_only"}` and do nothing),
one JSON line each:

- `dev_ping` → tick, paused, players (index, name, connected, character position), test_character,
  respawn_at (the tick a dead test character comes back, while one is pending)
- `dev_character {x?,y?}` → creates/returns a player-less character entity on nauvis (a new one
  replaces a pending respawn and is handed to claude-autopilot's runner)
- Respawn emulation (always on, no command): when the test character dies the game leaves a
  `character-corpse` with its inventory (it does so for a player-less character too, measured on
  2.1.25), but with no player nothing respawns it. devtools creates a new test character at the
  player force's spawn position once the character prototype's `respawn_time` (10 s = 600
  ticks) of game time has passed, and tells claude-autopilot's test interface (`respawn_pending`
  at the death, `set_character` at the respawn), so the run sees a dead character, then the new
  one, as a player's run does (`tests_ingame/test_ingame_death.py`).
- `dev_screenshot {path, player?, zoom?, position?, resolution?, show_gui?}` → `game.take_screenshot`
  for the test player only (`by_player`); the PNG is written by the client that renders it, to
  `client/script-output/<path>`. A headless server renders nothing.
- `dev_dump {what=players|entities, radius?, file?}` → returns the data; with `file`, also writes it
  to `server/script-output/<file>`
- `dev_log {msg}` → `log()` to the server's `factorio-current.log`
- `dev_take_over {objective, player_index?=0}` → `{run_id}`: the Take over button's path
  (`run.request`) in claude-autopilot; errors `busy`, `no_objective`, `no_autopilot`. It also
  hands the test character to the mod: with no player, that is the character the action runner
  drives.
- `dev_press_input {player_index?=0}` → as if that player pressed a linked movement / build / mine /
  shoot key (take back while `running` and the player is the run's player)
- `dev_take_back_button` → `{taken_back}`: the GUI's Take back button (works in `requested` too)
- `dev_player_note {kind, text, player?=1}` → `{ok, id?, error?}`: as if a player typed `text` into the window's "Add for the player" box and pressed Add rule / Add lesson (`kind` rule or lesson; refused: blank, over 300 characters, bad kind)
- `dev_panel` → `{lines, players}`: the Autopilot panel's status lines, `lines` = {goal, now,
  thinking} ({caption, tooltip}; a hidden line is absent; no `lines` while no run is live), as
  every player's panel shows them (the server has no player whose GUI elements could be read),
  and `players` = each player's panel captions (state, goal, now, thinking)
- `dev_teleport {x, y}` → moves the **test character** to the nearest free spot (test set-up only)
- `dev_chart {x1, y1, x2, y2 | radius, x?=0, y?=0; follow?; clear?}` → charts an area for the
  player force (set-up only). The model sees only charted chunks, and this server charts nothing by
  itself (no connected player: `force.chart`, `chart_all` and a powered radar leave chunks only
  requested, and the walking test character charts nothing; measured 2026-12-08), so each call
  also marks the chunks in claude-autopilot's test interface. `follow = n` charts n chunks around
  the test character's chunk whenever it enters another one (and on `dev_teleport`), as a
  client's character charts its surroundings (0 stops); `clear` forgets every mark first. The
  in-game tests' session and `e2e.py` chart 200 tiles around spawn with `follow = 2`; `dev_scene`
  charts its own slot. Map generation: the game generates the map around a player's character,
  not around the player-less test character (past the ~224 tiles generated at map creation every
  chunk stayed ungenerated and `walk_to` there was refused `no_path`; measured 2026-12-09). So
  `dev_chart` generates every chunk it charts first (the model's map never shows land that does not
  exist yet), and `follow` also asks the game to generate `follow + 3` chunks around the
  character whenever it enters another chunk. `dev_charted {x1, y1, x2, y2}?` → what the game
  itself has charted (`chunks`, `charted`, `requested`), without the marks; with a box also
  `box_chunks`, `generated`, `on_map` (the model's map, marks included), `on_map_not_generated`.
  The harness's ports can be moved with `AUTOPILOT_INGAME_RCON_PORT` / `AUTOPILOT_INGAME_GAME_PORT`
  (with its own `AUTOPILOT_INGAME_DIR`) to run a second test server beside the default one.
- `dev_state` → the test character's position, walking/mining state, `mining_progress`,
  `selected`, wood count
- `dev_find {what=trees|water|open|shore_line, radius?, n?, length?, dry?, wet?}` → nearest trees
  (with wood and mining_time), a water tile deep in a lake plus the nearest dry spot, a start with a
  clear strip `length` tiles east, or a straight line `from` → `to` of `dry` free dry tiles then
  `wet` water tiles (`first_water`: the first water tile); `what=ore_area {name?=iron-ore, w?=4,
  h?=4, margin?=2}` → `left_top` (a tile corner) of the nearest w x h rectangle wholly on that ore
  with nothing but resources on it or within `margin` tiles, and no water
- `dev_place {name, positions}` / `dev_remove {unit_numbers}` → place / remove obstacles (walls)
- `dev_try_place {name, x, y, direction?, item?, create?, consume?, require_checks?, opts?}` →
  placement measurement on the test character: every `build_check_type`, `character.can_place_entity`,
  reach distances, item count; then (optionally) `remove_item` + `create_entity` with the build
  events seen (`docs/archive/superpowers/specs/2026-12-08-placement-results.md`)
- `dev_can_place {name, x, y, direction?, item?}` → claude-autopilot's `honesty.can_place` on the
  test character (`result`: ok / no_item / out_of_reach / cannot_place, `detail`, snapped `position`)
  next to the game's `character.can_place_entity` at the same spot; changes nothing
- `dev_insert {unit_number, items, inventory?}` → items straight into a building (fuel / input /
  output / chest, or wherever `entity.insert` puts them), and its contents (test set-up for
  `pickup`)
- `dev_give {items, clear?}` (test character's inventory), `dev_at {x, y, radius?}` (tile and
  entities at a spot; electric poles list `copper`, the poles their wire reaches; fluid holders
  `fluid` and `segment`; mining drills `drop_position`), `dev_spill {name, x, y}` (an item on the ground), `dev_find_offshore {x, y}`
  (shore spots where an offshore pump passes the manual check, per direction),
  `dev_pump_line {length?}` (an offshore-pump spot whose outlet leads onto `length` free tiles in a
  line: `pump {x, y, direction}`, `from` = the outlet tile, `to`; probes with a temporary pump)
- `dev_run_ticks {ticks}` → unpauses for `ticks` game ticks, then pauses again (test set-up between
  commands; runs need the `wait` action); returns `{tick, until}` at once, poll `dev_ping`
- `dev_research {technology, researched?=true}` → completes (or un-researches) a technology at once
  (raises on_research_finished); returns the current research and queue
- `dev_totals {x?, y?, radius?=24}` → what the honesty suite sums before / after a cheat: item
  totals (the test character's inventories, every entity's inventories, items on the ground),
  entity counts by name, resource amounts, crafting-queue size, tick, paused (reads only)
- `dev_track {start=true}` / `dev_track {}` → record the test character's position on every tick /
  return the samples `[{tick, x, y}]` and `running_speed` (stops recording)
- `dev_commands` → every registered command and its help text (`commands.commands`)
- `dev_kill {unit_number, force?}` → the building dies (`entity.die(force)`: on_entity_died fires;
  `force = "enemy"` counts as a loss in `dev_pollution_report`)
- Hand-craft parity (always on, no command needed): the game adds a player's finished hand crafts
  to the force's item production statistics, but not the player-less test character's (it only
  counts their ingredients as consumed; measured on 2.1.25). The game's `craft-item` research
  triggers read those statistics (game totals, crafts made before the prerequisites included,
  checked about once a second), so on this server a hand-crafted lab never researched
  automation-science-pack. devtools adds the products of every finished hand craft of the test
  character (intermediates included) for its surface, and the game's trigger then researches the
  technology itself (`on_research_finished` fires). Finished crafts are read off the crafting
  queue each tick, whatever command is running (crafts queued by a background `craft` finish
  during walk_to, mine, wait ...: `tests_ingame/test_ingame_craft.py` walks while 10 gears are
  made and checks they are all counted); claude-autopilot's `craft` and `craft_cancel` notify
  (`remote` interface `autopilot-devtools`, `crafting_queue_changing`, through
  `scripts/crafting.lua`) around their own begin / cancel so those changes are not counted.
  `dev_hand_crafted` → `{counted}`: what devtools added. `dev_clear_crafting` → `{cancelled}`:
  cancels the test character's whole crafting queue (test set-up: a run's end leaves the queue
  to the player, so `end_any_run` in the in-game tests clears it between tests). Other differences found, not changed
  (none is on the green-science path): wood from hand-mined trees is not in the production
  statistics (hand-mined ore is); a fallback `place` is not in the build-count statistics
  (pickup is); no `on_player_*` events fire for the test character.
- Judges (green-science plan, Task 13; read the world only, never visible to the model):
  `dev_science_check {item, seconds?=600, recipe?=item, x1?, y1?, x2?, y2?}` → `{id}`: the player
  force's machines on the recipe sampled now and on the window's last tick; `{id}` → `pending`
  until then, else crafts (products_finished gained; hand crafting never counts), products,
  `rate_per_s`, production statistics beside it, machines {total, working, active, by_status,
  placed_by_run (tagged by a build event: claude-autopilot's place path raises one, devtools'
  set-up and revived ghosts none), not_placed_by_run, new, gone}. `dev_pollution_report
  {reset?}` → total pollution, polluted chunks, the farthest (reach) and the most polluted,
  spawners (count, nearest, those in polluted chunks), attacks {hits, attacked, lost,
  lost_by_name} since the last reset, evolution factor (whole surface, not only what is charted).
  `e2e.py` runs the science judge twice: `judge` right after the run and `judge_sustained` 20
  game minutes after its window ends (informational: `judge_sustained_rate_met` is reported but
  kept out of `ok`, see `scenarios.py`). `e2e.py <scenario> --from-save <save> --judge-only
  [--module-plan NAME] [--lineage-id ID]` starts the harness from a save and runs only the
  judges: no daemon, no model, no new run (the lineage is the save's own, from `ap_setup`).
- Copy-check set-up (test server only; it checks the model's module, not the model's play):
  `dev_blueprint_paste {x1, y1, x2, y2, dx, dy, clear?}` → blueprints the player force's
  buildings in the area and builds it as ghosts moved dx, dy (`offset`: where it landed;
  `pasted`: the area; `clear = n`: trees, rocks and items on the ground removed from the pasted
  area and n tiles around it first); `dev_revive_ghosts {x1, y1, x2, y2}` → builds the ghosts
  there (no items, no build event). `dev_free_spot {x1, y1, x2, y2, margin?=10, step?=8,
  tries?=25}` → `offset {dx, dy}` (even tiles) for a paste: east, south, west, north at growing
  distances, the first whose moved box plus `margin` is charted as the model's map shows it
  (claude-autopilot's test interface `chunk_charted`), generated, and free of player-force
  buildings (characters aside), enemies, cliffs, water and the map's edge; `rejected` counts
  the reasons. `dev_module_io {x1, y1, x2, y2, seconds?=30, band?=2}` → `{id}`, then `{id}`:
  how the module is fed and drained across its edge, sampled every 5 ticks: `belts` (crossings:
  an outside belt running into an inside one, with its lane mapping same / left / right;
  picked: outside belts inside inserters pick from; mirror: the outside belts within the band
  upstream of those; heads: where that supply enters the band, each with `lanes {left, right}`
  = average items on the lane and `lane_rate`), `sources` (outside containers inside inserters
  pick from, outside inserters dropping in), `fluids` (pipes crossing), `outputs` (belts
  leaving, inserters dropping outside), `unsupported`. `dev_paste_feed {id, dx, dy}` → the same
  supply at the paste: the mirrored belts, each head fed at full belt rate on the lanes the
  original's carry (side-loads from loader-1x1s and infinity chests, as `dev_e2e_trunk` feeds
  its trunk), infinity chests / pipes for the other inputs, deleting infinity chests (behind a
  loader for belts) where it outputs; `made`, `heads`, `failed`. `dev_paste_power {x1, y1, x2,
  y2}` → the paste's poles kept to their own network (wires to outside poles cut) and, unless it
  holds a producer, a substation within wire reach of its pole nearest the edge with an
  electric-energy-interface beside it (`network_ok`). `dev_e2e_trunk {x, y, length, lanes, below?,
  clear_only?}` → the fake-Claude scenarios' fixture: cleared landfilled ground, a belt fed both
  lanes from infinity chests, script power (`ingame/scenarios.py`).
- `dev_speed {speed}` → game.speed 0.25..4 (test server only)
- `dev_survey {radius?=400, x?, y?}` → generates the chunks, then resources / trees / rocks / enemy
  spawners and worms / water around a point: counts and nearest (used to pick seeds, `seeds.md`)
- In-world measurements (green-science plan, Task 1; `tests_ingame/test_ingame_facts.py`): each
  `dev_measure_*` builds a rig by script in its own cleared, landfilled 32x32 slot from
  (-256, -256), on its own force `autopilot-measure` (the player force's research, statistics and
  networks untouched), with script power (electric-energy-interface + substation), infinity
  chests and loaders, and returns `{id}`: `dev_measure_inserter {inserter, from=chest|belt|
  belt_backed_up, to=chest|assembler}`, `dev_measure_belt {belt?, lanes?=2}`,
  `dev_measure_drill {into=chest|belt|furnace}`, `dev_measure_furnace {inserter?}`,
  `dev_measure_power {assemblers?=10}` (boiler + 2 engines, water from an infinity pipe),
  `dev_measure_lab {}`; `dev_measure_underground {name=underground-belt|pipe-to-ground}` answers at
  once (which pair distances connect). `dev_measure_read` → every rig's cumulative counters and the
  tick (read twice with `dev_run_ticks` between, divide); `dev_measure_clear` removes the rigs and
  resets the force.

`snapshot_gamedata.py` (run from `companion/` with the harness up, no run) writes every part of
`ap_dump {what: "prototypes"}` to `companion/tests/data/game-<version>.json`; run it once per game
version and commit the file.

The take-over, input and button commands go through `remote` interface `claude-autopilot-test`, which claude-autopilot adds
only when autopilot-devtools is active (never in a player's run; the companion flags extra mods in
a run's setup). There is no connected player on the server, so the run's player is index 0.

`Harness(devtools=False, base=..., rcon_port=..., game_port=...)` starts claude-autopilot alone (no
autopilot-devtools, no test character) on its own dir and ports, beside the normal harness; the
honesty suite uses it (RCON 27017, game 34199) to check the test interface is absent. The player's
ports 27015 / 34197 are refused.

## Map seed

Seed and map settings are chosen in `ingame/seeds.md`: seed 424242 with
`ingame/map-gen-settings.json` (300% starting area, no enemies within ~450 tiles). Override the
seed with `AUTOPILOT_MAP_SEED` or `harness.py start --seed N`.

## Screen control of the player's client (`ingame/desktop.py`)

For player-attached checks run by the controller on the player's own game (not the harness):
screenshots cropped to the Factorio window, clicks, moves, keys, typed text; refuses to act
without a Factorio window. See the module docstring.

## The test client and Steam (what needs the player)

The server runs from the Steam copy's binary without trouble (headless mode does not initialise
Steam). The graphical client does not: started directly it prints
`Initializing Steam API. / Steam requires game restart, restarting...` and exits; Steam logs a
`steam://run/427520//<our args>` request and, as Factorio is already running (the player's game),
starts nothing. This was not worked around. So by default the harness is **server-only**:
character-entity tests and logs work, screenshots and player-level tests (`LuaPlayer`, GUI, input)
do not, and the screenshot test skips.

To get the client, the player can install a standalone (factorio.com, non-Steam) build of the same
version and point `AUTOPILOT_FACTORIO_CLIENT_BIN` at its binary, then `start --client`. Its window
appears on the player's screen (1280x720, audio off). This path is untested.

`start --client` refuses the Steam binary outright: if the player's game were not running, Steam
would act on the relaunch request and start a Factorio the harness has no PID for.
