-- The honesty module: every check that makes an action a player's action (reach, inventory,
-- placement). Actions call these; they never re-implement a check. Reviewers read this file to
-- audit the whole mod.
--
-- `ctl` is always the run's CHARACTER entity (LuaEntity, type character), never the LuaPlayer:
-- the player's own inventory/reach read nil or "max uint" in map view (remote view), the
-- character's never do. Item counts are the character's MAIN inventory only (not guns, ammo,
-- armor, trash or the cursor).
--
-- ============================================================================== AUDIT LIST
-- Every place the mod changes the world other than through a player-path API, with the reason.
-- Keep this list complete: a new write to game state outside these lines is a review finding.
--
-- This list is the single allowlist of the static audit check (tests_lua/test_honesty_suite.py):
-- every line in control.lua and scripts/ that calls a world-changing API (create_entity, insert,
-- remove, teleport, set_recipe, research_queue =, destroy, spill_item_stack, walking_state =,
-- begin_crafting, build_from_cursor, ...; the test holds the full pattern list) ends with a
-- marker `-- audit: <key>[, <key>]` naming the item(s) below that cover it (1-31, G, P, R). The
-- test fails on such a line without a marker, on a key not listed here, and on a key whose item
-- does not name the line's file (an item in this file says "below"); an item no line points at
-- must say it "writes nothing" / "changes nothing".
--
--  1. actions/walk.lua: `character.walking_state = {walking, direction}` every tick, and
--     {walking = false} in stop(). The game's own walking (speed, collision) does the moving;
--     this is the state a player's movement keys set. Held states are reset by the game after one
--     tick, so it is re-asserted every tick (assumption check, item 2).
--  2. actions/mine.lua: `character.selected = target` / `character.update_selected_entity(p)`
--     each tick (what a player's mouse-over does), and `character.mining_state = {mining = true,
--     position}` each tick, {mining = false} in stop(). The game mines at the character's real
--     speed and puts the products in the inventory itself. Mining needs `selected == target` every
--     tick (assumption check, item 3). The selection itself is target.lua's select (shared with
--     pickup, item 7).
--  3. runner.lua / run.lua: `game.tick_paused`. Take over pauses the game until the companion
--     starts the run; then the run option pause_while_thinking (ap_start) decides: false (the
--     companion's default, the player's decision of 2026-12-09) leaves the game running between
--     commands as well, so the factory works while Claude thinks and the character stands still
--     (every command's stop clears what it set); true pauses it whenever no command runs (on the
--     tick a command ends or yields) and unpauses it while one runs. Take back and the run's end
--     unpause. Not a world change a player makes: it only stops or starts time. Without the
--     pause, a yielded command is not driven, and runner.lua's halt sets the character's
--     `walking_state = {walking = false}` / `mining_state = {mining = false}` (what releasing the
--     movement and mine keys does; a character with no player keeps the last written state), and
--     in a car `riding_state = {braking}` (the brake key: a car keeps the last riding state).
--  4. actions/place.lua, the checked fallback (no player attached: the test server; or the player
--     has the map open; or the cursor holds an item with data that can't be put back exactly; or
--     an underground belt with a type, input / output: the cursor can't choose the end):
--     after can_place passed, `surface.create_entity{name, position, direction, force,
--     raise_built = true, type (underground belts' end, when given), fast_replace = <an entity of
--     the same fast_replaceable_group is at the spot>, character = c}` (with `character` the replaced entity's item goes back to the
--     character, as for a player); only when it returned an entity, `take_items(item, 1)`; then
--     `pick_up_ground_items` (below). Known differences from a player's build
--     (2026-12-08-placement-results.md (docs/archive, git history)): `script_raised_built` fires
--     instead of `on_pre_build` + `on_built_entity` (mods listening only to on_built_entity don't
--     see it); no `last_user`; no undo-queue entry; no build sound. create_entity itself checks
--     nothing (collision, reach, inventory): can_place is the whole check.
--  5. pick_up_ground_items below (place's fallback only): items on the ground under the new
--     building go into the character's main inventory (`inventory.insert(stack)`, then the
--     item-entity is destroyed, or its stack count reduced by what went in). A player's build does
--     this itself (measured on the player's client); create_entity leaves them under the building.
--     What doesn't fit stays on the ground and is reported; nothing is deleted that didn't go in.
--  6. take_items / give_items below: move items out of / into the character's main inventory.
--     Used only for what a player's action moves (an item consumed by a build, items picked up);
--     give_items returns what did not fit, it never spills or deletes silently.
--  7. actions/pickup.lua: `selected` / `mining_state` exactly as mine (item 2), on a building of
--     the character's force within reach_pickup. The game mines it at its real mining time and
--     moves the building's item and contents into the character itself; the mod moves nothing.
--  8. actions/transfer.lua (insert / take), through insert_into / take_from below. There is no
--     player-path API for a player's inventory transfer (ctrl-click, a cursor click on a
--     building), so these are script transfers, all made at once in the command's start (they
--     work while paused; a player's transfer is instant too: ticks = 0):
--     insert: `entity.insert{name, count}` (the game picks the inventory as for a player: fuel
--     into fuel, ore into the furnace's input, only recipe ingredients into an assembler,
--     only ammo its guns fire into a turret's or vehicle's ammo slots (entity_inventories'
--     ammo class: turret_ammo, car_ammo, artillery_*_ammo, spider_ammo, the slots a player
--     fills by hand); it refuses what the building doesn't take); then, as a player's click stops at the stack size
--     (a stone furnace's one input slot: 50 iron ore by hand, 70 by entity.insert), what is above
--     slots x stack size in any of its inventories is removed again (`inventory.remove`); then
--     `take_items` of exactly what stayed in.
--     take: `character main inventory.insert{name, count, quality}` first, then
--     `building inventory.remove{name, count, quality}` of exactly what went in (an item's extra
--     data such as spoilage is not carried over: none of the early-game items have any).
--     Only on a building of the character's force, after reach_entity (the game's
--     can_reach_entity, as when a player opens it). Nothing goes on the ground; the sums of
--     character + building are equal before and after (tests). service.lua (item 20) runs the
--     same insert / take start, for one target per game tick.
--  9. actions/configure.lua, recipe: `entity.set_recipe(name)` on an assembling machine of the
--     character's force within reach_entity, after machine_recipe below passed (set_recipe itself
--     checks nothing: on 2.1.25 it put iron-plate (smelting) on an assembling-machine-1 whose
--     categories are crafting / advanced-crafting / parameters). It is the change a player's
--     recipe pick makes. On 2.1.25 it returns the items it removed from the machine (ingredients
--     and products the new recipe can't use: [{name, quality, count}], measured; ingredients the
--     new recipe also uses stay in the machine) and they are gone from the machine, so the mod
--     gives exactly those to the character (`give_items`). recipe_change_items + fits refuse
--     first when they would not fit; anything that still does not fit is spilled at the
--     character's feet (`spill`, below) and reported, never deleted. Works while paused.
-- 10. actions/configure.lua, rotate: `entity.rotate{reverse, by_player}` on a building of the
--     character's force within reach_entity (what a player's R / shift+R does; by_player = the
--     run's player when attached, so the game raises on_player_rotated_entity as for a player).
--     The game decides whether it turns (an assembler without fluid boxes says rotatable but
--     refuses; a furnace too): false -> blocked, nothing changed. With a player attached it runs
--     in the command's first tick (as place's player path: the player-path calls are not trusted
--     while paused); without one at once.
-- 11. actions/research.lua: `force.research_queue = {...}` (the queue a player edits in the
--     technology screen; the first entry is the current research). Only after research_check
--     below passed for every entry in order. Research progresses only in labs with science packs
--     and power; setting it changes nothing else. Works while paused (measured).
-- 12. events.lua reads only (on_research_finished, on_built_entity / script_raised_built,
--     on_entity_died, on_entity_damaged by an enemy force (attacked, and its counters),
--     player.get_alerts, and on its periodic checks the force's electric networks'
--     flow_last_tick (power_low) and the enemy spawners' chunk pollution
--     (pollution_at_spawner)); it changes nothing. So does watch.lua (resources_charted,
--     enemies_charted, pollution_near_spawners: on_chunk_charted, on_biter_base_built,
--     on_entity_died, and find_entities_filtered / get_pollution reads of charted chunks). So does defences.lua
--     (defences_low: find_entities_filtered of the force's turrets, their ammo inventory, fluidbox
--     and energy buffer). So does machines.lua (machines_down, power_short: find_entities_filtered of the force's machines, their status, the networks' flow_last_tick; depletion.lua, resources_low: the resources in the force's drills' mining areas, a player sees their amounts by hovering). So does contamination.lua (belt_contaminated, area_status's
--     contaminated: find_entities_filtered of the force's inserters, their pickup / drop targets,
--     the belts' neighbours and transport-line contents, machine recipes). So does belts.lua /
--     belt_line.lua (ap_belt_line, and contamination's lane reading: belt_neighbours, transport
--     lines, find_entities_filtered of inserters and the tile in front of a line's end, the
--     force's sight; one read, no writes; a belt beyond 64 tiles only in a charted chunk the
--     force watches now: chunk_watched below, is_chunk_visible or a working radar's coverage).
--     belt_flow.lua (belt_line's measured flow) reads one belt's transport lines item by item
--     every 2 ticks and writes only its own mod storage (storage.belt_flow: probes, samples).
--     surfaces.lua / watch.lua / events.lua read every surface the force has buildings on (nauvis, a
--     landed planet, a platform) the same way, and the commands' optional `surface` argument reads
--     another such surface in remote view (the same sight rules: its charted ground and the force's
--     own buildings); a surface with none of the force's buildings is refused. None of it writes.
-- 13. actions/place_line.lua writes nothing itself: it runs walk.lua's steps (item 1: the
--     character walks at walking speed along a path the game finds, never teleported) until the
--     next tile is within build reach and the character is not standing on it (in_the_way below),
--     then place.lua's start / tick for that one tile (item 4, or the player path), at most one
--     tile per game tick. Every check is place's (can_place), made again for each tile. Its
--     underground-pipe plan only reads (ground_allows below, find_entities_filtered).
-- 14. actions/build_plan.lua writes nothing itself, exactly as place_line (item 13): walk.lua's
--     steps to a stance beside the next entity when it is out of build reach or under the
--     character, then place.lua's start / tick for that one entity (item 4, or the player path),
--     at most one entity per game tick, every check place's (can_place), made per entity. Its
--     lines are planned by place_line's own planner (reads only); its item check reads the
--     character's main inventory (item_count) before anything is built; skip_built only reads
--     (find_entities_filtered for the force's own building at the planned spot). An entry's
--     recipe is set by configure.lua's own start (item 9: its reach, recipe and room checks, its
--     set_recipe), right after that entity is placed or, for one already built, once the
--     character has walked within reach of it. An entry's module_items go in the same way
--     through settings.fill (item 22: reach, the main inventory, the game's own check).
-- 15. actions/wait.lua writes nothing at all: the game runs for it (item 3: the runner unpauses
--     a paused game) and it
--     only reads, once per tick, what it watches (the character's item count, a building's
--     output count or status, a technology's researched flag). The character is left as it is
--     (no walking / mining / selection state is set), so a player standing still is all it is;
--     the player's machines, research and the character's own crafting queue run meanwhile
--     (its crafted / queue_empty conditions read the queue through crafting.lua, item R).
-- 16. actions/mine_area.lua writes nothing itself: for each tree or rock in the area that the
--     force can see (sight below), nearest first, it runs walk.lua's steps (item 1: walking speed,
--     never teleported) until the target is within hand-mining reach (reach_mine below), then
--     mine.lua's start / tick for that one target (item 2: selected and mining_state every tick,
--     reach checked every tick, the game's own mining time). Its room check (fits,
--     pickup_items below) only reads.
-- 17. actions/pickup_many.lua writes nothing itself: for each building of the list (all checked
--     first with pickup.lua's refusal: the character's force, minable), nearest first, walk.lua's
--     steps (item 1) until it is within reach_pickup below, then pickup.lua's start / tick for
--     that one building (item 7: its inventory check, selected and mining_state every tick, the
--     building's real mining time; the game moves the building and its contents).
-- 18. checkpoint.lua: `game.server_save(name)` for ap_save, only under an "autopilot-" name
--     (letters, digits, - and _: never one of the player's own saves) and only in a multiplayer
--     game. It saves the game; changes nothing in the world, and does not unpause it.
-- 19. checkpoint.lua: `game.speed` for ap_speed, the controller's game speed (0.25..4), never one
--     of Claude's tools. Every action still takes its game ticks; only wall time changes.
-- 20. actions/service.lua writes nothing itself: walk.lua's steps (item 1: walking speed along
--     the game's path, never teleported) to each stance, then transfer.lua's insert / take
--     start for one target per game tick (item 8, with its reach check at that tick, the
--     per-item rules and the stack-size cap, through insert_into / take_from below). Its target
--     checks (the character's force and surface, inventories), its stance grouping (box
--     distances, reach_entity) and its look at what a building holds (upto, nothing to take)
--     only read.
-- 21. actions/equip.lua (equip / unequip): the moves of the inventory screen between the
--     character's main inventory and its armor, gun and ammo slots, all at once in the command's
--     start (instant, as a click is; they work while paused). Armor moves whole with the game's
--     stack calls (`transfer_stack` into an empty slot, `swap_stack` with an occupied one,
--     `transfer_stack` out into an empty main stack), so it keeps its equipment grid; a gun and
--     ammunition move by count: `inventory.remove` from main and `set_stack` on the slot (the
--     stack calls move a whole stack only; a main stack holds several guns), a gun or ammo item
--     taken off goes back by `inventory.insert` and `clear`, the old ammunition of that slot first
--     `inventory.insert`ed into main (everything put back when it does not fit). Only the
--     character's own inventories, only items it holds, only slots of that kind (an ammo slot
--     whose gun fires the ammunition's category). The sums of main + slots are equal before and
--     after (tests). Nothing goes on the ground. scripts/equipment.lua only reads. Armor slots
--     were not reachable before: item counts cover the main inventory only (item_count).
-- 22. actions/settings.lua (set_filters, set_splitter, set_requests, insert_modules,
--     remove_modules): the clicks of a building's window, all at once in the command's start
--     (instant, as clicks are). Settings: `entity.set_filter`, `inserter_filter_mode`,
--     `storage_filter`, `splitter_filter`, `splitter_input_priority`, `splitter_output_priority`,
--     `request_from_buffers`, and the first logistic section's `add_section`, `clear_slot`,
--     `set_slot`, on a building of the character's force within reach_entity; no item is
--     involved. Settings only (filters, splitter, requests) also from remote view: Factorio 2.0
--     opens a building's window from the map on any surface of the force and changes its
--     settings there (requests set on Nauvis from Vulcanus), never moving items; so out of reach
--     or on another surface (`surface`) they apply when the building's chunk is charted
--     (honesty.sight), else blocked / uncharted. Modules move items: within reach only. Modules: `take_items` from the character's main inventory and `insert` into the
--     machine's module inventory (the game's own check decides: productivity limits by machine
--     and recipe, module slots; what does not go in is `give_items` back); `remove` out of the
--     module inventory and `give_items` into main (refused first when it does not fit). Nothing
--     is created, lost or spilled: main + module slots stay equal (tests). Reads
--     (settings.read, shown by ap_entity) write nothing. settings.fill (the area insert, item
--     31, and build_plan's module_items, item 14) makes the same moves for one machine within
--     reach_entity: with replace, lower-tier modules of the same category are `remove`d and
--     given to main first (only when they fit), and put back when the new module does not go
--     in. scripts/module_slots.lua only reads (module slots, contents, the allowed rule).
-- 26. actions/circuit.lua (wire, set_circuit, set_combinator): the wires a player draws by hand and
--     the clicks of a building's circuit window, all at once in the command's start (instant, as
--     clicks are), on buildings of the character's force within reach_entity (both ends of a wire).
--     Wires: `connector.connect_to(other, true, defines.wire_origin.player)` only when the game's
--     own `can_wire_reach` says the wire reaches (the same limit as a pole's wire), and
--     `disconnect_from` of a player's wire; a red / green wire is a free spawnable of the cursor
--     in 2.x (never in an inventory), so no item is taken. Settings: `get_or_create_control_behavior`
--     (what opening the window does) and its `circuit_condition`, `logistic_condition`,
--     `circuit_enable_disable`, `connect_to_logistic_network`, read / set flags, `parameters` of
--     a combinator, a constant combinator's section (`add_section`, `set_slot`, `clear_slot`,
--     `enabled`). Nothing is set out of reach; no item is involved. Reads (circuit.read, shown by
--     ap_circuit) write nothing.
-- 27. actions/belt_clear.lua, through take_from_belt below: a player holding the pick-up key (F)
--     while walking along a belt picks the items off it into the main inventory. For each belt of
--     the character's force within reach_entity (the game's can_reach_entity, checked at the tick
--     of the pick), per transport line and item: `character main inventory.insert{name, count,
--     quality}` first, then `transport_line.remove_item{name, count, quality}` of exactly what
--     went in (what did not go in stays on the belt and the action ends blocked inventory_full).
--     One belt holding items per TICKS_PER_BELT game ticks (a tile walked at the character's
--     running speed). Nothing goes on the ground or is lost: belt + character sums are equal
--     before and after (tests). Belts out of reach are only counted.
-- 28. actions/ride.lua (ride, and walk_to's car mode): a player's enter key, driving keys and train
--     window. Getting in: `vehicle.set_driver(character)` only when the character is within its
--     prototype's enter_vehicle_distance of the vehicle's box (the walk there is walk.lua's, item
--     1), the vehicle of the character's force and without a driver; getting out:
--     `character.driving = false` (the game puts the character beside the vehicle where there is
--     room). A car: `character.riding_state = {acceleration, direction}` every tick (accelerate /
--     brake / reverse, left / straight / right: the keys a player holds); the game's physics
--     moves it (fuel, speed, collisions with what it hits). A train: its schedule's `add_record`
--     of one temporary stop (passenger_not_present) before its current record, `go_to_station`
--     and `manual_mode = false`, the clicks of a player who boards and picks a station on the
--     map; the train drives by the game's rules. Undone when the ride ends without arriving
--     (`remove_record` of that stop, `manual_mode`, `go_to_station` of the record it had); a
--     train that was manual is set back to manual at the station. Nothing is created or moved
--     by the mod.
-- 29. actions/pave.lua: a player laying floor tiles from the cursor (stone brick, concrete): one
--     tile per game tick, each within the character's build_distance of the tile (box distance;
--     walk.lua's steps, item 1, bring the rest in reach). `surface.set_tiles{one tile}` (correct
--     tiles, abort_on_collision, raise_event, the run's player) only on ground the item's
--     placement condition allows (not water) and not already as fast to walk on; then
--     `take_items(item, 1)` once the tile is there, and the floor it replaced (a stone path under
--     concrete) back as its mined item (`give_items`, refused first when it would not fit). The
--     game keeps the ground below as the hidden tile. Known difference from a player's build:
--     script_raised_set_tiles fires instead of on_player_built_tile.
-- 31. actions/module_area.lua (insert_modules_area) writes nothing itself: for each machine of
--     the force in the area, nearest first, walk.lua's steps (item 1: walking speed, never
--     teleported) until it is within reach_entity, then settings.fill (item 22: the module
--     moves of the machine's window, from the main inventory only). Its candidate checks (the
--     module inventory's can_insert, module_slots.allowed, what a machine holds) only read.
-- 30. actions/blueprints.lua (blueprint_store, blueprint_remove): the component library a player
--     keeps in a blueprint book. Blueprint and blueprint-book items are free spawnables in 2.x
--     (the shortcut bar hands them out; they hold no items and place nothing), so
--     `inventory.insert{name = "blueprint-book" | "blueprint", count = 1}` into the character's
--     main inventory (only when a slot is free) or into the book adds nothing a player could not
--     have. Then what a player's blueprint editing does: `label`, `set_blueprint_entities` (an
--     entity's module requests as its `items` insert plan, as a blueprint of a machine with
--     modules carries them),
--     `blueprint_description`, `preview_icons` of that blueprint, and `clear()` of a blueprint
--     the player throws away. No entity, item or tile of the world changes; blueprint_place
--     places through build_plan_ghosts (item G).
--  G. Ghosts and deconstruction orders (ghosts.lua, driven by actions/ghost_actions.lua,
--     actions/build_plan_ghosts.lua, build_plan's as_ghosts and actions/blueprints.lua's
--     blueprint_place): the build and deconstruction
--     orders a player gives with the cursor and the planner, from anywhere the force's map is
--     charted (remote view: no reach, no item needed; ghosts are orders, robots do the work).
--     `surface.create_entity{name = "entity-ghost", inner_name, position, direction, force,
--     player, type (an underground belt's end), raise_built}` only after the game's own
--     `can_place_entity` of the entity (build_check_type manual_ghost, what the cursor's ghost
--     shows) passed and the ground is charted; with `player` the game sets last_user and the
--     undo entry as for a player's ghost. The same on a space platform of the force (`spec.surface`:
--     remote view shows its whole surface; the platform's hub builds the ghosts from its own
--     inventory), and `create_entity{name = "tile-ghost", inner_name}` for a platform's
--     foundation after `can_place_entity` of the tile ghost passed. `ghost.set_recipe(recipe)` on an assembling machine's
--     ghost after honesty.machine_recipe passed (researched, the machine's categories: what its
--     window offers). `ghost.insert_plan = {...}`: a ghost's module requests (what a blueprint
--     with modules, or modules dropped on a ghost, give it), only modules module_slots.allowed
--     lets into that machine and recipe, at most its slots; robots bring them when they build
--     it. `create_entity{name = "item-request-proxy", target, modules}` for a built machine of
--     the force lacking a plan's modules (what pasting a blueprint with modules over it makes),
--     only into its free module slots, only allowed modules, never when a request already
--     targets it; robots deliver them from the network's storage. `entity.order_deconstruction(force, player)` and
--     `entity.cancel_deconstruction(force, player)` on the force's own buildings and on trees and
--     rocks in charted chunks (what the deconstruction planner marks; never a ghost, resource or
--     enemy), at most 500 per call, areas at most 64 tiles per side; `ghost.destroy()` on the
--     force's ghosts in charted chunks (the planner's removal of a ghost; cancel_ghosts). Nothing
--     is built, mined or moved by the mod: robots do it from the network's storage.
--     The upgrade planner (actions/upgrade.lua robots = true): `entity.order_upgrade{target,
--     force, player}` on the force's buildings named `from` in a charted area of any surface of
--     the force, after the same checks as the hand upgrade (same fast_replaceable_group, `to`
--     unlocked), at most 500 per call; robots bring `to` from the network and return the old
--     building. blueprint_place takes a surface too (remote view pastes blueprints anywhere the
--     map shows). From a platform's hub (runner.IN_HUB) a player still has remote view: ghosts,
--     blueprints, the deconstruction and upgrade planners and building settings are allowed
--     there; building, mining or walking by hand are not.
-- 23. actions/trains.lua (set_train_stop, set_schedule): the clicks of a train stop's window and of
--     a train's window, all at once in the command's start (instant), on a train stop or a
--     locomotive of the character's force within reach_entity; no item is involved. Stop:
--     `backer_name` (its name), `trains_limit`. Train: the schedule's `clear_records`,
--     `add_record{station, wait_conditions}` (the train window's schedule list),
--     `go_to_station`, and `manual_mode` (the manual / automatic switch). Nothing is created,
--     lost or moved; a train that gets a schedule drives by the game's own pathfinder. Rails,
--     rail signals, train stops and rolling stock are placed by place / build_plan (items 4 and
--     P: rail pieces and rolling stock use create_entity like any entity; rails.lua only
--     computes snapping). Reads (scripts/trains.lua: trains.read, ap_trains, the train_stuck
--     alert) write nothing; trains.lua's `train_manager.get_trains` / `get_train_stops` and
--     train fields are reads.
-- 24. actions/space.lua (rocket_silo, platform_create, platform_schedule, platform_requests,
--     landing_pad_requests, platform_build): the clicks of a rocket silo's window, the space
--     platforms window and a hub's or landing pad's window. Instant, in the command's start; the
--     silo and pad actions only within reach_entity of the character, the platform ones from
--     anywhere (that GUI opens from the map). Silo: `send_to_orbit_automatically` and
--     `use_transitional_requests` (its checkboxes); the cargo slot is the silo's own
--     rocket_silo_rocket inventory, filled with `insert` from the character's inventory
--     (honesty.take_items) and emptied with `remove` back into it (honesty.give_items), nothing
--     created or lost; `launch_rocket{destination = orbit}` (its Launch button) only when the
--     silo's status is rocket_ready, the rocket then flies by the game's own rules. Platform:
--     `force.create_space_platform` (the New platform button: it makes the platform wait for a
--     starter pack, the item is still launched in a rocket's cargo and the game builds the hub
--     when it arrives; never `apply_starter_pack`), the schedule's `clear_records`, `add_record`
--     (a stop with its wait conditions and unloading flag), `go_to_station` and `paused` (the
--     pause button); only for space locations the force has unlocked. Requests: the first manual
--     logistic section of a hub or pad (`add_section`, `clear_slot`, `set_slot`, as
--     requester chests, item 22) and the hub's `request_missing_construction_materials`.
--     platform_build places ghosts only (item G: ghosts.place / ghosts.place_tile with the
--     platform's surface): the platform's hub builds them from its inventory by the game's rules.
--     Reads (scripts/space.lua: space.silos, space.platforms, space.pads, the ap_rocket_silos /
--     ap_platforms / ap_landing_pad commands and the platform_trouble and rocket_ready alerts)
--     write nothing; space.lua's `force.platforms`, `platform.hub`, `get_schedule`, `get_records`,
--     `get_logistic_sections` and surface counts are reads.
--     Travel, actions/space_travel.lua (ride_rocket, drop_to_planet), measured on 2.1.25: riding
--     up is the player's enter key by a silo whose rocket stands ready, the platform picked in
--     the silo's window and Launch: `silo.launch_rocket({type = station, station = hub},
--     character)`, the API's own form of the player's launch with the character aboard, only
--     when the silo's status is rocket_ready, the character within its prototype's
--     enter_vehicle_distance of the silo's box (as entering a vehicle, item 28), the force's
--     unlock_travel_to_space_platforms set (the game locks player travel until then) and the
--     hub of a built platform stopped over the silo's planet (the window offers only those).
--     The game flies the rocket and its cargo pod (~2000 ticks) and seats the character in the
--     hub with its inventory; nothing is created, moved or given by the mod. In the hub the
--     runner refuses what a player cannot do there (runner.IN_HUB: walking, mining, building by
--     hand, ...; in a flight only wait). Dropping is the hub window's drop-to-planet button:
--     `player.land_on_planet()`, only from a hub whose platform is stopped over a planet; the
--     game sends the cargo pod down to the planet's cargo landing pad, else to the ground, and
--     the character keeps what it carries (items from the hub only by take, item 6). The test
--     server's player-less character cannot leave a hub by any script call, so there devtools'
--     drop_test_character (test tooling, not this mod) stands in for the button.
-- 25. Combat and the armor grid (numbered 25: 24 is taken by the rocket / platform lane; the merge
--     keeps both). combat.lua (the gun), actions/combat.lua (shoot, attack_base, use_item), the
--     runner's automatic self-defence, and actions/grid.lua (grid_insert, grid_remove).
--     Shooting (shoot, attack_base and the self-defence) is the player's shoot-enemy key
--     (Space) aimed at the target: `character.shooting_state = {state = shooting_enemies,
--     position = the target's position}` every tick it fires (not_shooting to let go); the game
--     aims at the enemy nearest that position (measured on 2.1.25: a spawner aimed at was hit
--     with a worm nearer the character). No `character.selected` is written: with a player
--     attached the selection is that player's cursor. And `character.selected_gun_index` to a
--     gun slot of the character's own that holds ammunition the gun fires (the Q key). The game
--     applies the gun's range, reloading from the ammo slot, ammunition use and damage; the mod
--     never damages, kills or creates anything. Only the enemy force's entities (units, worms,
--     spawners) the character can see (within 40 tiles of it or in a charted chunk,
--     honesty.sight) are aimed at, units in range before worms and spawners; attack_base walks
--     with walk.lua's steps (item 1: walking speed, the game's path) and writes nothing else.
--     The self-defence fires only after an enemy hit the character or while a visible enemy
--     unit is within the gun's range, only at enemies within the gun's range (never a
--     spawner); it never walks.
--     use_item calls `stack.use_capsule(character, position)` on a
--     capsule stack of the main inventory (the capsule use of hands: raw fish heal the character,
--     a grenade is thrown at a position within its range and cooldown; only items of type
--     capsule); when the game leaves the item in the stack, one is `inventory.remove`d (the use
--     consumes it). grid_insert / grid_remove are the armor window's moves: `grid.put{name,
--     position?, quality}` of the equipment an item places (`place_as_equipment_result`) with
--     one such item `inventory.remove`d from the main inventory (the put is taken back when the
--     remove fails), `grid.take{equipment}` with the item returned by `inventory.insert` (refused
--     first when it does not fit). Only the worn armor's grid and the character's main
--     inventory: sums of main + grid items stay equal (tests). scripts/bases.lua (ap_enemies,
--     the enemy_base_near alert) reads only what the force charted or the character sees.
--     scripts/rating.lua (ap_enemies {defence}, defence_outgunned, evolution_tier,
--     nest_absorbing_pollution) reads the force's own turrets, walls and research bonuses, the
--     evolution factor, prototypes (data-final-fixes.lua's mod-data: weapon damage) and charted
--     spawners and worms; it changes nothing.
--     scripts/danger.lua (walk_to's enemy zones: detours, refusals, the unarmed warning; place's
--     in_worm_range refusal: the worms and enemy turrets whose range reaches the spot) reads
--     only the enemy forces' spawners, worms and turrets in chunks the force has charted (sight
--     below) and prototypes' attack ranges; it writes mod storage only (storage.danger).
-- 32. actions/repair.lua (repair): a scripted stand-in for a player holding the repair click on a
--     damaged building of the force, within reach_entity (walk.lua's steps, item 1, bring it in
--     reach), at the game's speed and the game's durability cost. Each tick: `entity.health`
--     rises by d x the pack's speed (LuaItemPrototype.speed: 2 for repair-pack) x the building's
--     repair_speed_modifier (2 for stone walls, 1 for most), where d = 1 durability a tick (less
--     on the last tick: only what the missing health needs), and `drain_durability(d)` takes d
--     from the first repair-pack stack of the main inventory (a pack used up is gone, as in the
--     game). Sources: lua-api RepairToolPrototype::speed ("Entity health repaired per used
--     durability ... multiplied by the EntityWithHealthPrototype::repair_speed_modifier"), the
--     wiki's Repair pack page (600 health a pack, 2 per durability); 1 durability a tick is the
--     rate consistent with reported repair times (the API states none). The mod applies the rule
--     itself because the scripted character's `repair_state` does nothing: measured on 2.1.25 a
--     character with no player ignores it (reads back false), and the player's own character
--     driven by the script was never repaired by it. `repair_state = {repairing = true, position}`
--     is still written each tick (the animation a player sees) and `{repairing = false}` lets go.
--     scripts/damaged.lua (the buildings_damaged alert, damaged rows of area_status and of the
--     defence rating's sites) reads the force's turrets, walls and gates and their health only.
--  P. Player-path APIs, listed so the audit is complete, not exceptions: actions/place.lua's player
--     path (the run's player attached and in character view) moves the item's stack from the
--     inventory into `player.cursor_stack` (`transfer_stack`), calls `can_build_from_cursor` and
--     `build_from_cursor` (a player's click: the game consumes the item, fast-replaces, picks up
--     ground items, fires on_built_entity, sets last_user and the undo entry), then
--     `clear_cursor` and `transfer_stack` put the cursor back exactly as it was (and
--     `cursor_ghost`). build_from_cursor does NOT check reach (built at box 19.1 from a script):
--     can_place's reach check is what keeps it a player's build. can_build_from_cursor /
--     build_from_cursor refuse while game.tick_paused is true (player's client, 2026-12-08), so
--     the player path builds in the command's first running tick, after can_place passed at
--     start; nothing is touched before then.
--     actions/craft.lua calls
--     `character.begin_crafting{recipe, count, silent = true}` (craft) and
--     `character.cancel_crafting{index, count}` (a blocking craft's own crafts when it is
--     interrupted, and craft_cancel's crafts from the queue's tail), the calls behind a player's
--     click in the crafting menu and on a queue slot. The game takes the ingredients,
--     auto-queues intermediates, crafts at the character's crafting speed and gives the
--     ingredients back on cancel; the mod moves no item itself. A background craft (wait false)
--     only queues: the game works the queue at its own speed while later actions run, as a
--     player's queue works while they walk; nothing but craft_cancel, the player and the game
--     touches it after that. `recipe_available` / `craft_shortfall` below are the checks before
--     it.
--  R. Not world changes: construction.lua (ap_network, observe_self's personal_network and the
--     construction_stalled alert: the force's logistic networks, cells, robots, network contents,
--     ghosts and deconstruction orders, find_logistic_networks_by_construction_area; reads only,
--     the alert keeps its own mod storage); logistics.lua (network {logistics, targets, ready},
--     logistics_short, robots_short, storage_full, coverage_gap: the force's own buildings, the
--     requests and contents of its requester / buffer chests (what their windows show), its
--     storage chests' free slots, its roboports' charging queues, its networks' robots and
--     contents, on_post_entity_died's ghost of its own destroyed buildings, and the defence
--     rating; the target stock list is the agent's own, mod storage only, read by nothing in
--     the world; nothing else is written); observe.lua (find_entities_filtered, reads; ap_entity, ap_data,
--     ap_production and ap_dump read an entity, prototypes (ap_dump: every recipe, item,
--     placeable entity and technology, with the force's enabled / researched flags) and the
--     force's production statistics; ap_area_status, ap_power, ap_pollution, ap_tiles and
--     ap_finished read the force's buildings (status, recipe, inventories, belt transport
--     lines, products_finished), electric networks (flow_last_tick, network statistics), chunk
--     pollution, enemy spawners, tiles (find_tiles_filtered), resources and cliffs (ap_overview reads only the machine sweep's storage); it builds
--     plain reply tables whose fields share names with world fields, e.g. out.direction), the GUI (gui.lua: the mod's own GUI elements, created
--     and destroyed; its status lines show panel.lua's storage.panel: Claude's goal (ap_goal),
--     the current command's kind and why (ap_act's display-only why), the companion's
--     thinking seconds (ap_poll's thinking_s) and the objective's rate target (ap_poll's
--     objective_rate) with the last measured rate (storage.panel.rate), mod storage only, read
--     by no observation or action; its progress row reads the force's item production
--     statistics for the objective's item (get_flow_count, the 1-minute window, at most once
--     per 5 game seconds); the window's minimised / objective-expanded view per player is
--     storage.gui, mod storage only; the "Add for Claude" notes the player types are notes.lua's storage.notes, mod storage only, handed to the companion by ap_poll),ap_setup's lineage id (kept in the mod's own storage, as storage.run;
--     not the world), the devtools mod (test-only, never active in a player's run). Changes
--     nothing in the world. Read-only, but restricted to what the player could see: every
--     observation that reveals world content other than the force's own buildings (scan,
--     tiles, pollution and its spawners, entity, events' pollution_at_spawner) keeps only what
--     stands in chunks the run's force has charted (honesty.sight / visible / charted_area
--     below, "what the map shows") and counts the rest only as uncharted chunks; the force's own
--     buildings are always visible (area_status, power, finished read only those).
--     ap_entity reads within 64 tiles of the character, or farther only in a charted chunk the
--     force watches now (chunk_watched below: radar coverage, as belt_line), with remote =
--     "radar"; a unit_number is looked up among the force's own buildings on the surface
--     (target.own_by_unit_number: find_entities_filtered by force, a read) and its refusal
--     names the position only of what the force sees (its own, or in a charted chunk).
--     Belt lookups by position (belt_line, belt_clear) snap to the only belt within 1.5 tiles
--     and list the nearest visible belts when none is there (belts.near: reads).
--     supply.lua (ap_supply, ap_bottlenecks, and watch.lua's supply_short tracker) reads the
--     force's own machines, inserters and belts (status, recipe, crafting speed, inventories,
--     mining target, an inserter's pickup / drop targets, belt transport lines), recipe and entity
--     prototypes (energy, amounts, crafting / mining / belt / rotation speeds), the force's
--     recipes' `enabled` flags and its 1-minute item production statistics (get_flow_count); it
--     builds plain reply tables and writes only the tracker's own mod storage (storage.watch.supply:
--     per machine, since when it has been starved on which item). Every figure is one a player
--     reads from the machine's tooltip, the production window or Factoriopedia.
--     trace.lua (ap_trace) reads the same as supply.lua near a place (and labs, the current
--     research's packs, products_finished, the fluid statistics); it writes only mod storage
--     (storage.trace_seen: each machine's last products_finished, and belt_flow.lua's probes).
--     efficiency.lua (ap_efficiency, and the sampling of areas asked about) reads the same: the
--     force's machines' status, recipe and crafting speed, the items on the lanes of belt tiles at
--     an area's edge, belt and recipe prototypes; it writes only its own mod storage
--     (storage.efficiency: summed samples per area).
--     test_chart_mark below writes mod storage only (the test interface's charted marks).
--     map.lua (ap_map, the map view) reads the charted chunks' resources, enemy spawners and
--     worms (find_entities_filtered per chunk, only chunks the force has charted: sight below)
--     and the force's own buildings, and builds plain reply tables (fields such as amount);
--     it writes mod storage only (storage.map_cache: what each charted chunk held when read,
--     marked stale on on_chunk_charted, forgotten for the test interface's marks), nothing in
--     the world. runner.lua's death state (runner.dead, runner.corpses: the player's
--     ticks_to_respawn, the character-corpses at the run's death places and what they hold)
--     reads only; storage.run_deaths (where the run's character died) and storage.test_respawn
--     (devtools' respawn emulation, test server only) are mod storage.
--     The facts for design read only: ap_world_context (observe.world_context: the force's own
--     belts' transport lines and its poles' electric networks, flow_last_tick; nothing of
--     another force), ap_can_place (observe.can_place: surface.can_place_entity with
--     build_check_type manual, a query that places nothing, asked only for positions whose
--     ground lies wholly in charted chunks; else `uncharted` without asking; a refusal names a
--     blocker only when sight shows it) and ap_ore_tiles (map.lua's ore_tiles:
--     find_entities_filtered over the charted chunks of the area only, the rest counted as
--     uncharted chunks).
--     crafting.lua (the character's crafting queue, watched: what finished, a queue the game
--     holds because the inventory is full, the time left at the character's speed) reads the
--     queue and writes only mod storage (storage.craft_watch).
-- ==============================================================================

local rails = require("scripts.rails")

local honesty = {}

local function prototype_of(entity_name)
  local ok, p = pcall(function() return prototypes.entity[entity_name] end)
  if ok then return p end
  return nil
end

local function recipe_of(ctl, name)
  local ok, r = pcall(function() return ctl.force.recipes[name] end)
  if ok then return r end
  return nil
end

-- Distance from point p to the nearest point of box (0 inside).
function honesty.box_distance(p, box)
  local lt, rb = box.left_top, box.right_bottom
  local dx = math.max(lt.x - p.x, 0, p.x - rb.x)
  local dy = math.max(lt.y - p.y, 0, p.y - rb.y)
  return math.sqrt(dx * dx + dy * dy)
end

local function sideways(direction)
  local d = defines.direction
  return direction == d.east or direction == d.west
end

-- The prototype's collision box turned to `direction` (north/east/south/west), around (0, 0).
local function rotated_box(box, direction)
  local a, b = box.left_top.x, box.left_top.y
  local c, d = box.right_bottom.x, box.right_bottom.y
  local dir = defines.direction
  if direction == dir.east then      -- (x, y) -> (-y, x)
    return {left_top = {x = -d, y = a}, right_bottom = {x = -b, y = c}}
  elseif direction == dir.south then -- (x, y) -> (-x, -y)
    return {left_top = {x = -c, y = -d}, right_bottom = {x = -a, y = -b}}
  elseif direction == dir.west then  -- (x, y) -> (y, -x)
    return {left_top = {x = b, y = -c}, right_bottom = {x = d, y = -a}}
  end
  return {left_top = {x = a, y = b}, right_bottom = {x = c, y = d}}
end

local function snap_axis(v, size)
  if size % 2 == 0 then return math.floor(v + 0.5) end
  return math.floor(v) + 0.5
end

-- Where the game puts `entity_name` asked at `position` facing `direction` (what create_entity,
-- can_place_entity and a player's cursor do; measured in the placement results): per axis, with
-- the direction-rotated tile size, even size -> floor(v + 0.5) (nearest tile corner), odd size ->
-- floor(v) + 0.5 (centre of the tile containing v).
-- Returns the snapped position and the collision box there, or nil for an unknown entity.
function honesty.snap(entity_name, position, direction)
  local proto = prototype_of(entity_name)
  if proto == nil then return nil end
  direction = direction or defines.direction.north
  -- rails stand on their own 2-tile grid, rolling stock wherever a rail is (rails.lua)
  if rails.is_rail(entity_name) then
    local pos = rails.snap(entity_name, position, direction)
    if pos ~= nil then return pos, rails.box(entity_name, pos) end
  elseif rails.is_stock(entity_name) then
    local pos = {x = position.x, y = position.y}
    return pos, rails.box(entity_name, pos)
  end
  local w, h = proto.tile_width, proto.tile_height
  if sideways(direction) then w, h = h, w end
  local pos = {x = snap_axis(position.x, w), y = snap_axis(position.y, h)}
  local box = rotated_box(proto.collision_box, direction)
  box = {left_top = {x = pos.x + box.left_top.x, y = pos.y + box.left_top.y},
         right_bottom = {x = pos.x + box.right_bottom.x, y = pos.y + box.right_bottom.y}}
  return pos, box
end

-- Building reach: the distance from the character to the snapped collision box is at most
-- build_distance. This is what a real player's click allows (built at box 9.57 / 9.61, refused at
-- 10.04) and what character.can_place_entity uses; build_from_cursor called from a script does NOT
-- check it (built at box 19.1), so the mod always checks it itself.
-- Returns ok, distance (nil, nil for an unknown entity).
function honesty.reach_build(ctl, entity_name, position, direction)
  local _, box = honesty.snap(entity_name, position, direction)
  if box == nil then return nil, nil end
  local d = honesty.box_distance(ctl.position, box)
  return d <= ctl.build_distance, d
end

-- Is the character standing where `entity_name` would go (its collision box overlaps the snapped
-- collision box)? The game's manual placement check refuses a pipe, wall, pole or furnace on the
-- character (measured 2.1.25: only a belt is allowed, and a belt then carries the character), so a
-- player steps aside first. place_line walks aside when this is true; it never moves the
-- character any other way. Returns true / false (false for an unknown entity).
function honesty.in_the_way(ctl, entity_name, position, direction)
  if rails.is_rail(entity_name) or rails.is_stock(entity_name) then return false end
  local _, box = honesty.snap(entity_name, position, direction)
  if box == nil then return false end
  local cb = ctl.prototype.collision_box
  local p = ctl.position
  return p.x + cb.left_top.x < box.right_bottom.x and p.x + cb.right_bottom.x > box.left_top.x and
         p.y + cb.left_top.y < box.right_bottom.y and p.y + cb.right_bottom.y > box.left_top.y
end

-- Would the game's manual placement check let `entity_name` stand at `position` (ignoring reach
-- and the inventory, and the character standing there, which a player steps away from)? For
-- planning only (place_line's underground pipes); every build still goes through can_place.
function honesty.ground_allows(ctl, entity_name, position, direction)
  direction = direction or defines.direction.north
  local pos = honesty.snap(entity_name, position, direction)
  if pos == nil then return false end
  local ok = ctl.surface.can_place_entity{
    name = entity_name, position = pos, direction = direction, force = ctl.force,
    build_check_type = defines.build_check_type.manual,
  }
  return ok or honesty.in_the_way(ctl, entity_name, pos, direction)
end

-- Open / insert / take reach: the game's own LuaControl.can_reach_entity ("can a given entity be
-- opened or accessed?"). Measured on 2.1.25 (test server, 2026-12-08): for a chest, furnace and
-- assembler it is exactly "distance from the character to the entity's box <= reach_distance"
-- (box 9.15 / 9.30 reachable, 10.15 / 10.30 not). It is a query, not an action, so unlike
-- build_from_cursor it is not bypassed by being called from a script.
-- Returns ok, distance-to-box.
function honesty.reach_entity(ctl, entity)
  local box = entity.bounding_box or entity.selection_box
  local d = box and honesty.box_distance(ctl.position, box) or nil
  return ctl.can_reach_entity(entity) and true or false, d
end

-- Hand-mining reach (trees, rocks, resources): the game's can_reach_entity (which for trees and
-- rocks is the short resource reach: it refused a tree ~3.3 tiles away while reach_distance was
-- 10), and for resource tiles also the distance to the tile's box <= resource_reach_distance
-- (can_reach_entity alone accepts ore 10 tiles away).
function honesty.reach_mine(ctl, entity)
  if not ctl.can_reach_entity(entity) then return false end
  if entity.type == "resource" then
    local box = entity.bounding_box or entity.selection_box
    return honesty.box_distance(ctl.position, box) <= ctl.resource_reach_distance
  end
  return true
end

local function main_inventory(ctl)
  if ctl == nil or not ctl.valid then return nil end
  local ok, inv = pcall(function() return ctl.get_main_inventory() end)
  if ok then return inv end
  return nil
end

-- How many `name` the character's main inventory holds (0 when it has none).
function honesty.item_count(ctl, name)
  local inv = main_inventory(ctl)
  if inv == nil then return 0 end
  return inv.get_item_count(name)
end

-- True when the character's main inventory holds at least `count` of `name`.
function honesty.has_items(ctl, name, count)
  return honesty.item_count(ctl, name) >= (count or 1)
end

-- Remove up to `count` of `name` from the character's main inventory; returns how many went.
function honesty.take_items(ctl, name, count)
  local inv = main_inventory(ctl)
  if inv == nil or count <= 0 then return 0 end
  return inv.remove{name = name, count = count}  -- audit: 6
end

-- Put stacks ({name, count, quality?}, ...) into the character's main inventory. Returns the
-- overflow (a list of {name, count, quality?} that did not fit; empty when all fit). Nothing is
-- spilled on the ground: the caller decides what to do with the overflow and reports it.
function honesty.give_items(ctl, stacks)
  local inv = main_inventory(ctl)
  local overflow = {}
  for _, s in ipairs(stacks) do
    local inserted = 0
    if inv ~= nil and s.count > 0 then
      inserted = inv.insert{name = s.name, count = s.count, quality = s.quality}  -- audit: 6
    end
    if inserted < s.count then
      overflow[#overflow + 1] = {name = s.name, count = s.count - inserted, quality = s.quality}
    end
  end
  return overflow
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local CARDINALS = {"north", "east", "south", "west"}
local function dir_name(v)
  for _, d in ipairs(CARDINALS) do
    if defines.direction[d] == v then return d end
  end
  return tostring(v)
end

-- Can the character place `item` as `entity_name` at `position` facing `direction`, by a player's
-- rules? The order is the placement decision's (placement results, "Decision (step 3)"):
--   1. snap the position;
--   2. the item in the character's main inventory -> else no_item;
--   3. distance to the snapped collision box <= build_distance -> else out_of_reach;
--   4. surface.can_place_entity with build_check_type MANUAL (never the default ghost_revive,
--      which lets a drill go off ore and an offshore pump onto land) -> else cannot_place.
-- Returns nil, snapped_position when it can; else {error = reason, detail = text}, snapped.
-- An unknown entity is bad_args.
function honesty.can_place(ctl, item, entity_name, position, direction)
  direction = direction or defines.direction.north
  local pos = honesty.snap(entity_name, position, direction)
  if pos == nil then
    return {error = "bad_args", detail = "unknown entity " .. tostring(entity_name)}
  end
  if not honesty.has_items(ctl, item, 1) then
    return {error = "no_item", detail = "no " .. item .. " in the character's inventory"}, pos
  end
  local ok, d = honesty.reach_build(ctl, entity_name, pos, direction)
  if not ok then
    return {error = "out_of_reach",
            detail = string.format("%s at (%s, %s) is %s tiles away; build reach is %s",
                                   entity_name, pos.x, pos.y, round(d), ctl.build_distance)}, pos
  end
  local placeable = ctl.surface.can_place_entity{
    name = entity_name, position = pos, direction = direction, force = ctl.force,
    build_check_type = defines.build_check_type.manual,
  }
  if not placeable then
    local existing = honesty.fast_replace_target(ctl, entity_name, pos, direction)
    if existing ~= nil and existing.name == entity_name and existing.direction == direction then
      return {error = "cannot_place",
              detail = string.format("%s is already at (%s, %s) facing %s",
                                     entity_name, pos.x, pos.y, dir_name(direction))}, pos
    end
    return {error = "cannot_place",
            detail = string.format("%s cannot be placed at (%s, %s) facing that way (blocked, "
                                   .. "wrong ground or wrong direction)", entity_name, pos.x,
                                   pos.y)}, pos
  end
  return nil, pos
end

-- The entity already at a build spot that a build of `entity_name` there would fast-replace (a
-- belt turned to another direction, ...): one of the character's force, of the same
-- fast_replaceable_group, at the same snapped position. nil when there is none. Whether the
-- replacement is allowed at all is can_place's manual check (it refuses a same-direction belt).
function honesty.fast_replace_target(ctl, entity_name, position, direction)
  local proto = prototype_of(entity_name)
  local group = proto and proto.fast_replaceable_group
  if group == nil or group == "" then return nil end
  local _, box = honesty.snap(entity_name, position, direction)
  for _, e in pairs(ctl.surface.find_entities_filtered{
      area = {box.left_top, box.right_bottom}, force = ctl.force}) do
    local ok, g = pcall(function() return e.prototype.fast_replaceable_group end)
    if e.valid and ok and g == group and e.position.x == position.x and
       e.position.y == position.y then
      return e
    end
  end
  return nil
end

-- Items lying on the ground (item-entity) whose box meets `box`.
function honesty.ground_items(ctl, box)
  local out = {}
  for _, e in pairs(ctl.surface.find_entities_filtered{
      area = {box.left_top, box.right_bottom}, type = "item-entity"}) do
    if e.valid then out[#out + 1] = e end
  end
  return out
end

-- What a player's build does to items on the ground under the new building (measured on the
-- player's client: build_from_cursor and a real click both put the iron plate under a furnace
-- into the inventory; create_entity leaves it there). For the checked fallback only: each item
-- on the ground in `box` goes into the character's main inventory as its own stack (health and
-- data kept); what does not fit stays on the ground, its count reduced by what went in. Returns
-- picked ({name = count}) and left ({name = count}, still on the ground). Nothing is deleted
-- that did not go into the inventory.
function honesty.pick_up_ground_items(ctl, box)
  local inv = main_inventory(ctl)
  local picked, left = {}, {}
  for _, e in ipairs(honesty.ground_items(ctl, box)) do
    local stack = e.stack
    local name, n = stack.name, stack.count
    local inserted = inv and inv.insert(stack) or 0  -- audit: 5
    if inserted > 0 then picked[name] = (picked[name] or 0) + inserted end
    if inserted >= n then
      e.destroy()  -- audit: 5
    else
      stack.count = n - inserted  -- audit: 5
      left[name] = (left[name] or 0) + (n - inserted)
    end
  end
  return picked, left
end

---------------------------------------------------------------------------- picking up

-- Picking up (mining) a building: the game's own can_reach_entity, i.e. distance from the
-- character to the building's collision box <= reach_distance (10). Measured on 2.1.25 (test
-- server, 2026-12-08): with `selected` = a stone furnace and mining_state held every tick, the
-- furnace was mined at box distance 9.80 and 9.90 (progress 1/24 per tick), and made no progress
-- at all at 10.004, 10.05, 10.10, 10.25, 10.80 and 11.80; can_reach_entity was true / false at
-- exactly the same points. So the game enforces this reach itself; the mod checks it first to
-- say why, and every tick while mining.
function honesty.reach_pickup(ctl, entity)
  return honesty.reach_entity(ctl, entity)
end

local function item_amount(p)
  if p.amount then return p.amount end
  return p.amount_max or p.amount_min or 1
end

-- What picking up `entity` gives a player: its mining products (the building's item) and the
-- contents of every inventory it has (fuel, input, output, burnt result, chest slots, modules),
-- as a list of {name, count, quality}. The game may add the item it is working on (an ore being
-- smelted comes back too); this is the estimate for the inventory check.
function honesty.pickup_items(entity)
  local out = {}
  local mp = entity.prototype.mineable_properties
  for _, p in pairs(mp and mp.products or {}) do
    if p.type == nil or p.type == "item" then
      out[#out + 1] = {name = p.name, count = item_amount(p), quality = "normal"}
    end
  end
  local ok, max = pcall(function() return entity.get_max_inventory_index() end)
  for i = 1, (ok and max or 0) do
    local inv = entity.get_inventory(i)
    if inv then
      for _, it in pairs(inv.get_contents()) do
        out[#out + 1] = {name = it.name, count = it.count, quality = it.quality or "normal"}
      end
    end
  end
  return out
end

local function stack_size(name)
  local ok, p = pcall(function() return prototypes.item[name] end)
  if ok and p and p.stack_size then return p.stack_size end
  return 1
end

-- Can the character's main inventory take all of `stacks` together? The slots they need (after
-- filling partial stacks of the same item) against the empty slots (bar excluded). Returns ok,
-- {slots_needed, slots_free}. A player's pick-up of a building whose contents and item don't fit
-- moves what fits and leaves the building (measured: a furnace with coal and ore, 0-2 free slots:
-- coal / ore moved, furnace stayed, mining stalled); the mod refuses before anything moves.
function honesty.fits(ctl, stacks)
  local inv = main_inventory(ctl)
  if inv == nil then return false, {slots_needed = 1, slots_free = 0} end
  local empty = inv.count_empty_stacks(false, false)
  local merged, order = {}, {}
  for _, s in ipairs(stacks) do
    local key = s.name .. "/" .. (s.quality or "normal")
    if merged[key] == nil then
      merged[key] = {name = s.name, quality = s.quality or "normal", count = 0}
      order[#order + 1] = key
    end
    merged[key].count = merged[key].count + s.count
  end
  local needed = 0
  for _, key in ipairs(order) do
    local m = merged[key]
    local size = stack_size(m.name)
    local insertable = inv.get_insertable_count{name = m.name, quality = m.quality}
    local partial = math.max(0, insertable - empty * size)
    local rest = m.count - partial
    if rest > 0 then needed = needed + math.ceil(rest / size) end
  end
  return needed <= empty, {slots_needed = needed, slots_free = empty}
end

---------------------------------------------------------------------------- insert / take

-- What a player sees of a building's inventories, by the game's own inventory names (2.1.25,
-- measured with get_inventory_name: a stone furnace has fuel, crafter_input, crafter_output,
-- burnt_result; a burner drill fuel and burnt_result; a chest chest; a lab lab_input; an assembler
-- crafter_input / crafter_output). Classes: fuel (fuel, burnt_result), input (*_input, *_source),
-- output (*_output, *_result except burnt_result), chest (chest, car_trunk, spider_trunk,
-- cargo_wagon; a space platform hub's and a cargo landing pad's main inventory), ammo (the ammo slots a player fills by hand: turret_ammo of a gun / rocket turret,
-- car_ammo of a car / tank, artillery_turret_ammo, artillery_wagon_ammo, spider_ammo; the game's
-- insert puts only ammo the guns take there), trash (*_trash, *_dump: what a recipe change
-- pushed out). Modules are not listed (not taken here). The character's own inventories are not
-- a building's (transfer refuses the character as a target).
local INVENTORY_CLASS = {
  fuel = "fuel", burnt_result = "fuel",
  crafter_input = "input", lab_input = "input", furnace_source = "input",
  assembling_machine_input = "input", rocket_silo_input = "input",
  crafter_output = "output", furnace_result = "output", assembling_machine_output = "output",
  rocket_silo_output = "output",
  chest = "chest", car_trunk = "chest", spider_trunk = "chest", cargo_wagon = "chest",
  hub_main = "chest", cargo_landing_pad_main = "chest",
  turret_ammo = "ammo", car_ammo = "ammo", artillery_turret_ammo = "ammo",
  artillery_wagon_ammo = "ammo", spider_ammo = "ammo",
  crafter_trash = "trash", assembling_machine_dump = "trash", furnace_trash = "trash",
  assembling_machine_trash = "trash", lab_trash = "trash",
  hub_trash = "trash", cargo_landing_pad_trash = "trash",
}

-- The entity's player-accessible inventories: a list of {class, name, inventory}, in index order.
function honesty.entity_inventories(entity)
  local out = {}
  local ok, max = pcall(function() return entity.get_max_inventory_index() end)
  for i = 1, (ok and max or 0) do
    local inv = entity.get_inventory(i)
    local okn, name = pcall(function() return entity.get_inventory_name(i) end)
    local class = okn and name and INVENTORY_CLASS[name] or nil
    if inv and class then
      out[#out + 1] = {class = class, name = name, inventory = inv}
    end
  end
  return out
end

-- The inventory class take uses when none is given, from the classes the building has (a set):
-- output, else chest, else ammo (a turret's only inventory); nil when it has none of them.
function honesty.default_take_class(have)
  return (have.output and "output") or (have.chest and "chest") or (have.ammo and "ammo") or nil
end

local function slot_count(inv)
  local ok, n = pcall(function() return #inv end)
  if ok and type(n) == "number" then return n end
  return 1
end

-- A player's transfer of `count` `name` from the character into `entity` (cursor click on the
-- building / ctrl-click from the inventory): the game's own LuaEntity.insert chooses the inventory
-- as for a player (measured 2.1.25: coal into a furnace's fuel slot and nothing else once that is
-- full; iron ore into its input; iron plate refused by a furnace while steel is not researched;
-- coal into a burner drill's fuel, ore refused; an assembler only takes its recipe's
-- ingredients). Then capped at what a player is known to manage: no inventory holds more of the
-- item than its slots times the stack size. LuaEntity.insert (and the input inventory's own
-- insert) put 70 iron ore into a stone furnace's single input slot (stack size 50), while a
-- player's click on the real client stops at 50 (the second stack stays in the cursor; controller,
-- 2026-12-08); the excess goes straight back out of that inventory. The character must hold
-- `count` (the caller checks). Only what stayed in is then removed from the character. Returns
-- moved (0 = the entity took none) and capped (how many the cap sent back).
function honesty.insert_into(ctl, entity, name, count)
  local invs = honesty.entity_inventories(entity)
  local moved = entity.insert{name = name, count = count}  -- audit: 8
  if moved <= 0 then return 0, 0 end
  local size, capped = stack_size(name), 0
  for _, e in ipairs(invs) do
    local over = e.inventory.get_item_count(name) - slot_count(e.inventory) * size
    if over > 0 and capped < moved then
      local n = math.min(over, moved - capped)
      local back = e.inventory.remove{name = name, count = n}  -- audit: 8
      capped = capped + back
    end
  end
  moved = moved - capped
  if moved <= 0 then return 0, capped end
  local removed = honesty.take_items(ctl, name, moved)  -- audit: 8
  if removed < moved then -- can't happen when the caller checked has_items; never create items
    local extra = moved - removed
    for _, e in ipairs(invs) do
      if extra <= 0 then break end
      extra = extra - e.inventory.remove{name = name, count = extra}  -- audit: 8
    end
    moved = removed
  end
  return moved, capped
end

-- A player's transfer out of a building's inventory into the character: up to `count` of `name`
-- (nil = every item, all of it) from `inv`. Each item goes into the character's main inventory
-- first and only what went in is removed from the building. Returns moved ({name = n}) and stayed
-- ({name = n}: what was wanted but did not fit in the character).
function honesty.take_from(ctl, inv, name, count)
  local cinv = main_inventory(ctl)
  local moved, stayed = {}, {}
  for _, it in pairs(inv.get_contents()) do
    if (name == nil or it.name == name) and (count == nil or count > 0) then
      local want = it.count
      if count ~= nil then want = math.min(want, count) end
      local q = it.quality or "normal"
      local got = cinv and cinv.insert{name = it.name, count = want, quality = q} or 0  -- audit: 8
      if got > 0 then
        local removed = inv.remove{name = it.name, count = got, quality = q}  -- audit: 8
        if removed < got then
          cinv.remove{name = it.name, count = got - removed, quality = q}  -- audit: 8
        end
        got = removed
        moved[it.name] = (moved[it.name] or 0) + got
      end
      if got < want then stayed[it.name] = (stayed[it.name] or 0) + (want - got) end
      if count ~= nil then count = count - want end
    end
  end
  return moved, stayed
end

-- Picks `name` (nil = every item) off one transport line of a belt into the character's main
-- inventory (audit item 27): each item goes into the inventory first and only what went in is
-- removed from the line. Returns moved ({name = n}) and stayed ({name = n}: did not fit).
function honesty.take_from_belt(ctl, line, name)
  local cinv = main_inventory(ctl)
  local moved, stayed = {}, {}
  local ok, contents = pcall(function() return line.get_contents() end)
  for _, it in pairs(ok and contents or {}) do
    if name == nil or it.name == name then
      local q = it.quality or "normal"
      if type(q) == "table" then q = q.name or "normal" end
      local got = cinv and cinv.insert{name = it.name, count = it.count, quality = q} or 0  -- audit: 27
      if got > 0 then
        local removed = line.remove_item{name = it.name, count = got, quality = q}  -- audit: 27
        if removed < got then
          cinv.remove{name = it.name, count = got - removed, quality = q}  -- audit: 27
        end
        got = removed
        moved[it.name] = (moved[it.name] or 0) + got
      end
      if got < it.count then stayed[it.name] = (stayed[it.name] or 0) + (it.count - got) end
    end
  end
  return moved, stayed
end

-- Items that could not go into the character (give_items' overflow) are dropped at the
-- character's feet with the game's own spill (surface.spill_item_stack, as the game does with
-- what doesn't fit a player's inventory), never deleted. Returns {name = count} spilled.
function honesty.spill(ctl, stacks)
  local spilled = {}
  for _, s in ipairs(stacks) do
    if s.count > 0 then
      pcall(function()
        ctl.surface.spill_item_stack{position = ctl.position,  -- audit: 9
                                     stack = {name = s.name, count = s.count, quality = s.quality},
                                     enable_looted = true, allow_belts = false}
      end)
      spilled[s.name] = (spilled[s.name] or 0) + s.count
    end
  end
  return spilled
end

---------------------------------------------------------------------------- configure

local function categories_text(cats)
  local out = {}
  for k, v in pairs(cats or {}) do
    if type(k) == "string" and v then out[#out + 1] = k elseif type(v) == "string" then
      out[#out + 1] = v
    end
  end
  table.sort(out)
  return table.concat(out, ", ")
end

-- Can a player set recipe `name` on `entity`, as they could pick it in the machine's window?
-- Returns the force's LuaRecipe; else nil, {error, detail}:
--   bad_args            the machine takes no recipe (furnaces choose theirs from their input;
--                       drills, inserters, chests have none), its recipe is fixed, or no such
--                       recipe;
--   recipe_unavailable  not enabled for the force yet (needs research), hidden, or none of its
--                       categories is one of the machine's crafting_categories (set_recipe
--                       itself does not check: measured).
function honesty.machine_recipe(ctl, entity, name)
  if entity.type == "furnace" then
    return nil, {error = "bad_args", detail = entity.name .. " is a furnace: it picks its recipe "
                 .. "from what you put in (insert ore), you can't set one"}
  end
  if entity.type ~= "assembling-machine" then
    return nil, {error = "bad_args", detail = entity.name .. " (type " .. entity.type .. ") does "
                 .. "not take a recipe"}
  end
  local okf, fixed = pcall(function() return entity.prototype.fixed_recipe end)
  if okf and fixed ~= nil and fixed ~= "" then
    return nil, {error = "bad_args", detail = entity.name .. " always makes " .. tostring(fixed)}
  end
  local recipe = type(name) == "string" and recipe_of(ctl, name) or nil
  if recipe == nil then
    return nil, {error = "bad_args", detail = "unknown recipe " .. tostring(name)}
  end
  if not recipe.enabled then
    return nil, {error = "recipe_unavailable",
                 detail = name .. " is not available to your force yet (needs research)"}
  end
  local okh, hidden = pcall(function() return recipe.hidden end)
  if okh and hidden == true then
    return nil, {error = "recipe_unavailable", detail = name .. " is hidden from players"}
  end
  local cats = entity.prototype.crafting_categories or {}
  local fits_machine = false
  for _, cat in pairs(recipe.categories or {}) do
    if cats[cat] then fits_machine = true end
  end
  if not fits_machine then
    return nil, {error = "recipe_unavailable",
                 detail = entity.name .. " can't make " .. name .. " (recipe categories "
                          .. categories_text(recipe.categories) .. "; the machine makes "
                          .. categories_text(cats) .. ")"}
  end
  return recipe, nil
end

-- What a recipe change to `recipe` (a LuaRecipe) will hand back, the estimate for the inventory
-- check, as {name, count, quality}: the machine's output (and trash), and the input items the new
-- recipe does not use (measured 2.1.25: from iron-gear-wheel to iron-chest the 20 iron plates in
-- the input stayed in the machine and set_recipe returned nothing; to wooden-chest they came
-- back). The game's own set_recipe result is what is actually given.
function honesty.recipe_change_items(entity, recipe)
  local uses = {}
  for _, ing in pairs(recipe and recipe.ingredients or {}) do uses[ing.name] = true end
  local out = {}
  for _, e in ipairs(honesty.entity_inventories(entity)) do
    if e.class == "input" or e.class == "output" or e.class == "trash" then
      for _, it in pairs(e.inventory.get_contents()) do
        if not (e.class == "input" and uses[it.name]) then
          out[#out + 1] = {name = it.name, count = it.count, quality = it.quality or "normal"}
        end
      end
    end
  end
  return out
end

---------------------------------------------------------------------------- research

local function trigger_text(tr)
  if tr == nil then return "a trigger" end
  local item = tr.item
  if type(item) == "table" then item = item.name end
  local what = item or tr.entity or tr.technology or ""
  if type(what) == "table" then what = what.name or "" end
  local count = tr.count and (tostring(tr.count) .. " ") or ""
  return string.format("%s %s%s", tostring(tr.type), count, tostring(what))
end
honesty.trigger_text = trigger_text

-- The technology's research trigger (2.x: researched by doing something, not in labs), or nil.
function honesty.research_trigger(tech)
  local ok, tr = pcall(function() return tech.prototype.research_trigger end)
  if ok then return tr end
  return nil
end

-- Can a player put technology `name` in the research queue after the technologies in `earlier`
-- (a set of names queued before it)? What the game allows (measured on 2.1.25 with add_research
-- and research_queue): a technology whose prerequisites are all researched, or queued earlier;
-- not one already researched; not a trigger technology (researched by doing, e.g. electronics:
-- craft 10 copper plates; add_research refuses them); not disabled or hidden.
-- Returns the LuaTechnology; else nil, {error, detail, missing?, trigger?}:
--   bad_args                unknown technology;
--   already_researched;
--   unavailable             disabled, hidden, or a trigger technology (detail says the trigger);
--   prerequisites_missing   missing = the prerequisites neither researched nor queued earlier.
function honesty.research_check(force, name, earlier)
  local ok, tech = pcall(function() return force.technologies[name] end)
  if not ok or tech == nil then
    return nil, {error = "bad_args", detail = "unknown technology " .. tostring(name)}
  end
  if tech.researched then
    return nil, {error = "already_researched", detail = name .. " is already researched"}
  end
  local okh, hidden = pcall(function() return tech.prototype.hidden end)
  if not tech.enabled or (okh and hidden == true) then
    return nil, {error = "unavailable", detail = name .. " is not available to your force"}
  end
  local tr = honesty.research_trigger(tech)
  if tr ~= nil then
    return nil, {error = "unavailable", trigger = trigger_text(tr),
                 detail = name .. " is not researched in labs: it completes by itself when you "
                          .. trigger_text(tr) .. " (once its prerequisites are researched)"}
  end
  local missing = {}
  for pname, p in pairs(tech.prerequisites or {}) do
    if not p.researched and not (earlier and earlier[pname]) then missing[#missing + 1] = pname end
  end
  if #missing > 0 then
    table.sort(missing)
    return nil, {error = "prerequisites_missing", missing = missing,
                 detail = name .. " needs " .. table.concat(missing, ", ") .. " first (research "
                          .. "them, or queue them before it)"}
  end
  return tech, nil
end

---------------------------------------------------------------------------- crafting

local function hand_craftable(ctl, recipe)
  local cats = ctl.prototype.crafting_categories or {}
  for _, cat in pairs(recipe.categories or {}) do
    if cats[cat] then return true end
  end
  return false
end

local function hidden_from_hand(recipe)
  local ok, hidden = pcall(function()
    return recipe.hidden or recipe.prototype.hidden_from_player_crafting
  end)
  return ok and hidden == true
end

-- Can the character hand-craft recipe `name`, as a player could click it in the crafting menu?
-- Returns the force's LuaRecipe, nil when it can; else nil, {error, detail}:
--   bad_args            no such recipe;
--   recipe_unavailable  not enabled for the force (not researched yet), or not hand-craftable:
--                       none of its categories (2.1: a list) is in the character's
--                       crafting_categories, or it is hidden from player crafting.
function honesty.recipe_available(ctl, name)
  local recipe = type(name) == "string" and recipe_of(ctl, name) or nil
  if recipe == nil then
    return nil, {error = "bad_args", detail = "unknown recipe " .. tostring(name)}
  end
  if not recipe.enabled then
    return nil, {error = "recipe_unavailable",
                 detail = name .. " is not available to your force yet (needs research)"}
  end
  if not hand_craftable(ctl, recipe) or hidden_from_hand(recipe) then
    return nil, {error = "recipe_unavailable",
                 detail = name .. " cannot be crafted by hand (it needs a machine: categories "
                          .. table.concat(recipe.categories or {}, ", ") .. ")"}
  end
  return recipe, nil
end

-- The recipe's main product {name, amount} (main_product, else the first item product).
function honesty.main_product(recipe)
  local ok, mp = pcall(function() return recipe.prototype.main_product end)
  if ok and mp then return {name = mp.name, amount = mp.amount or 1, type = mp.type} end
  for _, p in pairs(recipe.products or {}) do
    if p.type == nil or p.type == "item" then return {name = p.name, amount = p.amount or 1} end
  end
  return nil
end

-- An intermediate the game would auto-craft for `item`: the force's recipe of the same name, if
-- the character could hand-craft it and its main product is that item.
local function intermediate_recipe(ctl, item)
  local r = recipe_of(ctl, item)
  if r == nil or not r.enabled or not hand_craftable(ctl, r) or hidden_from_hand(r) then
    return nil
  end
  local mp = honesty.main_product(r)
  if mp == nil or mp.name ~= item then return nil end
  return r, mp.amount
end

-- What the character lacks to hand-craft `count` of `recipe`: the base items short after using
-- the inventory and auto-crafting intermediates as the game would (a list {name, count}, sorted
-- by name; empty when nothing is short). An estimate for the report: the game's own
-- get_craftable_count decides whether a craft starts.
function honesty.craft_shortfall(ctl, recipe, count)
  local avail, missing = {}, {}
  local function have(item)
    if avail[item] == nil then avail[item] = honesty.item_count(ctl, item) end
    return avail[item]
  end
  local function need(item, n, kind, depth)
    if kind ~= "fluid" then
      local use = math.min(have(item), n)
      avail[item] = avail[item] - use
      n = n - use
    end
    if n <= 0 then return end
    local r, amount = nil, nil
    if kind ~= "fluid" and depth < 8 then r, amount = intermediate_recipe(ctl, item) end
    if r then
      local crafts = math.ceil(n / amount)
      for _, ing in pairs(r.ingredients or {}) do
        need(ing.name, ing.amount * crafts, ing.type, depth + 1)
      end
    else
      missing[item] = (missing[item] or 0) + n
    end
  end
  for _, ing in pairs(recipe.ingredients or {}) do
    need(ing.name, ing.amount * count, ing.type, 0)
  end
  local out = {}
  for name, n in pairs(missing) do out[#out + 1] = {name = name, count = n} end
  table.sort(out, function(a, b) return a.name < b.name end)
  return out
end

---------------------------------------------------------------------------- what the map shows
-- Claude sees only what its map shows. A player knows the world only through the chunks its
-- force has charted (the map; the screen around the character is charted too) and its own
-- buildings. Every observation that reveals world content other than the force's own buildings
-- (tiles, resources, trees, rocks, cliffs, other forces' entities, spawners, pollution) keeps
-- only what stands in a chunk charted by the run's force (`force.is_chunk_charted(surface,
-- chunk)`), and says how much it left out only as a count of uncharted chunks, never what is in
-- them. The force's own buildings are always visible.
--
-- The test server (a dedicated server with no connected player) charts nothing at all: measured
-- on 2.1.25, force.chart, chart_all and a powered radar leave every chunk "requested" and none
-- charted, and the player-less test character charts nothing as it walks. So in-game tests mark
-- chunks charted through the test interface (control.lua, only with autopilot-devtools active:
-- dev_chart); `storage.test_chart` is read only then. A player's game never has it.

honesty.CHUNK = 32

function honesty.chunk_of(p)
  return {x = math.floor(p.x / honesty.CHUNK), y = math.floor(p.y / honesty.CHUNK)}
end

local function surface_key(surface)
  local ok, i = pcall(function() return surface.index end)
  if ok and i ~= nil then return i end
  return surface.name
end

local function test_charted(surface, cx, cy)
  if not (script.active_mods or {})["autopilot-devtools"] then return false end
  local t = storage.test_chart
  local s = t and t[surface_key(surface)]
  return s ~= nil and s[cx .. "," .. cy] == true
end

-- The test interface's marks (control.lua, only with autopilot-devtools): chunks cx1..cx2 x
-- cy1..cy2 of `surface` count as charted; clear = true forgets the surface's marks first.
-- Mod storage only, nothing in the world. Returns how many chunks of the surface are marked.
function honesty.test_chart_mark(surface, cx1, cy1, cx2, cy2, clear)
  storage.test_chart = storage.test_chart or {}
  local key = surface_key(surface)
  if clear then storage.test_chart[key] = nil end
  local set = storage.test_chart[key] or {}
  storage.test_chart[key] = set
  if cx1 ~= nil then
    for cy = cy1, cy2 do
      for cx = cx1, cx2 do set[cx .. "," .. cy] = true end
    end
  end
  local n = 0
  for _ in pairs(set) do n = n + 1 end
  return n
end

-- Whether `force` has charted the chunk (cx, cy) of `surface`.
function honesty.chunk_charted(force, surface, cx, cy)
  local ok, v = pcall(function() return force.is_chunk_charted(surface, {x = cx, y = cy}) end)
  if ok and v then return true end
  return test_charted(surface, cx, cy)
end

-- Whether `force` watches the chunk (cx, cy) of `surface` now: the game shows it live
-- (force.is_chunk_visible: a radar's continuous coverage, a player nearby), or a working radar of
-- the force covers it continuously (its prototype's max_distance_of_nearby_sector_revealed, in
-- chunks around the radar's chunk). Reads only.
function honesty.chunk_watched(force, surface, cx, cy)
  local ok, v = pcall(function() return force.is_chunk_visible(surface, {x = cx, y = cy}) end)
  if ok and v then return true end
  local radars = {}
  pcall(function()
    radars = surface.find_entities_filtered{type = "radar", force = force}
  end)
  local working = defines.entity_status and defines.entity_status.working
  for _, r in pairs(radars) do
    if r.valid then
      -- (2.x: a method taking the radar's quality; older games: a field)
      local okd, dist = pcall(function()
        return r.prototype.get_max_distance_of_nearby_sector_revealed(r.quality)
      end)
      if not (okd and type(dist) == "number") then
        okd, dist = pcall(function() return r.prototype.max_distance_of_nearby_sector_revealed end)
      end
      local st = (pcall(function() return r.status end)) and r.status or nil
      if okd and type(dist) == "number" and (working == nil or st == working) then
        local rc = honesty.chunk_of(r.position)
        if math.abs(rc.x - cx) <= dist and math.abs(rc.y - cy) <= dist then return true end
      end
    end
  end
  return false
end

local function same_force(a, b)
  if a == nil or b == nil then return false end
  if a == b then return true end
  local ok, na = pcall(function() return a.name end)
  local okb, nb = pcall(function() return b.name end)
  return ok and okb and na ~= nil and na == nb
end

-- A sight: what `force` sees of `surface`, chunk lookups cached for one observation.
--   sight.charted(cx, cy)   the chunk is charted
--   sight.position(p)       p lies in a charted chunk
--   sight.entity(e)         e is the force's own, or stands (its position) in a charted chunk
function honesty.sight(force, surface)
  local cache = {}
  local s = {}
  function s.charted(cx, cy)
    local k = cx .. "," .. cy
    local v = cache[k]
    if v == nil then
      v = honesty.chunk_charted(force, surface, cx, cy)
      cache[k] = v
    end
    return v
  end
  function s.position(p)
    return s.charted(math.floor(p.x / honesty.CHUNK), math.floor(p.y / honesty.CHUNK))
  end
  function s.entity(e)
    if same_force(e.force, force) then return true end
    return s.position(e.position)
  end
  return s
end

-- Whether `force` can see `what` (an entity or a position) on `surface`.
function honesty.visible(force, surface, what)
  local s = honesty.sight(force, surface)
  if what.position ~= nil then return s.entity(what) end
  return s.position(what)
end

-- The chunks touching `area` ({x1, y1, x2, y2}, right / bottom edges exclusive): charted (list
-- of {x, y}), uncharted (count) and uncharted_list ({x, y} chunk positions: where the map is
-- black, never what is there). `keep(cx, cy)` (optional) leaves out chunks it says no to.
function honesty.charted_area(force, surface, area, keep, sight)
  sight = sight or honesty.sight(force, surface)
  local C = honesty.CHUNK
  local cx1, cy1 = math.floor(area.x1 / C), math.floor(area.y1 / C)
  local cx2, cy2 = math.ceil(area.x2 / C) - 1, math.ceil(area.y2 / C) - 1
  local out = {charted = {}, uncharted = 0, uncharted_list = {}}
  for cy = cy1, cy2 do
    for cx = cx1, cx2 do
      if keep == nil or keep(cx, cy) then
        if sight.charted(cx, cy) then
          out.charted[#out.charted + 1] = {x = cx, y = cy}
        else
          out.uncharted = out.uncharted + 1
          out.uncharted_list[#out.uncharted_list + 1] = {x = cx, y = cy}
        end
      end
    end
  end
  return out
end

return honesty
