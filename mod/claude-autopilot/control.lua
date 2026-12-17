-- Wires the modules to events and RCON commands. No logic of its own.

local bridge = require("scripts.bridge")
local run = require("scripts.run")
local gui = require("scripts.gui")
local observe = require("scripts.observe")
local runner = require("scripts.runner")
local honesty = require("scripts.honesty")
local events = require("scripts.events")
local crafting = require("scripts.crafting")
local panel = require("scripts.panel")
local notes = require("scripts.notes")
local perf = require("scripts.perf")
local watch = require("scripts.watch")
local sweep = require("scripts.sweep")
local supply = require("scripts.supply")
local efficiency = require("scripts.efficiency")
local construction = require("scripts.construction")
local logistics = require("scripts.logistics")
local trains = require("scripts.trains")
local bases = require("scripts.bases")
local rating = require("scripts.rating")
local combat = require("scripts.combat")
combat.set_push(events.push)
local space = require("scripts.space")
local surfaces = require("scripts.surfaces")
local spm = require("scripts.spm")
local overview = require("scripts.overview")
local stock = require("scripts.stock")
local trace = require("scripts.trace")
local belts = require("scripts.belts")
local belt_line = require("scripts.belt_line")
local belt_flow = require("scripts.belt_flow")
local danger = require("scripts.danger")

local ride = require("scripts.actions.ride")
runner.register("walk_to", ride.walk_to)
runner.register("ride", ride)
runner.every_tick(ride.settle)
runner.register("pave", require("scripts.actions.pave"))
runner.register("mine", require("scripts.actions.mine"))
local craft = require("scripts.actions.craft")
runner.register("craft", craft)
runner.register("craft_cancel", craft.cancel)
runner.register("place", require("scripts.actions.place"))
runner.register("pickup", require("scripts.actions.pickup"))
local transfer = require("scripts.actions.transfer")
runner.register("insert", transfer.insert)
runner.register("take", transfer.take)
local equip = require("scripts.actions.equip")
runner.register("equip", equip)
runner.register("unequip", equip.unequip)
runner.register("configure", require("scripts.actions.configure"))
for kind, act in pairs(require("scripts.actions.settings").actions) do runner.register(kind, act) end
local circuit_actions = require("scripts.actions.circuit")
for kind, act in pairs(circuit_actions.actions) do runner.register(kind, act) end
for kind, act in pairs(require("scripts.actions.trains").actions) do runner.register(kind, act) end
for kind, act in pairs(require("scripts.actions.grid").actions) do runner.register(kind, act) end
for kind, act in pairs(require("scripts.actions.combat").actions) do runner.register(kind, act) end
for kind, act in pairs(require("scripts.actions.space").actions) do runner.register(kind, act) end
for kind, act in pairs(require("scripts.actions.space_travel").actions) do runner.register(kind, act) end
runner.register("set_research", require("scripts.actions.research"))
runner.register("place_line", require("scripts.actions.place_line"))
runner.register("build_plan", require("scripts.actions.build_plan"))
local ghost_actions = require("scripts.actions.ghost_actions")
runner.register("place_ghost", ghost_actions.place_ghost)
runner.register("deconstruct_mark", ghost_actions.deconstruct_mark)
runner.register("cancel_mark", ghost_actions.cancel_mark)
runner.register("cancel_ghosts", ghost_actions.cancel_ghosts)
for kind, act in pairs(require("scripts.actions.blueprints").actions) do runner.register(kind, act) end
runner.register("wait", require("scripts.actions.wait"))
runner.register("mine_area", require("scripts.actions.mine_area"))
runner.register("pickup_many", require("scripts.actions.pickup_many"))
runner.register("belt_clear", require("scripts.actions.belt_clear"))
runner.register("upgrade", require("scripts.actions.upgrade"))
runner.register("repair", require("scripts.actions.repair"))
runner.register("insert_modules_area", require("scripts.actions.module_area"))
runner.register("service",require("scripts.actions.service"))
local checkpoint = require("scripts.checkpoint")
local targets = require("scripts.target")
local geom = require("scripts.geom")
local map = require("scripts.map")

local TAKE_BACK_INPUTS = {
  "autopilot-move-up", "autopilot-move-down", "autopilot-move-left", "autopilot-move-right",
  "autopilot-build", "autopilot-mine", "autopilot-shoot",
}

run.set_on_change(gui.refresh_all)
run.set_interrupt(runner.interrupt)
gui.set_command_running(runner.running)
-- The panel's progress row (display only): items per second of `item` the run's force produced on
-- every surface the force has buildings on (the run's character's when none), averaged over the last game minute (the production window's
-- 1 m tab; get_flow_count is per minute there: observe.production). nil when it can't be read.
gui.set_rate_reader(function(item)
  local _, character = runner.resolve()
  if character == nil or not character.valid then return nil end
  local ok, per_min = pcall(function()
    if prototypes.item[item] == nil then return nil end
    local total, any = 0, false
    for _, r in ipairs(surfaces.watched(character.force)) do
      any = true
      total = total + character.force.get_item_production_statistics(r.surface).get_flow_count{
        name = item, category = "input", precision_index = defines.flow_precision_index.one_minute}
    end
    if not any then
      total = character.force.get_item_production_statistics(character.surface).get_flow_count{
        name = item, category = "input", precision_index = defines.flow_precision_index.one_minute}
    end
    return total
  end)
  if not ok or type(per_min) ~= "number" then return nil end
  return per_min / 60
end)
-- The window's SPM text (display only): the last game minute, no lab scan.
gui.set_spm_reader(function()
  local _, character = runner.resolve()
  if character == nil or not character.valid then return nil end
  local ok, r = pcall(spm.read, character.force, 60, character.surface, false)
  return ok and r or nil
end)
runner.set_on_end(function()
  panel.command_ended()
  gui.refresh_all()
end)

local function init()
  run.init()
  runner.init()
  events.init()
  gui.ensure_all()
end

script.on_init(init)
script.on_configuration_changed(init)

script.on_event({defines.events.on_player_created, defines.events.on_player_joined_game},
  function(event)
    local player = game.get_player(event.player_index)
    if player then gui.ensure(player) end
  end)

script.on_event(defines.events.on_gui_click, gui.on_click)
script.on_event(defines.events.on_gui_selection_state_changed, gui.on_selection)
script.on_event(defines.events.on_gui_checked_state_changed, gui.on_checked)

-- The run's player pressing their own movement / build / mine / shoot keys takes back control.
-- These inputs fire while the game is paused too, so this works while Claude is thinking.
local function on_take_back_input(player_index)
  local r = run.current()
  if r.state == "running" and r.player_index == player_index then
    run.request_take_back()
  end
end

for _, name in ipairs(TAKE_BACK_INPUTS) do
  script.on_event(name, function(event) on_take_back_input(event.player_index) end)
end

------------------------------------------------------------------------------ the action runner

-- Each part timed into its perf.lua bucket (ap_perf reads them; measurement only).
local tick_take_back = perf.wrap("tick_take_back", run.check_take_back_timeout)
local tick_runner = perf.wrap("tick_runner", runner.on_tick)
local tick_events = perf.wrap("tick_events", events.on_tick)
local tick_watch = perf.wrap("tick_watch", watch.on_tick)
local tick_gui = perf.wrap("tick_gui", gui.on_tick)
local tick_efficiency   -- set below, once observer() exists
local tick_belt_flow = perf.wrap("tick_belt_flow", belt_flow.on_tick)
script.on_event(defines.events.on_tick, function()
  tick_take_back()
  tick_runner()
  tick_events()
  tick_watch()
  tick_gui()
  if tick_efficiency and storage.efficiency and game.tick % efficiency.SAMPLE_TICKS == 0 then
    tick_efficiency()
  end
  if storage.belt_flow and game.tick % belt_flow.SAMPLE_TICKS == 0 then tick_belt_flow() end
end)

script.on_event(defines.events.on_script_path_request_finished, perf.wrap("ev_path", runner.on_path))

-- Unfiltered (an event filter can't name a force): the run's character being hit interrupts the
-- command that asks for it (runner), an enemy hitting the force's buildings or character is a
-- game event (events.lua: attacked). Both return at once for anything else.
script.on_event(defines.events.on_entity_damaged, perf.wrap("ev_damaged", function(ev)
  runner.on_damaged(ev)
  events.on_entity_damaged(ev)
end))
-- Unfiltered: the run's character dying interrupts the command (runner), the force's buildings
-- dying are game events (events.lua). One handler per event, so both are called from here.
script.on_event(defines.events.on_entity_died, perf.wrap("ev_died", function(ev)
  runner.on_died(ev)
  events.on_entity_died(ev)
  watch.on_entity_died(ev)
  danger.on_entity_died(ev)
  if run.state() == "running" then logistics.on_entity_died(ev) end
end))
script.on_event(defines.events.on_player_died, runner.on_died)
-- After a death: the ghost the game left for robots to rebuild (logistics.lua's rebuild read and
-- coverage_gap's attacked). Only while a run runs, only a player force's buildings (the event's
-- force is the killer's: the owner comes from the ghost or on_entity_died, logistics.lua).
script.on_event(defines.events.on_post_entity_died, perf.wrap("ev_post_died", function(ev)
  if run.state() ~= "running" then return end
  logistics.on_post_entity_died(ev)
end))
-- A chunk charted (again) for a force: map.lua's cached view of it is read again when stale.
local charted_map = perf.wrap("ev_charted", map.on_chunk_charted)
local charted_watch = perf.wrap("ev_charted_watch", watch.on_chunk_charted)
script.on_event(defines.events.on_chunk_charted, function(ev)
  charted_map(ev)
  charted_watch(ev)
  danger.on_chunk_charted(ev)  -- walk_to's enemy zones
end)
script.on_event(defines.events.on_chunk_generated, sweep.on_chunk_generated)
script.on_event(defines.events.on_biter_base_built, perf.wrap("ev_base_built", function(ev)
  watch.on_biter_base_built(ev)
  danger.on_biter_base_built(ev)
end))

------------------------------------------------------------------------------ game events

script.on_event(defines.events.on_research_finished, events.on_research_finished)
script.on_event({defines.events.on_built_entity, defines.events.script_raised_built},
                perf.wrap("ev_built", events.on_built))

------------------------------------------------------------------------------ RCON commands

-- ap_poll / ap_status with game_events = true add `game_events` (what happened since the last such
-- read: events.lua) and `game_events_dropped` (when the buffer overflowed), and clear them. Opt-in,
-- so the daemon's own poll loop doesn't take the events meant for the tools. (ap_status's
-- `events` is the command's own event list.)
local function with_game_events(args, reply)
  if args.game_events == true then
    local player = runner.resolve()
    local list, dropped = events.take(player)
    reply.game_events = list
    if dropped > 0 then reply.game_events_dropped = dropped end
  end
  return reply
end

-- Any other command asked with game_events = true (the companion's observations: the game may
-- run between commands, so an attack while Claude thinks reaches the next result) gets them too,
-- while a run is running (events.lua records only then).
bridge.set_after(function(args, reply)
  if args.game_events == true and reply.game_events == nil and run.state() == "running" then
    with_game_events(args, reply)
  end
end)

-- ap_poll {thinking_s?, objective_rate?}: thinking_s is the companion's count of seconds Claude
-- has been thinking since the last command ended (sent at most once per 5 s); objective_rate
-- {item, per_s, unit = "s" | "min"} the rate the live run's objective asks for (the companion's
-- objective parser; sent once per session), kept for the run live now. Both display only
-- (panel.lua); the reply is the same with or without them.
-- ap_poll {ack_notes?: [id]} marks the player's notes (notes.lua) with these ids seen; the reply
-- carries `notes` (the unseen ones, left out when none; oldest first: {id, player, kind, text, tick}) and
-- `lineage_id` (this game's, nil before the first ap_setup).
local function rate_arg(rate)
  if type(rate) ~= "table" or type(rate.item) ~= "string" or rate.item == ""
     or #rate.item > 100 or not targets.finite(rate.per_s) or rate.per_s <= 0
     or (rate.unit ~= "s" and rate.unit ~= "min") then
    bridge.fail("bad_args", "objective_rate must be {item, per_s > 0, unit = \"s\" | \"min\"}")
  end
  return rate
end

bridge.register("ap_poll", function(args)
  local thinking = args.thinking_s
  if thinking ~= nil then
    if not targets.finite(thinking) or thinking < 0 then
      bridge.fail("bad_args", "thinking_s must be a number of seconds, 0 or more")
    end
  end
  local rate = args.objective_rate ~= nil and rate_arg(args.objective_rate) or nil
  local changed = false
  if args.ack_notes ~= nil then
    if type(args.ack_notes) ~= "table" then
      bridge.fail("bad_args", "ack_notes must be a list of note ids")
    end
    for _, id in ipairs(args.ack_notes) do
      if type(id) ~= "number" then bridge.fail("bad_args", "ack_notes must be a list of note ids") end
    end
    if notes.ack(args.ack_notes) > 0 then changed = true end
  end
  if thinking ~= nil and run.state() == "running" then
    panel.set_thinking(thinking)
    changed = true
  end
  if rate ~= nil and run.state() ~= "idle" then
    panel.set_rate_target(run.current().run_id, rate.item, rate.per_s, rate.unit)
    changed = true
  end
  if changed then gui.refresh_all() end
  run.note_poll()
  local r = run.current()
  local pending = notes.pending()
  return with_game_events(args, {
    state = r.state,
    run_id = r.run_id,
    objective = r.objective,
    command = runner.summary(),
    last_ended = r.last_ended,
    paused = game.tick_paused,
    tick = game.tick,
    notes = #pending > 0 and pending or nil,
    lineage_id = storage.lineage_id,
    choice = r.choice,
    models_set = panel.choices() ~= nil or nil,
  })
end)

-- ap_start {run_id, pause_while_thinking?, model?, player?}: model (a string) and player
-- ("claude" | "local" | "codex" | "agy" | "gemini") are display only (the panel's model line); none: no line.
-- ap_start {run_id, pause_while_thinking?}: the run option pause_while_thinking (a boolean; left
-- out: true) says whether the game pauses whenever no command runs (true) or keeps running
-- between commands (false: the player's decision, 2026-12-09; run.lua). Reply: {paused,
-- pause_while_thinking}.
bridge.register("ap_start", function(args)
  local run_id = bridge.string_arg(args, "run_id")
  local pause = args.pause_while_thinking
  if pause ~= nil and type(pause) ~= "boolean" then
    bridge.fail("bad_args", "pause_while_thinking must be true or false")
  end
  if not run.start(run_id, pause) then
    local r = run.current()
    bridge.fail("no_run", "no requested run " .. run_id .. " (state " .. r.state .. ")")
  end
  runner.reset()
  events.reset()
  watch.reset()
  danger.reset()
  panel.reset_run()
  panel.set_model(args.model, args.player)
  gui.refresh_all()
  return {paused = game.tick_paused, pause_while_thinking = run.pauses_while_thinking()}
end)

bridge.register("ap_end", function(args)
  local run_id = bridge.string_arg(args, "run_id")
  local reason = bridge.string_arg(args, "reason")
  local r = run.current()
  if r.state == "idle" or r.run_id ~= run_id then
    bridge.fail("no_run", "no live run " .. run_id .. " (state " .. r.state .. ")")
  end
  run.finish(reason)
  return {}
end)

-- ap_setup {lineage_id?}: the game's facts for the run's setup record, with its lineage id: the
-- id of this game's line of saves. A fresh map has none; the first ap_setup gives one (the
-- companion's random proposal: the game itself has no randomness a fresh map with the same seed
-- would not repeat) and it is kept in storage, so every save of this game, checkpoints included,
-- carries it and later ap_setups return it (a proposal then changes nothing). The companion keys
-- Claude's own stored plans by it: a new fresh map starts with none. lineage_new: set just now.
bridge.register("ap_setup", function(args)
  local out = observe.setup()
  local proposed = args.lineage_id
  local fresh = false
  if storage.lineage_id == nil and type(proposed) == "string" and
     proposed:match("^[%w_-]+$") and #proposed >= 8 and #proposed <= 64 then
    storage.lineage_id = proposed
    fresh = true
  end
  out.lineage_id = storage.lineage_id
  if fresh then out.lineage_new = true end
  return out
end)

-- The run's player and character for observation commands, and the death state (runner.dead)
-- while the character is dead; fails no_run / no_character.
local function observed()
  if run.state() == "idle" then bridge.fail("no_run", "no run") end
  local player, character = runner.resolve()
  local dead = nil
  if character == nil then dead = runner.dead() end
  if player == nil and character == nil and dead == nil then
    bridge.fail("no_character", "the run's player has no character")
  end
  return player, character, dead
end

-- The run's character for observations that look around it; while dead, fails `dead` with what
-- to do (runner.dead_detail).
local function observed_character()
  local _, character, dead = observed()
  if character == nil then
    if dead ~= nil then bridge.fail("dead", runner.dead_detail(dead)) end
    bridge.fail("no_character", "the run's player has no character")
  end
  return character
end

-- {}: the character's own state (observe.self), with `corpses` (runner.corpses) when the run's
-- character left any; while dead, the death state instead (observe.dead_self: ticks to the
-- respawn, the respawn point, the corpses and what they hold). The crafting queue's crafts
-- finished since the last observe_self (crafted_since_last_look {recipe = crafts}) and, when the
-- game holds the queue because a finished craft does not fit, crafting_held = "inventory_full"
-- (scripts/crafting.lua; mod storage only).
bridge.register("ap_observe_self", function(args)
  local player, character, dead = observed()
  if character == nil and dead ~= nil then
    return observe.dead_self(player, dead, runner.corpses(), runner.respawn_position(dead))
  end
  local out = observe.self(player, character)
  if character ~= nil and character.valid then
    crafting.look(character)
    local since = crafting.since_look()
    if next(since) then out.crafted_since_last_look = since end
    if crafting.held() then out.crafting_held = "inventory_full" end
  end
  local corpses = runner.corpses()
  if #corpses > 0 then out.corpses = corpses end
  -- the armour's roboport network (robots out, ghosts in range), when the character has one
  if character ~= nil and character.valid then
    local personal = construction.personal(character)
    if personal then out.personal_network = personal end
  end
  return out
end)

bridge.register("ap_scan", function(args)
  local radius = args.radius
  if radius == nil then radius = 32 end
  if type(radius) ~= "number" or radius ~= radius or radius <= 0 then
    bridge.fail("bad_args", "radius must be a positive number (at most 64)")
  end
  local types = args.types
  if types ~= nil then
    if type(types) ~= "table" or #types == 0 or #types > observe.MAX_TYPES then
      bridge.fail("bad_args", "types must be a list of 1 to " .. observe.MAX_TYPES ..
                  " entity types, e.g. [\"furnace\", \"container\"]")
    end
    local n = 0
    for _ in pairs(types) do n = n + 1 end
    if n ~= #types then bridge.fail("bad_args", "types must be a list, not an object") end
    local known = observe.known_entity_types()
    -- common words for a type (live run 2026-12-16: "spawner", "chest", "belt", "wall")
    local WORDS = {spawner = "unit-spawner", nest = "unit-spawner", worm = "turret",
                   chest = "container", belt = "transport-belt", wall = "wall",
                   turret = "ammo-turret", pole = "electric-pole", pipe = "pipe"}
    for i, t in ipairs(types) do
      if type(t) == "string" and known and not known[t] and WORDS[t] then
        types[i] = WORDS[t]
        t = WORDS[t]
      end
      if type(t) ~= "string" or t == "" then
        bridge.fail("bad_args", "types must be entity type names (strings)")
      end
      if known and not known[t] then
        -- an entity name where a type was meant (live run 2026-12-13: "stone-furnace",
        -- "steam-engine"): its type
        local ok, p = pcall(function() return prototypes.entity[t] end)
        if ok and p ~= nil and known[p.type] then
          types[i] = p.type
        else
          bridge.fail("bad_args", "unknown entity type " .. t)
        end
      end
    end
  end
  local character = observed_character()
  local centre = character
  local surface = character.surface
  if args.surface ~= nil then
    local why
    surface, why = surfaces.lookup(character.force, args.surface, character)
    if surface == nil then bridge.fail("bad_args", why) end
  end
  local at = targets.finite(args.x) and targets.finite(args.y)
  if (args.x ~= nil or args.y ~= nil) and not at then
    bridge.fail("bad_args", "x and y go together: the centre of the scan")
  end
  if surface ~= character.surface and not at then
    bridge.fail("bad_args", "scan of another surface needs x and y (the centre, in remote view)")
  end
  if at then  -- remote view: centred on (x, y), charted ground only
    centre = {position = {x = args.x, y = args.y}, force = character.force, surface = surface}
  end
  return observe.scan(centre, radius, types)
end)

-- {technology?}: the force's research (observe.research): current, progress, queue, what can be
-- researched now; with technology, that one in detail.
bridge.register("ap_research", function(args)
  local name = args.technology
  if name ~= nil and (type(name) ~= "string" or name == "") then
    bridge.fail("bad_args", "technology must be a technology name")
  end
  local force = runner.force(observed())
  local out, why = observe.research(force, name)
  if out == nil then bridge.fail("bad_args", why) end
  return out
end)

-- {item, x?, y?, radius? 1..256 (default 64), depth? 1..5 (default 3)}: the item's supply chain
-- followed backwards near a place (default: the character), as facts and a verdict
-- (scripts/trace.lua). Reads only (mod storage: the machines' last products_finished, belt probes).
bridge.register("ap_trace", function(args)
  local item = args.item
  local ok, p = pcall(function()
    return prototypes.item[item] or prototypes.fluid[item]
  end)
  if type(item) ~= "string" or not ok or p == nil then
    bridge.fail("bad_args", "item must be an item or fluid name, got " .. tostring(item))
  end
  local function int_arg(name, default, lo, hi)
    local v = args[name]
    if v == nil then return default end
    if type(v) ~= "number" or v ~= math.floor(v) or v < lo or v > hi then
      bridge.fail("bad_args", name .. " must be a whole number from " .. lo .. " to " .. hi)
    end
    return v
  end
  local radius = int_arg("radius", trace.DEFAULT_RADIUS, 1, trace.MAX_RADIUS)
  local depth = int_arg("depth", trace.DEFAULT_DEPTH, 1, trace.MAX_DEPTH)
  local character = observed_character()
  local origin = character.position
  if args.x ~= nil or args.y ~= nil then
    if not (targets.finite(args.x) and targets.finite(args.y)) then
      bridge.fail("bad_args", "give both x and y (numbers), or neither")
    end
    origin = {x = args.x, y = args.y}
  end
  local sight = honesty.sight(character.force, character.surface)
  return trace.read(character.force, character.surface, {x = origin.x, y = origin.y}, item, radius,
                    depth, function(b) return sight.entity(b) end)
end)

-- {items = {name, ...} (1..5), nearest? 1..10 (default 3)}: where the items are stored
-- (scripts/stock.lua): the force's chests, vehicles and finished-output slots holding each one on
-- the character's surface, total and the nearest few. Reads only.
bridge.register("ap_stock", function(args)
  local items = args.items
  if type(items) ~= "table" or #items < 1 or #items > stock.MAX_ITEMS then
    bridge.fail("bad_args", "items must be a list of 1 to " .. stock.MAX_ITEMS .. " item names")
  end
  for _, n in ipairs(items) do
    local ok, p = pcall(function() return prototypes.item[n] end)
    if type(n) ~= "string" or not ok or p == nil then
      bridge.fail("bad_args", "unknown item " .. tostring(n))
    end
  end
  local nearest = args.nearest
  if nearest == nil then nearest = stock.DEFAULT_NEAREST end
  if type(nearest) ~= "number" or nearest < 1 or nearest > stock.MAX_NEAREST or nearest % 1 ~= 0 then
    bridge.fail("bad_args", "nearest must be an integer from 1 to " .. stock.MAX_NEAREST)
  end
  local character = observed_character()
  return stock.find(character.force, character.surface, character.position, items, nearest)
end)

-- {seconds? 60..600, default 300}: science per minute (scripts/spm.lua): full sets consumed by labs
-- per minute (the lowest consumption among the current research's packs), per-pack made and
-- consumed, which pack limits it, and the labs.
bridge.register("ap_spm", function(args)
  local seconds = args.seconds
  if seconds == nil then seconds = spm.DEFAULT_SECONDS end
  if type(seconds) ~= "number" or seconds < spm.MIN_SECONDS or seconds > spm.MAX_SECONDS then
    bridge.fail("bad_args", "seconds must be between " .. spm.MIN_SECONDS .. " and " .. spm.MAX_SECONDS)
  end
  local character = observed_character()
  return spm.read(character.force, seconds, character.surface, true)
end)

-- {unit_number} or {x, y, name}: one entity in detail (observe.entity), as a player hovering over
-- it or opening it sees it. Any entity within observe.MAX_RADIUS (64, scan's largest radius: about
-- what a player sees on screen) of the character, on its surface, that the force can see (its
-- own, or in a charted chunk: honesty.visible); inventories only for the character's own force
-- (a player can't open another force's buildings). Farther than that: only in a charted chunk the
-- force watches now (honesty.chunk_watched: radar coverage, as belt_line), else the refusal says
-- where it is. By unit_number the force's own buildings are found anywhere on the surface
-- (targets.find). An entity the force can't see gets the same answer as no entity at all, so the
-- reply never tells what is in an uncharted chunk.
bridge.register("ap_entity", function(args)
  local real = observed_character()
  local character = real
  local remote = nil
  if args.surface ~= nil then
    local surface, why = surfaces.lookup(real.force, args.surface, real)
    if surface == nil then bridge.fail("bad_args", why) end
    if surface ~= real.surface then
      remote = surface
      if args.unit_number == nil and not (targets.finite(args.x) and targets.finite(args.y)) then
        bridge.fail("bad_args", "an entity of another surface: give x, y and name (remote view)")
      end
      character = {position = {x = args.x or 0, y = args.y or 0}, force = real.force,
                   surface = surface}
    end
  end
  local e, why
  if remote ~= nil and args.unit_number ~= nil then
    local ok, found = pcall(function() return game.get_entity_by_unit_number(args.unit_number) end)
    if ok and found ~= nil and found.valid and found.surface == remote then
      e = found
      character.position = e.position
    else
      why = "no entity with unit_number " .. tostring(args.unit_number) .. " on " .. remote.name ..
            " (give x, y and name)"
    end
  else
    e, why = targets.find({character = character}, args)
  end
  if e ~= nil and not honesty.visible(character.force, character.surface, e) then
    if args.unit_number ~= nil then
      why = targets.not_found(args.unit_number)
    else
      why = "no " .. args.name .. " within 0.5 tiles of (" .. args.x .. ", " .. args.y .. ")"
    end
    e = nil
  end
  if e == nil then bridge.fail("bad_args", why) end
  local remote_read = false
  if remote == nil and e.surface ~= character.surface then
    bridge.fail("bad_args", e.name .. " is on " .. e.surface.name .. ", not your surface: give "
                .. "surface = \"" .. e.surface.name .. "\" (remote view)")
  end
  if remote == nil and geom.distance(character.position, e.position) > observe.MAX_RADIUS then
    -- beyond sight: in a charted chunk the force watches now (radar coverage) it is read as the
    -- map shows it; else the refusal says where it is (the force sees it: its own, or charted)
    local c = honesty.chunk_of(e.position)
    if honesty.chunk_charted(character.force, character.surface, c.x, c.y) and
       honesty.chunk_watched(character.force, character.surface, c.x, c.y) then
      remote_read = true
    else
      local d = geom.distance(character.position, e.position)
      local p = belts.pos_of(e.position)
      bridge.fail("bad_args", string.format(
        "%s is at (%s, %s), %d tiles from you: farther than %d tiles and not in a chunk your "
        .. "radars watch; walk closer to inspect it", e.name, tostring(p.x), tostring(p.y),
        math.floor(d + 0.5), observe.MAX_RADIUS))
    end
  end
  local out = observe.entity(character, e)
  if remote_read and type(out) == "table" then out.remote = "radar" end
  return out
end)

-- {unit_number | x, y, max_belts?}: the belt line through one belt (belt_line.read), as facts. The
-- belt must be one the force can see within observe.MAX_RADIUS of the character, or farther in a
-- charted chunk the force watches now (honesty.chunk_watched: radar coverage); remote view with
-- `surface`: any charted belt. The walk follows belts the force can see.
bridge.register("ap_belt_line", function(args)
  local real = observed_character()
  local character = real
  if args.surface ~= nil then
    local surface, why = surfaces.lookup(real.force, args.surface, real)
    if surface == nil then bridge.fail("bad_args", why) end
    if surface ~= real.surface then
      if args.unit_number == nil and not (targets.finite(args.x) and targets.finite(args.y)) then
        bridge.fail("bad_args", "a belt of another surface: give x and y (remote view)")
      end
      character = {position = {x = args.x or 0, y = args.y or 0}, force = real.force,
                   surface = surface}
    end
  end
  local BELT_TYPES = {"transport-belt", "underground-belt", "splitter", "lane-splitter"}
  local e, started_from, snapped_from
  if args.unit_number ~= nil then
    local found = targets.find({character = character}, {unit_number = args.unit_number})
    if found ~= nil and found.valid and found.surface == character.surface then e = found end
    -- an inserter's unit_number: the belt it drops on, else the one it picks from (live run
    -- 2026-12-14: reads were refused for an inserter's number)
    if e ~= nil and e.type == "inserter" and not belts.valid(e) then
      local drop, pick = e.drop_target, e.pickup_target
      if drop ~= nil and belts.valid(drop) then
        e, started_from = drop, "inserter " .. args.unit_number .. "'s drop belt"
      elseif pick ~= nil and belts.valid(pick) then
        e, started_from = pick, "inserter " .. args.unit_number .. "'s pickup belt"
      end
    end
  elseif targets.finite(args.x) and targets.finite(args.y) then
    local found = character.surface.find_entities_filtered{
      area = {{args.x - 0.5, args.y - 0.5}, {args.x + 0.5, args.y + 0.5}},
      type = BELT_TYPES, limit = 1}
    e = found[1]
    if e == nil then   -- a point beside a belt: the nearest belt within 2 tiles
      local best, bd = nil, nil
      for _, b in pairs(character.surface.find_entities_filtered{
          area = {{args.x - 2, args.y - 2}, {args.x + 2, args.y + 2}}, type = BELT_TYPES}) do
        local d = geom.distance({x = args.x, y = args.y}, b.position)
        if bd == nil or d < bd then best, bd = b, d end
      end
      if best ~= nil then
        e = best
        started_from = "nearest belt, " .. math.floor(bd + 0.5) .. " tile" ..
                       (math.floor(bd + 0.5) == 1 and "" or "s") .. " away"
        snapped_from = {x = args.x, y = args.y}
      end
    end
  end
  if e ~= nil and (not belts.valid(e) or not honesty.visible(character.force, character.surface, e)) then
    e, snapped_from = nil, nil
  end
  if e == nil then
    if args.unit_number == nil and targets.finite(args.x) and targets.finite(args.y) then
      -- the nearest belts the force sees, so the next call can name one
      local sight = honesty.sight(character.force, character.surface)
      local _, why = belts.at_point(character.surface, args.x, args.y,
                                    function(b) return sight.entity(b) end, "belt")
      bridge.fail("bad_args", "no belt there: " .. tostring(why))
    end
    bridge.fail("bad_args", "no belt there (give the unit_number of a belt, underground belt or "
                .. "splitter, or x and y on one) within " .. observe.MAX_RADIUS .. " tiles of you")
  end
  local remote_read = false
  if character == real and geom.distance(real.position, e.position) > observe.MAX_RADIUS then
    -- beyond sight: a belt in a charted chunk the force watches now (radar coverage) is read
    local c = honesty.chunk_of(e.position)
    if honesty.chunk_charted(real.force, real.surface, c.x, c.y) and
       honesty.chunk_watched(real.force, real.surface, c.x, c.y) then
      remote_read = true
    else
      local p = belts.pos_of(e.position)
      bridge.fail("bad_args", string.format(
        "%s %d is at (%s, %s), %d tiles from you: farther than %d tiles and not in a chunk your "
        .. "radars watch; walk closer to read its line", e.name, e.unit_number, tostring(p.x),
        tostring(p.y), math.floor(geom.distance(real.position, e.position) + 0.5),
        observe.MAX_RADIUS))
    end
  end
  local max = args.max_belts
  if max ~= nil and not (type(max) == "number" and max >= 1) then
    bridge.fail("bad_args", "max_belts must be a positive number")
  end
  local sight = honesty.sight(character.force, character.surface)
  local out = belt_line.read(character, e, max, function(b) return sight.entity(b) end)
  if remote_read then out.remote = "radar" end
  if started_from ~= nil then out.started_from = started_from end
  if snapped_from ~= nil then out.snapped_from = snapped_from end
  out.tick = game.tick
  return out
end)

-- {unit_number}: a building's circuit settings, its wires and the signals on its networks (what a
-- player sees hovering over it), within the same sight as ap_entity. Reads only.
bridge.register("ap_circuit", function(args)
  local character = observed_character()
  if args.unit_number == nil then bridge.fail("bad_args", "unit_number is required") end
  local e, why = targets.find({character = character}, {unit_number = args.unit_number})
  if e ~= nil and not honesty.visible(character.force, character.surface, e) then
    e, why = nil, targets.not_found(args.unit_number)
  elseif e ~= nil and (e.surface ~= character.surface
                       or geom.distance(character.position, e.position) > observe.MAX_RADIUS) then
    local p = belts.pos_of(e.position)
    e, why = nil, e.name .. " is at (" .. p.x .. ", " .. p.y .. "), farther than " ..
                  observe.MAX_RADIUS .. " tiles from you: walk closer to read it"
  end
  if e == nil then bridge.fail("bad_args", why) end
  return circuit_actions.read(e)
end)

-- {recipe | item | entity | technology}: what a player reads about a prototype in the game
-- (crafting menu tooltips, Factoriopedia, the technology screen). Reads prototypes only.
bridge.register("ap_data", function(args)
  local player, character, dead = observed()
  local out, why = observe.data(runner.force(player, character, dead), character, args)
  if out == nil then bridge.fail("bad_args", why) end
  return out
end)

-- {what = "prototypes", part? = 1}: every recipe, item, placeable entity and technology's
-- player-relevant facts (observe.dump), in parts; the reply's `parts` says how many. Reads
-- prototypes only; needs no run (the snapshot script reads it with no run), and the force is the
-- run's character's force when there is one, else "player" (its recipes' enabled flags and
-- technologies' researched flags).
bridge.register("ap_dump", function(args)
  if args.what ~= "prototypes" then bridge.fail("bad_args", "what must be \"prototypes\"") end
  local part = args.part
  if part == nil then part = 1 end
  if type(part) ~= "number" or part ~= math.floor(part) then
    bridge.fail("bad_args", "part must be a whole number (1, 2, ...)")
  end
  local force = (game.forces or {})["player"]
  if run.state() ~= "idle" then
    local player, character = runner.resolve()
    local ctl = character or player
    if ctl ~= nil then force = ctl.force end
  end
  local out, why = observe.dump(force, part)
  if out == nil then bridge.fail("bad_args", why) end
  return out
end)

-- {items?, fluids?, seconds? = 60 | 600 | 3600}: the force's production statistics on the
-- character's surface (observe.production), as the production window (P) shows them.
bridge.register("ap_production", function(args)
  local character = observed_character()
  local seconds = args.seconds
  if seconds == nil then seconds = 60 end
  if observe.PRECISION[seconds] == nil then
    bridge.fail("bad_args", "seconds must be 60, 600 or 3600 (the production window's 1 m, 10 m "
                .. "and 1 h)")
  end
  local function names(key, protos)
    local list = args[key]
    if list == nil then return {} end
    if type(list) ~= "table" then bridge.fail("bad_args", key .. " must be a list of names") end
    local n = 0
    for _ in pairs(list) do n = n + 1 end
    if n ~= #list or #list > observe.MAX_PRODUCTION_NAMES then
      bridge.fail("bad_args", key .. " must be a list of at most " ..
                  observe.MAX_PRODUCTION_NAMES .. " names")
    end
    for _, name in ipairs(list) do
      local ok, p = pcall(function() return protos[name] end)
      if type(name) ~= "string" or not ok or p == nil then
        bridge.fail("bad_args", "unknown " .. key:sub(1, -2) .. " " .. tostring(name))
      end
    end
    return list
  end
  local items, fluids = names("items", prototypes.item), names("fluids", prototypes.fluid)
  if #items == 0 and #fluids == 0 then
    bridge.fail("bad_args", "give items (and / or fluids): a list of names, e.g. "
                .. "[\"iron-plate\"]")
  end
  local surface = nil
  if args.surface ~= nil then
    local why
    surface, why = surfaces.lookup(character.force, args.surface, character)
    if surface == nil then bridge.fail("bad_args", why) end
  end
  return observe.production(character, items, fluids, seconds, surface)
end)

-- {x1, y1, x2, y2}: an area of at most `max_side` tiles per side (x1 < x2, y1 < y2), whole
-- tiles when `whole`.
local function area_arg(args, max_side, whole)
  local a = {}
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    local v = args[k]
    if type(v) ~= "number" or v ~= v or v == math.huge or v == -math.huge then
      bridge.fail("bad_args", "give x1, y1, x2, y2: the area's corners (numbers)")
    end
    if whole and v ~= math.floor(v) then
      bridge.fail("bad_args", k .. " must be a whole number (tile edges)")
    end
    a[k] = v
  end
  if a.x2 <= a.x1 or a.y2 <= a.y1 then
    bridge.fail("bad_args", "x2 must be greater than x1 and y2 greater than y1")
  end
  if a.x2 - a.x1 > max_side or a.y2 - a.y1 > max_side then
    bridge.fail("bad_args", "the area is at most " .. max_side .. " tiles per side: split it")
  end
  return a
end

-- The run's character (or player) for observations that read the force's world; while dead on
-- the test server (no player), nil with the dead character's force and surface.
-- With args.surface (a surface name, a platform name or index: surfaces.lua), the surface is
-- that one: a read in remote view of a surface the force has buildings on.
local function observer(args)
  local player, character, dead = observed()
  local ctl = character or player
  local force, surface
  if ctl == nil then force, surface = dead.force, dead.surface else force, surface = ctl.force, ctl.surface end
  if args ~= nil and args.surface ~= nil then
    local s, why = surfaces.lookup(force, args.surface, {surface = surface})
    if s == nil then bridge.fail("bad_args", why) end
    surface = s
  end
  if ctl == nil then return nil, force, surface end
  return ctl, force, surface
end

-- {x1, y1, x2, y2} (at most 256 tiles per side): the force's buildings there as alt-mode shows
-- them (observe.area_status).
bridge.register("ap_area_status", function(args)
  local area = area_arg(args, observe.MAX_AREA_SIDE, false)
  local _, force, surface = observer(args)
  return observe.area_status(force, surface, area)
end)

-- {surface?}: the factory's production modules at a glance, from the machine sweep's state
-- (overview.read: no entity is read).
bridge.register("ap_overview", function(args)
  local _, force, surface = observer(args)
  return overview.read(surface, force)
end)

-- {items?, x1, y1, x2, y2?}: per item produced / consumed / demanded per second and the shortest
-- supply traced upstream (supply.supply); the area is optional (default: the force's machines).
bridge.register("ap_supply", function(args)
  local area = nil
  if args.x1 ~= nil or args.y1 ~= nil or args.x2 ~= nil or args.y2 ~= nil then
    area = area_arg(args, observe.MAX_AREA_SIDE, false)
  end
  local items = args.items
  if items ~= nil then
    if type(items) ~= "table" or #items > supply.MAX_ITEMS then
      bridge.fail("bad_args", "items must be a list of at most " .. supply.MAX_ITEMS .. " names")
    end
    for _, n in ipairs(items) do
      local ok, p = pcall(function() return prototypes.item[n] end)
      if type(n) ~= "string" or not ok or p == nil then
        bridge.fail("bad_args", "unknown item " .. tostring(n))
      end
    end
  end
  local _, force, surface = observer(args)
  return supply.supply(force, surface, area, items)
end)

-- {x1, y1, x2, y2, seconds?}: the area is watched from now on; per machine group the share of
-- time in each state over the last seconds, its full-speed flows, and the belts crossing the
-- area's edge (efficiency.read).
tick_efficiency = perf.wrap("tick_efficiency", function()
  -- observer() fails outside a run: the areas keep being sampled for the player force on nauvis
  local ok, _, force, surface = pcall(observer)
  if not ok then force, surface = game.forces["player"], game.surfaces["nauvis"] end
  if force and surface then efficiency.on_tick(force, surface) end
end)
bridge.register("ap_efficiency", function(args)
  local area = area_arg(args, observe.MAX_AREA_SIDE, false)
  local seconds = args.seconds
  if seconds ~= nil and (type(seconds) ~= "number" or seconds < 1) then
    bridge.fail("bad_args", "seconds must be a number of at least 1")
  end
  local _, force, surface = observer(args)
  return efficiency.read(force, surface, area, seconds)
end)

-- {x?, y?, radius?}: the force's logistic networks (near a point, else all), their robots and
-- storage, what waits for robots and what blocks it (construction.read). Reads only.
-- {logistics = true}: the base as robots keep it (logistics.read). {targets = {item = min}}: sets
-- the surface's target stock (mod storage; {} clears) and returns the logistics read.
-- {ready = true}: the robot-ready verdict (logistics.verdict) with the defence rating.
bridge.register("ap_network", function(args)
  local modes = 0
  for _, k in ipairs({"logistics", "targets", "ready"}) do
    if args[k] ~= nil and args[k] ~= false then modes = modes + 1 end
  end
  if modes > 1 then bridge.fail("bad_args", "give one of logistics, targets, ready") end
  if modes == 1 then
    if args.x ~= nil or args.radius ~= nil then
      bridge.fail("bad_args", "logistics, targets and ready read the whole surface: no x, y, radius")
    end
    local _, force, surface = observer(args)
    if args.targets ~= nil then
      local why = logistics.set_targets(surface, args.targets)
      if why then bridge.fail("bad_args", why) end
    end
    local v = logistics.read(force, surface)
    if args.ready then
      local out = logistics.verdict(v, rating.read(force, surface))
      out.surface = surface.name
      return out
    end
    return v
  end
  local ok = true
  if args.x ~= nil or args.y ~= nil then
    ok = targets.finite(args.x) and targets.finite(args.y)
  end
  if not ok then bridge.fail("bad_args", "x and y (numbers) go together") end
  if args.radius ~= nil and (not targets.finite(args.radius) or args.radius <= 0) then
    bridge.fail("bad_args", "radius must be a positive number")
  end
  local _, force, surface = observer(args)
  local _, character = observed()
  return construction.read(force, surface, character, args)
end)

-- {x1, y1, x2, y2}: the measured limit of each machine group, belt run and inserter group in the
-- area, and what the next unlocked tier would change (supply.bottlenecks).
bridge.register("ap_bottlenecks", function(args)
  local area = area_arg(args, observe.MAX_AREA_SIDE, false)
  local _, force, surface = observer(args)
  return supply.bottlenecks(force, surface, area)
end)

-- {unit_number?}: that pole's electric network, else every network with a pole of the force
-- (observe.power).
bridge.register("ap_power", function(args)
  local _, force, surface = observer(args)
  local pole = nil
  if args.unit_number ~= nil then
    local n = args.unit_number
    if not targets.finite(n) or n <= 0 or n ~= math.floor(n) then
      bridge.fail("bad_args", "unit_number must be a positive integer (one of your poles)")
    end
    for _, e in pairs(surface.find_entities_filtered{type = "electric-pole", force = force}) do
      if e.valid and e.unit_number == n then pole = e end
    end
    if pole == nil then bridge.fail("bad_args", "no pole of yours with unit_number " .. n) end
  end
  return observe.power(force, surface, pole)
end)

-- {radius? = 512}: the pollution around the force's spawn (observe.pollution), with the attacks
-- counted since the run started (events.lua).
bridge.register("ap_pollution", function(args)
  local radius = args.radius
  if radius == nil then radius = 512 end
  if type(radius) ~= "number" or radius ~= radius or radius <= 0 or
     radius > observe.MAX_POLLUTION_RADIUS then
    bridge.fail("bad_args", "radius must be a number from 1 to " .. observe.MAX_POLLUTION_RADIUS)
  end
  local _, force, surface = observer(args)
  return observe.pollution(force, surface, radius, events.attack_counts())
end)

-- {x?, y?, radius?}: enemy units, spawners, worms and bases near a point (default: the
-- character), only what the force has charted or the character sees (bases.read).
-- {defence = true}: the defence rating instead (rating.read): the force's sites against the
-- units the evolution sends, the evolution's trend, the nests absorbing pollution.
bridge.register("ap_enemies", function(args)
  if args.defence ~= nil and args.defence ~= false then
    if args.defence ~= true then bridge.fail("bad_args", "defence must be true or false") end
    local _, force, surface = observer(args)
    return rating.read(force, surface)
  end
  for _, k in ipairs({"x", "y"}) do
    if args[k] ~= nil and not targets.finite(args[k]) then bridge.fail("bad_args", k .. " must be a number") end
  end
  if args.radius ~= nil and (not targets.finite(args.radius) or args.radius <= 0) then
    bridge.fail("bad_args", "radius must be a positive number")
  end
  local _, force, surface = observer(args)
  local _, character = observed()
  return bases.read(force, surface, character, args)
end)

-- {id?, unit_number?, station?, limit?}: the force's trains (state, station, schedule, cargo,
-- fuel, speed, position) and train stops (name, limit, trains on their way) (trains.read).
bridge.register("ap_trains", function(args)
  for _, k in ipairs({"id", "unit_number", "limit"}) do
    local v = args[k]
    if v ~= nil and (not targets.finite(v) or v ~= math.floor(v) or v <= 0) then
      bridge.fail("bad_args", k .. " must be a positive integer")
    end
  end
  if args.station ~= nil and (type(args.station) ~= "string" or args.station == "") then
    bridge.fail("bad_args", "station must be a stop's name")
  end
  local _, force, surface = observer(args)
  return trains.read(force, surface, args)
end)

-- The force's rocket silos on the observer's surface (space.silos): status, parts, auto-launch,
-- cargo.
bridge.register("ap_rocket_silos", function(args)
  local _, force, surface = observer(args)
  return space.silos(force, surface)
end)

-- {platforms?, start?, names?}: every surface the force has buildings on (surfaces.read):
-- buildings, power, labs, alerts, the character's surface; the platforms one line by state unless
-- platforms = true; pages of surfaces.PAGE; names = true: the names only.
bridge.register("ap_surfaces", function(args)
  for _, k in ipairs({"platforms", "names"}) do
    if args[k] ~= nil and type(args[k]) ~= "boolean" then
      bridge.fail("bad_args", k .. " must be true or false")
    end
  end
  if args.start ~= nil and (not targets.finite(args.start) or args.start ~= math.floor(args.start)
                            or args.start <= 0) then
    bridge.fail("bad_args", "start must be a positive integer")
  end
  local player, character, dead = observed()
  local force = runner.force(player, character, dead)
  return surfaces.read(force, character, player, args)
end)

-- {name? | index?, full?, start?, limit?}: the force's space platforms (space.platforms): one
-- short line each, or full rows (state, route, speed, schedule, hub inventory and requests,
-- thrusters, damage, ghosts) by name, index or full.
bridge.register("ap_platforms", function(args)
  if args.name ~= nil and (type(args.name) ~= "string" or args.name == "") then
    bridge.fail("bad_args", "name must be a platform's name")
  end
  if args.full ~= nil and type(args.full) ~= "boolean" then
    bridge.fail("bad_args", "full must be true or false")
  end
  for _, k in ipairs({"index", "limit", "start"}) do
    local v = args[k]
    if v ~= nil and (not targets.finite(v) or v ~= math.floor(v) or v <= 0) then
      bridge.fail("bad_args", k .. " must be a positive integer")
    end
  end
  local _, force = observer()
  return space.platforms(force, args)
end)

-- The force's cargo landing pads on the observer's surface (space.pads).
bridge.register("ap_landing_pad", function(args)
  local _, force, surface = observer(args)
  return space.pads(force, surface)
end)

-- {x1, y1, x2, y2} (whole tiles, at most 64 per side): terrain, resources and entities for the
-- companion's planning tools (observe.tiles).
bridge.register("ap_tiles", function(args)
  local area = area_arg(args, observe.MAX_TILES_SIDE, true)
  local _, force, surface = observer(args)
  return observe.tiles(force, surface, area)
end)

-- {recipe}: products_finished of every machine of the force on that recipe (observe.finished).
bridge.register("ap_finished", function(args)
  local recipe = args.recipe
  if type(recipe) ~= "string" or recipe == "" then
    bridge.fail("bad_args", "recipe must be a recipe name")
  end
  local ok, p = pcall(function() return prototypes.recipe[recipe] end)
  if not ok or p == nil then bridge.fail("bad_args", "unknown recipe " .. recipe) end
  local _, force, surface = observer(args)
  return observe.finished(force, surface, recipe)
end)

-- {x1, y1, x2, y2}? | {radius, x?, y?}?, types?, page?, resource?: the map view (map.view): ore
-- patches, enemy bases and the force's buildings over the charted area (or that part of it),
-- nearest to the character first, paged. Reads only (mod storage: map.lua's per-chunk cache).
bridge.register("ap_map", function(args)
  local ctl, force, surface = observer(args)
  local _, _, dead = observed()
  local from
  if ctl ~= nil then
    from = ctl.position
  else
    from = runner.respawn_position(dead)
  end
  local view = {page = 1, kinds = {}}
  local remote = ctl ~= nil and args.surface ~= nil and surface ~= ctl.surface
  if remote then from = {x = 0, y = 0} end   -- another surface: distances are from its origin
  local has_area = args.x1 ~= nil or args.y1 ~= nil or args.x2 ~= nil or args.y2 ~= nil
  if has_area and args.radius ~= nil then
    bridge.fail("bad_args", "give an area (x1, y1, x2, y2) or a radius (with x, y), not both")
  end
  if has_area then
    view.area = area_arg(args, map.MAX_SIDE, false)
  elseif args.radius ~= nil then
    local r = args.radius
    if not targets.finite(r) or r <= 0 or r > map.MAX_SIDE / 2 then
      bridge.fail("bad_args", "radius must be a number from 1 to " .. (map.MAX_SIDE / 2))
    end
    view.radius = r
    view.centre = {x = from.x, y = from.y}
    if args.x ~= nil or args.y ~= nil then
      if not (targets.finite(args.x) and targets.finite(args.y)) then
        bridge.fail("bad_args", "x and y (the radius's centre) must both be numbers")
      end
      view.centre = {x = args.x, y = args.y}
    end
  elseif args.x ~= nil or args.y ~= nil then
    bridge.fail("bad_args", "x and y go with radius (the centre of the circle)")
  end
  local types = args.types
  if types == nil then types = {"resources", "enemies", "buildings"} end
  if type(types) ~= "table" or #types == 0 then
    bridge.fail("bad_args", "types must be a list of resources, enemies and / or buildings")
  end
  for _, t in pairs(types) do
    if type(t) ~= "string" or not map.KINDS[t] then
      bridge.fail("bad_args", "types must be a list of resources, enemies and / or buildings")
    end
    view.kinds[t] = true
  end
  if args.page ~= nil then
    local p = args.page
    if not targets.finite(p) or p < 1 or p ~= math.floor(p) then
      bridge.fail("bad_args", "page must be a whole number (1, 2, ...)")
    end
    view.page = p
  end
  if args.resource ~= nil then
    local name = args.resource
    local ok, p = pcall(function() return prototypes.entity[name] end)
    if type(name) ~= "string" or not ok or p == nil or p.type ~= "resource" then
      bridge.fail("bad_args", "resource must be a resource name, e.g. iron-ore")
    end
    view.resource = name
  end
  if remote then
    if view.centre then from = view.centre
    elseif view.area then
      from = {x = (view.area.x1 + view.area.x2) / 2, y = (view.area.y1 + view.area.y2) / 2}
    end
  end
  return map.view(force, surface, from, view)
end)

-- {resource, x1, y1, x2, y2} (whole tiles, at most 256 per side): that resource's tiles in the
-- charted part of the area as run-length rows, with amounts (map.ore_tiles). Reads only.
bridge.register("ap_ore_tiles", function(args)
  local name = args.resource
  local ok, p = pcall(function() return prototypes.entity[name] end)
  if type(name) ~= "string" or not ok or p == nil or p.type ~= "resource" then
    bridge.fail("bad_args", "resource must be a resource name, e.g. iron-ore")
  end
  local area = area_arg(args, map.MAX_ORE_SIDE, true)
  local _, force, surface = observer()
  return map.ore_tiles(force, surface, name, area)
end)

-- {x1, y1, x2, y2} (whole tiles, at most 64 per side): what the force's own belts there carry and
-- its poles' networks, for plan_check's world context (observe.world_context). Reads only.
bridge.register("ap_world_context", function(args)
  local area = area_arg(args, observe.MAX_TILES_SIDE, true)
  local _, force, surface = observer()
  return observe.world_context(force, surface, area)
end)

-- {name, direction?, positions = [[x, y], ...]} (1 to 200): the game's manual placement check for
-- that entity at each position, as the cursor's ghost shows it (observe.can_place). Reads only.
bridge.register("ap_can_place", function(args)
  local name = args.name
  local ok, p = pcall(function() return prototypes.entity[name] end)
  if type(name) ~= "string" or not ok or p == nil then
    bridge.fail("bad_args", "name must be an entity name, e.g. electric-mining-drill")
  end
  local dir_name = args.direction or "north"
  local dirs = {north = true, east = true, south = true, west = true}
  if type(dir_name) ~= "string" or not dirs[dir_name] then
    bridge.fail("bad_args", "direction must be north, east, south or west")
  end
  local positions = args.positions
  if type(positions) ~= "table" or #positions < 1 or #positions > observe.MAX_CAN_PLACE then
    bridge.fail("bad_args", "positions must be a list of 1 to " .. observe.MAX_CAN_PLACE ..
                " [x, y] pairs")
  end
  local list = {}
  for i, xy in ipairs(positions) do
    if type(xy) ~= "table" or not targets.finite(xy[1]) or not targets.finite(xy[2]) then
      bridge.fail("bad_args", "positions[" .. i .. "] must be [x, y] (numbers)")
    end
    list[i] = {x = xy[1], y = xy[2]}
  end
  local _, force, surface = observer()
  return observe.can_place(force, surface, name, defines.direction[dir_name], dir_name, list)
end)

-- {name}: save the game as `name` (checkpoint.lua: an "autopilot-" name, a multiplayer game
-- only). Needs no run: the companion saves at run end too.
bridge.register("ap_save", function(args)
  return checkpoint.save(args.name)
end)

-- {speed}: the controller's game speed (checkpoint.set_speed: 0.25..4; never a Claude tool).
bridge.register("ap_speed", function(args)
  return checkpoint.set_speed(args.speed)
end)

-- {reset? = false}: the mod's own per-tick and event-handler cost since the last reset
-- (perf.lua): ticks, calls per bucket, and per bucket <name>_total / <name>_per_tick as profiler
-- text. Measurement only (the companion's timeline `perf` entries; never a Claude tool).
bridge.register("ap_perf", function(args)
  local out, profilers = perf.read(args.reset == true)
  out.tick, out.speed, out.paused = game.tick, game.speed, game.tick_paused
  out.__profilers = profilers
  return out
end)

local function args_table(args)
  local a = args.args
  if type(a) ~= "table" then bridge.fail("bad_args", "args must be an object") end
  return a
end

-- ap_act {command_id, kind, args, why?}: why is the action's one-line reason, for the panel's
-- "Now:" line only (display only: no action reads it).
bridge.register("ap_act", function(args)
  local command_id = bridge.string_arg(args, "command_id")
  local kind = bridge.string_arg(args, "kind")
  local why = args.why
  if why ~= nil and type(why) ~= "string" then bridge.fail("bad_args", "why must be a string") end
  local reply = runner.act(command_id, kind, args_table(args))
  panel.command_started(kind, why)
  gui.refresh_all()
  return reply
end)

-- ap_goal {text}: Claude's short-term goal for the panel's "Goal:" line (at most
-- panel.GOAL_MAX characters, trimmed; "" clears it). Display only: kept in mod storage, read by
-- no observation or action.
bridge.register("ap_goal", function(args)
  local text = args.text
  if type(text) ~= "string" then bridge.fail("bad_args", "text must be a string") end
  local trimmed = text:match("^%s*(.-)%s*$")
  if panel.shorten(trimmed, panel.GOAL_MAX) ~= trimmed then
    bridge.fail("bad_args", "the goal is at most " .. panel.GOAL_MAX .. " characters")
  end
  if run.state() == "idle" then bridge.fail("no_run", "no run") end
  local goal = panel.set_goal(text)
  gui.refresh_all()
  return {goal = goal}
end)

-- ap_model {model?, player?}: the panel's model line again (a resumed run's companion sends it
-- as ap_start does). Display only.
bridge.register("ap_model", function(args)
  if args.model ~= nil and type(args.model) ~= "string" then
    bridge.fail("bad_args", "model must be a string")
  end
  if args.player ~= nil and type(args.player) ~= "string" then
    bridge.fail("bad_args", "player must be a string")
  end
  if run.state() == "idle" then bridge.fail("no_run", "no run") end
  local m = panel.set_model(args.model, args.player)
  gui.refresh_all()
  return {model = m and m.model or nil}
end)

-- ap_usage {run: {in, cache_write, cache_read, out, usd?}, session?: {same}, sessions?: n,
-- executor?: {same}}: the
-- window's token line (the companion sends it about every 30 s while a run is live, and at its
-- end). Display only; the idle window keeps the last run's.
bridge.register("ap_usage", function(args)
  local u, why = panel.set_usage(args.run, args.session, args.sessions, args.executor)
  if u == nil then bridge.fail("bad_args", why) end
  gui.refresh_all()
  return {sessions = u.sessions}
end)

-- ap_models {options: [{id, label, player?}], current?: {id, effort}, notice?}: what the window's
-- Model and Effort drop-downs offer (the companion's list; at most panel.MAX_OPTIONS), what they
-- show first, and a notice shown under them (a refused Take over). Display only; ap_poll's
-- `models_set` tells the companion whether the game has a list. The window's choice comes back
-- in ap_poll's `choice` {model, effort, executor_model, executor_effort, pause_while_thinking}
-- while a take-over is requested or a run is live. current.pause_while_thinking (a boolean) is
-- the companion's setting: the "Pause while thinking" box's default until the player picks.
bridge.register("ap_models", function(args)
  local c, why = panel.set_choices(args.options, args.current, args.notice)
  if c == nil then bridge.fail("bad_args", why) end
  gui.refresh_all()
  return {count = #c.options}
end)

bridge.register("ap_status", function(args)
  return with_game_events(args, runner.status(bridge.string_arg(args, "command_id")))
end)

-- A yielded command waits for Claude as an ended one does (the panel says Thinking, whether the
-- game is paused or runs on); continue makes it the running command again.
bridge.register("ap_yield", function(args)
  local out = runner.yield(bridge.string_arg(args, "command_id"))
  panel.command_ended()
  gui.refresh_all()
  return out
end)

bridge.register("ap_continue", function(args)
  local out = runner.continue(bridge.string_arg(args, "command_id"))
  panel.command_ended()  -- the thinking count is for the wait that just ended
  gui.refresh_all()
  return out
end)

bridge.register("ap_cancel", function(args)
  return runner.cancel(bridge.string_arg(args, "command_id"))
end)

------------------------------------------------------------------------------ test harness only

-- Only when the dev-only autopilot-devtools mod is active (the in-game test server; never a
-- player's run, and the companion flags any extra mod in a run's setup). It lets the server-only
-- harness, which has no connected player, drive the same Take over / key-press paths a player
-- would: autopilot-devtools wraps it in RCON-only dev_* commands. take_over's `character` (the
-- harness's player-less test character) is what the runner drives when the run's player has no
-- character; storage.test_character is never set otherwise.
if script.active_mods["autopilot-devtools"] then
  remote.add_interface("claude-autopilot-test", {
    -- remote.call returns one value, so the results come back as a table.
    take_over = function(player_index, objective, character, choice)
      if character ~= nil then storage.test_character = character end
      local ok, res = run.request(player_index, objective, choice)
      return ok and {ok = true, run_id = res} or {ok = false, error = res}
    end,
    press_input = function(player_index) on_take_back_input(player_index) end,
    -- the GUI's Take back button (also works in `requested`, as the button does)
    take_back_button = function() return {ok = run.request_take_back()} end,
    -- honesty.can_place on the test character, so in-game tests can compare it with the game.
    can_place = function(item, name, x, y, direction)
      local err, pos = honesty.can_place(storage.test_character, item, name, {x = x, y = y},
                                         direction)
      return {error = err and err.error, detail = err and err.detail, position = pos}
    end,
    -- The test server charts nothing (honesty.lua, "what the map shows"): dev_chart marks the
    -- chunks cx1..cx2 x cy1..cy2 of `surface` charted for honesty.chunk_charted (clear = true
    -- forgets the surface's marks first; with no chunks given it only clears). Returns
    -- {marked = how many chunks are marked}.
    chart = function(surface, cx1, cy1, cx2, cy2, clear)
      map.forget(surface, cx1, cy1, cx2, cy2, clear)
      local marked = honesty.test_chart_mark(surface, cx1, cy1, cx2, cy2, clear)
      if not clear then watch.test_charted(cx1, cy1, cx2, cy2, surface) end
      danger.forget(surface)
      return {marked = marked}
    end,
    -- devtools' respawn emulation (the test server has no player, so the game respawns no
    -- one): the test character died and a new one comes at game tick `tick` (runner.dead: the
    -- run's character is dead until then) ...
    respawn_pending = function(tick, surface, force)
      storage.test_respawn = {tick = tick, surface = surface, force = force}
    end,
    -- ... and here it is: the character the runner drives from now on.
    set_character = function(character)
      storage.test_character = character
      storage.test_respawn = nil
    end,
    -- the panel (gui.lua, display only): `lines`, the status lines every player's panel shows
    -- now, `model`, the whole window a player with the default view would see (the server has
    -- no player, so this is how a test reads them), and `players`, each player's window as its
    -- elements stand
    panel_lines = function()
      local players = {}
      for _, p in pairs(game.players) do
        players[#players + 1] = {index = p.index, captions = gui.captions(p)}
      end
      return {lines = gui.status_lines(), model = gui.model(nil), players = players}
    end,
    -- the window's "Add rule" / "Add lesson" buttons pressed by `player_index` with `text` typed
    -- into the note box (the server has no player to type: this is the only way to make a note
    -- without the window). Returns {ok, error?}.
    player_note = function(player_index, kind, text)
      -- (the test server has no player: a stand-in with a name and an index)
      local player = game.get_player(player_index) or {name = "test-player", index = player_index}
      local n, why = notes.add(player, kind, text)
      gui.refresh_all()
      return n and {ok = true, id = n.id} or {ok = false, error = why}
    end,
    -- whether the player force has charted chunk (cx, cy) of `surface` as Claude's map sees it
    -- (the game's charting or the marks above): devtools' free-spot search for the blueprint
    -- copy check reads it
    chunk_charted = function(surface, cx, cy)
      return {charted = honesty.chunk_charted(game.forces["player"], surface, cx, cy)}
    end,
  })
end
