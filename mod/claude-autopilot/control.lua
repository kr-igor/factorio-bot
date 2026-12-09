-- Wires the modules to events and RCON commands. No logic of its own.

local bridge = require("scripts.bridge")
local run = require("scripts.run")
local gui = require("scripts.gui")
local observe = require("scripts.observe")
local runner = require("scripts.runner")
local honesty = require("scripts.honesty")
local events = require("scripts.events")

runner.register("walk_to", require("scripts.actions.walk"))
runner.register("mine", require("scripts.actions.mine"))
runner.register("craft", require("scripts.actions.craft"))
runner.register("place", require("scripts.actions.place"))
runner.register("pickup", require("scripts.actions.pickup"))
local transfer = require("scripts.actions.transfer")
runner.register("insert", transfer.insert)
runner.register("take", transfer.take)
runner.register("configure", require("scripts.actions.configure"))
runner.register("set_research", require("scripts.actions.research"))
runner.register("place_line", require("scripts.actions.place_line"))
runner.register("build_plan", require("scripts.actions.build_plan"))
runner.register("wait", require("scripts.actions.wait"))
local targets = require("scripts.target")
local geom = require("scripts.geom")

local TAKE_BACK_INPUTS = {
  "autopilot-move-up", "autopilot-move-down", "autopilot-move-left", "autopilot-move-right",
  "autopilot-build", "autopilot-mine", "autopilot-shoot",
}

run.set_on_change(gui.refresh_all)
run.set_interrupt(runner.interrupt)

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

-- The run's player pressing their own movement / build / mine / shoot keys takes back control.
-- These inputs fire while the game is paused, so this works while Claude is thinking.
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

script.on_event(defines.events.on_tick, function()
  run.check_take_back_timeout()
  runner.on_tick()
end)

script.on_event(defines.events.on_script_path_request_finished, runner.on_path)

script.on_event(defines.events.on_entity_damaged, runner.on_damaged,
                {{filter = "type", type = "character"}})
-- Unfiltered: the run's character dying interrupts the command (runner), the force's buildings
-- dying are game events (events.lua). One handler per event, so both are called from here.
script.on_event(defines.events.on_entity_died, function(ev)
  runner.on_died(ev)
  events.on_entity_died(ev)
end)
script.on_event(defines.events.on_player_died, runner.on_died)

------------------------------------------------------------------------------ game events

script.on_event(defines.events.on_research_finished, events.on_research_finished)
script.on_event({defines.events.on_built_entity, defines.events.script_raised_built},
                events.on_built)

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

bridge.register("ap_poll", function(args)
  run.note_poll()
  local r = run.current()
  return with_game_events(args, {
    state = r.state,
    run_id = r.run_id,
    objective = r.objective,
    command = runner.summary(),
    last_ended = r.last_ended,
    paused = game.tick_paused,
    tick = game.tick,
  })
end)

bridge.register("ap_start", function(args)
  local run_id = bridge.string_arg(args, "run_id")
  if not run.start(run_id) then
    local r = run.current()
    bridge.fail("no_run", "no requested run " .. run_id .. " (state " .. r.state .. ")")
  end
  runner.reset()
  events.reset()
  return {paused = true}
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

bridge.register("ap_setup", function(args)
  return observe.setup()
end)

-- The run's player and character for observation commands; fails no_run / no_character.
local function observed()
  if run.state() == "idle" then bridge.fail("no_run", "no run") end
  local player, character = runner.resolve()
  if player == nil and character == nil then
    bridge.fail("no_character", "the run's player has no character")
  end
  return player, character
end

bridge.register("ap_observe_self", function(args)
  return observe.self(observed())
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
    for _, t in ipairs(types) do
      if type(t) ~= "string" or t == "" then
        bridge.fail("bad_args", "types must be entity type names (strings)")
      end
      if known and not known[t] then bridge.fail("bad_args", "unknown entity type " .. t) end
    end
  end
  local _, character = observed()
  if character == nil then bridge.fail("no_character", "the run's player has no character") end
  return observe.scan(character, radius, types)
end)

-- {technology?}: the force's research (observe.research): current, progress, queue, what can be
-- researched now; with technology, that one in detail.
bridge.register("ap_research", function(args)
  local name = args.technology
  if name ~= nil and (type(name) ~= "string" or name == "") then
    bridge.fail("bad_args", "technology must be a technology name")
  end
  local player, character = observed()
  local force = (character or player).force
  local out, why = observe.research(force, name)
  if out == nil then bridge.fail("bad_args", why) end
  return out
end)

-- {unit_number} or {x, y, name}: one entity in detail (observe.entity), as a player hovering over
-- it or opening it sees it. Any entity within observe.MAX_RADIUS (64, scan's largest radius: about
-- what a player sees on screen) of the character, on its surface; inventories only for the
-- character's own force (a player can't open another force's buildings).
bridge.register("ap_entity", function(args)
  local _, character = observed()
  if character == nil then bridge.fail("no_character", "the run's player has no character") end
  local e, why = targets.find({character = character}, args)
  if e == nil then bridge.fail("bad_args", why) end
  if e.surface ~= character.surface or
     geom.distance(character.position, e.position) > observe.MAX_RADIUS then
    bridge.fail("bad_args", e.name .. " is farther than " .. observe.MAX_RADIUS ..
                " tiles from you: walk closer to inspect it")
  end
  return observe.entity(character, e)
end)

-- {recipe | item | entity | technology}: what a player reads about a prototype in the game
-- (crafting menu tooltips, Factoriopedia, the technology screen). Reads prototypes only.
bridge.register("ap_data", function(args)
  local player, character = observed()
  local ctl = character or player
  local out, why = observe.data(ctl.force, character, args)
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
  local _, character = observed()
  if character == nil then bridge.fail("no_character", "the run's player has no character") end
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
  return observe.production(character, items, fluids, seconds)
end)

local function args_table(args)
  local a = args.args
  if type(a) ~= "table" then bridge.fail("bad_args", "args must be an object") end
  return a
end

bridge.register("ap_act", function(args)
  local command_id = bridge.string_arg(args, "command_id")
  local kind = bridge.string_arg(args, "kind")
  return runner.act(command_id, kind, args_table(args))
end)

bridge.register("ap_status", function(args)
  return with_game_events(args, runner.status(bridge.string_arg(args, "command_id")))
end)

bridge.register("ap_yield", function(args)
  return runner.yield(bridge.string_arg(args, "command_id"))
end)

bridge.register("ap_continue", function(args)
  return runner.continue(bridge.string_arg(args, "command_id"))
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
    take_over = function(player_index, objective, character)
      if character ~= nil then storage.test_character = character end
      local ok, res = run.request(player_index, objective)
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
  })
end
