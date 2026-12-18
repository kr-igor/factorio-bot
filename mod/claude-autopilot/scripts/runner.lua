-- The action runner: one command at a time, driven tick by tick, under player rules.
--
--   runner.act(command_id, kind, args)   start a command (ap_act); unpauses the game
--   runner.status(command_id)            its status, reason, report (progress so far), events
--   runner.yield / continue / cancel     the real-time cap and Claude's cancel
--   runner.interrupt(reason)             run.lua's hook: take_back, run_ended
--   runner.on_tick / on_path / on_damaged / on_died   from control.lua's events
--
-- On every end (finished, blocked, interrupted) the runner calls the action's stop(ctx), which
-- clears every state the action set, so the character stands still until the next command; with
-- the run's pause_while_thinking (run.lua) it also pauses the game in the same tick. Without it
-- the game runs on between commands: the factory works while Claude thinks, the character idle.
-- A yielded command is not ticked, but a character with no player attached keeps the walking
-- and mining states last written (measured on the test server, 2026-12-09), so without the pause
-- the runner stands the character still when a command yields (halt: walking and mining off, as
-- releasing the keys; the command's tick sets them again after continue). A path the pathfinder
-- finishes meanwhile is kept for continue, and only a running command is interrupted by damage
-- (the attack is still a game event).
--
-- Action module contract (scripts/actions/*.lua):
--   interrupt_on = {"damaged", ...}       interrupts besides take_back / died / run_ended
--   start(ctx, args) -> nil                accepted, runs from the next tick
--                     | {error=code, detail=...}  refused, nothing changed (bad_args)
--                     | {status=..., reason=...}  accepted and ended at once (no tick runs)
--   tick(ctx)        -> nil | {status, reason?, report?}
--   on_event(ctx, name, event) -> same as tick   (name: "path")
--   report(ctx)      -> table                    progress so far
--   stop(ctx)                                   clear walking / mining state
-- ctx = {player = LuaPlayer or nil, character = LuaEntity, slot = the command's own storage}.
-- The runner adds `ticks` (game ticks the command ran) to every report.
--
-- The character driven is the run's player's character. On the in-game test server there is no
-- player: the test interface (control.lua, only with autopilot-devtools) names a test character.

local bridge = require("scripts.bridge")
local run = require("scripts.run")
local crafting = require("scripts.crafting")
local combat = require("scripts.combat")

local runner = {}

local HISTORY = 50 -- ended commands kept for ap_status

local kinds = {}

function runner.register(name, module)
  kinds[name] = module
end

local function data()
  local r = storage.runner
  if r == nil then
    r = {live = nil, commands = {}, order = {}}
    storage.runner = r
  end
  return r
end

function runner.init()
  data()
end


-- The run's player (nil on the test server) and the character the runner drives.
function runner.resolve()
  local r = run.current()
  local player = nil
  local idx = r.player_index
  if type(idx) == "number" and idx >= 1 then player = game.get_player(idx) end
  local character = player and player.valid and player.character or nil
  if character == nil or not character.valid then
    local tc = storage.test_character
    character = (tc and tc.valid) and tc or nil
  end
  return player, character
end

-- Where a living character sits apart from the ground: "hub" (inside a space platform's hub,
-- after riding a rocket up), "pod" (in a rocket's or a cargo pod's flight), else nil. A player
-- there can do only what the hub's window and remote view offer (actions marked in_hub) or
-- nothing but wait (in_flight).
function runner.inside(character)
  if character == nil or not character.valid then return nil end
  local ok, hub = pcall(function() return character.hub end)
  if ok and hub ~= nil then return "hub" end
  local ok2, pod = pcall(function() return character.cargo_pod end)
  if ok2 and pod ~= nil then return "pod" end
  return nil
end

-- What a player sitting in a hub can do: the hub's window (its inventory with the character's:
-- take, insert), the character's own inventory, crafting and armour, remote view (ghosts,
-- blueprints and the deconstruction and upgrade planners on any surface of the force, and the
-- windows of its buildings for their settings: requests, filters, splitters), the platform and
-- research windows, the drop-to-planet button, and letting time pass. A function: allowed only
-- with those arguments (upgrade: as robot orders, not by hand).
runner.IN_HUB = {drop_to_planet = true, wait = true, take = true, insert = true, craft = true,
                 craft_cancel = true, equip = true, unequip = true, grid_insert = true,
                 grid_remove = true, set_research = true, platform_create = true,
                 platform_schedule = true, platform_requests = true, platform_build = true,
                 place_ghost = true, deconstruct_mark = true, cancel_mark = true,
                 cancel_ghosts = true, blueprint_place = true, blueprint_store = true,
                 blueprint_list = true, blueprint_remove = true, set_requests = true,
                 set_filters = true, set_splitter = true, landing_pad_requests = true,
                 set_train_stop = true, set_schedule = true, wire = true, set_circuit = true,
                 set_combinator = true,
                 rocket_silo = function(args)
                   return type(args) == "table" and args.load == nil and not args.unload
                          and not args.launch
                 end,
                 insert_modules = function(args) return type(args) == "table" and args.robots == true end,
                 insert_modules_area = function(args) return type(args) == "table" and args.robots == true end,
                 build_plan = function(args) return type(args) == "table" and args.as_ghosts == true end,
                 upgrade = function(args) return type(args) == "table" and args.robots == true end}
-- ... and in a flight: only wait.
runner.IN_FLIGHT = {wait = true}

-- Whether the run's character is dead and waiting to respawn: nil while it lives (or when there
-- is no character for another reason), else {ticks_to_respawn, surface, force}. A player's death
-- is the game's own: the run's player is connected, has no character and the game has scheduled
-- the respawn (LuaPlayer.ticks_to_respawn). On the test server (no player) the test character's
-- death and respawn are devtools' emulation, which tells the test interface (control.lua) when
-- the new character comes (storage.test_respawn, read only with autopilot-devtools active).
function runner.dead()
  local r = run.current()
  local idx = r.player_index
  local player = nil
  if type(idx) == "number" and idx >= 1 then player = game.get_player(idx) end
  if player ~= nil and player.valid then
    local c = player.character
    if c ~= nil and c.valid then return nil end
    if not player.connected then return nil end
    local t = player.ticks_to_respawn
    if t == nil then return nil end
    return {ticks_to_respawn = t, surface = player.surface, force = player.force}
  end
  local tr = storage.test_respawn
  if tr == nil or not (script.active_mods or {})["autopilot-devtools"] then return nil end
  local tc = storage.test_character
  if tc ~= nil and tc.valid then return nil end
  return {ticks_to_respawn = math.max(0, tr.tick - game.tick), surface = tr.surface,
          force = tr.force}
end

-- The run's force: the character's, else the player's, else (dead on the test server) the
-- force the test character had.
function runner.force(player, character, dead)
  if character ~= nil and character.valid then return character.force end
  if player ~= nil and player.valid then return player.force end
  dead = dead or runner.dead()
  return dead and dead.force or nil
end

-- Where the dead character respawns: the force's spawn position on the surface.
function runner.respawn_position(dead)
  local ok, p = pcall(function() return dead.force.get_spawn_position(dead.surface) end)
  if ok and p then return {x = p.x, y = p.y} end
  return {x = 0, y = 0}
end

local MAX_DEATHS = 10

-- The run's character died at `entity`'s position: kept (storage.run_deaths, mod storage) so the
-- corpse can be found, as a player sees their corpse on the map.
local function record_death(entity)
  local ok, surface, pos = pcall(function() return entity.surface, entity.position end)
  if not ok then return end
  local d = storage.run_deaths or {}
  d[#d + 1] = {surface = surface, position = {x = pos.x, y = pos.y}, tick = game.tick}
  while #d > MAX_DEATHS do table.remove(d, 1) end
  storage.run_deaths = d
end

-- The corpses (character-corpse) of the run's character's deaths that are still there:
-- {position, surface, tick_of_death, items = {name = count}}. A corpse holds what the character
-- carried; mining it gives the items back. Reads only.
function runner.corpses()
  local out, seen = {}, {}
  local inv_id = defines.inventory and defines.inventory.character_corpse
  for _, d in ipairs(storage.run_deaths or {}) do
    if d.surface ~= nil and d.surface.valid then
      for _, k in pairs(d.surface.find_entities_filtered{type = "character-corpse",
                                                         position = d.position, radius = 4}) do
        local key = k.position.x .. "," .. k.position.y .. "," .. d.tick
        if k.valid and not seen[key] and k.character_corpse_tick_of_death == d.tick then
          seen[key] = true
          local items = {}
          local inv = inv_id and k.get_inventory(inv_id)
          for _, it in pairs(inv and inv.get_contents() or {}) do
            local q = it.quality
            if type(q) == "table" then q = q.name end
            local name = (q == nil or q == "normal") and it.name or (it.name .. "@" .. q)
            items[name] = (items[name] or 0) + it.count
          end
          out[#out + 1] = {name = k.name, position = {x = k.position.x, y = k.position.y},
                           surface = d.surface.name, tick_of_death = d.tick, items = items}
        end
      end
    end
  end
  return out
end

-- The text an action or observation gets while the character is dead.
function runner.dead_detail(dead)
  local p = runner.respawn_position(dead)
  return "your character is dead: it respawns at the respawn point (" .. p.x .. ", " .. p.y ..
         ") in " .. dead.ticks_to_respawn .. " ticks of game time; wait lets game time pass " ..
         "(ticks, or until {respawned = true}); observe_self lists your corpse, which holds " ..
         "your items: mine it to get them back"
end

local function event(cmd, name, reason, extra)
  local e = {tick = game.tick, event = name, reason = reason}
  if extra then for k, v in pairs(extra) do e[k] = v end end
  cmd.events[#cmd.events + 1] = e
end

-- The character's crafting queue works on during every command (crafts queued by a background
-- `craft`, or the player's own): what finished since the last look becomes the command's
-- craft_finished events, one per recipe, its count added up and its tick the last finish
-- ({event, recipe, count, tick}); a queue the game holds because a finished craft does not fit
-- in the inventory becomes one crafting_held event ({event, reason = "inventory_full", recipe}).
local function crafting_events(cmd, character)
  local ok, err = pcall(function()
    crafting.look(character)
    local d = crafting.drain()
    if d.done then
      local names = {}
      for r in pairs(d.done) do names[#names + 1] = r end
      table.sort(names)
      for _, r in ipairs(names) do
        local found = nil
        for _, e in ipairs(cmd.events) do
          if e.event == "craft_finished" and e.recipe == r then found = e end
        end
        if found then
          found.count, found.tick = found.count + d.done[r], game.tick
        else
          event(cmd, "craft_finished", nil, {recipe = r, count = d.done[r]})
        end
      end
    end
    if d.held then
      event(cmd, "crafting_held", "inventory_full", {recipe = d.held})
    end
  end)
  if not ok then log("[claude-autopilot] crafting watch failed: " .. tostring(err)) end
end

-- ctx.note(name, extra) adds an event to the command's event list.
-- ctx.force is the run's force (the character's; while dead, as runner.force).
local function make_ctx(cmd, player, character)
  return {player = player, character = character, slot = cmd.slot,
          force = runner.force(player, character),
          note = function(name, extra) event(cmd, name, nil, extra) end}
end

local function ctx_of(cmd)
  local player, character = runner.resolve()
  return make_ctx(cmd, player, character)
end

local function report_of(cmd, ctx, report)
  local module = kinds[cmd.kind]
  if report == nil and module and module.report then
    local ok, res = pcall(module.report, ctx or ctx_of(cmd))
    report = ok and res or {}
  end
  report = report or {}
  report.ticks = cmd.ticks
  -- what the automatic self-defence did during the command (scripts/combat.lua)
  local defended = combat.report_tally(cmd.defended)
  if defended then report.defended = {kills = defended.kills, ammo_used = defended.ammo_used,
                                      damage_taken = defended.damage_taken} end
  return report
end

-- End the live command: stop what it set, record, pause (pause_while_thinking), in this tick.
-- function(): a command ended (control.lua: the panel's status lines; display only)
local on_end = nil
function runner.set_on_end(fn) on_end = fn end

local function finish(cmd, status, reason, report, ctx)
  ctx = ctx or ctx_of(cmd)
  crafting_events(cmd, ctx.character)
  local module = kinds[cmd.kind]
  if module and module.stop then
    local ok, err = pcall(module.stop, ctx)
    if not ok then log("[claude-autopilot] stop failed for " .. cmd.kind .. ": " .. tostring(err)) end
  end
  if ctx.character ~= nil then combat.halt(ctx.character) end
  cmd.report = report_of(cmd, ctx, report)
  cmd.status = status
  cmd.reason = reason
  cmd.ended_tick = game.tick
  event(cmd, status, reason)
  local d = data()
  if d.live == cmd then d.live = nil end
  if run.pauses_while_thinking() then
    game.tick_paused = true  -- audit: 3
  end
  if on_end then on_end() end
end

-- Stand the character still: walking and mining off, what releasing the keys does (a yielded
-- command while the game runs on; honesty.lua's audit list, item 3).
local function halt(character)
  if character == nil or not character.valid then return end
  local ws = character.walking_state
  if ws and ws.walking then
    character.walking_state = {walking = false, direction = ws.direction}  -- audit: 3
  end
  local ms = character.mining_state
  if ms and ms.mining then
    character.mining_state = {mining = false}  -- audit: 3
  end
  -- a car driven by ride keeps the last riding_state: the brake
  local ok, car = pcall(function()
    local v = character.vehicle
    return v ~= nil and v.type == "car"
  end)
  if ok and car then
    character.riding_state = {acceleration = defines.riding.acceleration.braking,  -- audit: 3
                              direction = defines.riding.direction.straight}
  end
end

local function end_with(cmd, res, ctx)
  finish(cmd, res.status, res.reason, res.report, ctx)
end

local function remember(cmd)
  local d = data()
  d.commands[cmd.command_id] = cmd
  d.order[#d.order + 1] = cmd.command_id
  while #d.order > HISTORY do
    local old = table.remove(d.order, 1)
    if d.live == nil or d.live.command_id ~= old then d.commands[old] = nil end
  end
end

local refuse = bridge.fail

local function guarded(cmd, ctx, fn, ...)
  local ok, res = pcall(fn, ...)
  if ok then return res end
  log("[claude-autopilot] " .. cmd.kind .. " failed: " .. tostring(res))
  return {status = "blocked", reason = "internal_error", report = {error = tostring(res)}}
end

---------------------------------------------------------------------------- protocol

function runner.act(command_id, kind, args)
  if run.state() ~= "running" then refuse("no_run", "state is " .. run.state()) end
  local module = kinds[kind]
  if module == nil then refuse("unknown_kind", tostring(kind)) end
  local d = data()
  if d.commands[command_id] then refuse("bad_args", "command_id " .. command_id .. " already used") end
  local live = d.live
  if live and live.status == "running" then
    refuse("busy", "command " .. live.command_id .. " is running")
  end
  local player, character = runner.resolve()
  local dead_start = false
  if character == nil then
    -- dead: only `wait` (game time passes until the respawn, as for a player)
    local dead = runner.dead()
    if dead == nil then refuse("no_character", "the run's player has no character") end
    if not module.while_dead then refuse("dead", runner.dead_detail(dead)) end
    dead_start = true
  end
  local inside = runner.inside(character)
  local hub_ok = runner.IN_HUB[kind]
  if type(hub_ok) == "function" then hub_ok = hub_ok(args) end
  if inside == "hub" and not hub_ok then
    refuse("in_hub", "you sit in a space platform's hub (no walking, mining or building by hand "
           .. "there); here: drop_to_planet when the platform stops over a planet, take / insert "
           .. "with the hub, craft, equip, platform_build ghosts, platform_* settings, research, wait, "
           .. "and remote view's ghosts, blueprints, deconstruction, upgrade orders (robots) and "
           .. "building settings (set_requests, set_filters, set_splitter) on any surface")
  elseif inside == "pod" and not runner.IN_FLIGHT[kind] then
    refuse("in_flight", "you are flying in a rocket or cargo pod: wait until it lands")
  end

  local cmd = {command_id = command_id, kind = kind, args = args, status = "running",
               events = {}, ticks = 0, slot = {}, started_tick = game.tick,
               dead_start = dead_start or nil}
  event(cmd, "started")
  local ctx = make_ctx(cmd, player, character)
  local res = guarded(cmd, ctx, module.start, ctx, args)
  if res and res.error then refuse(res.error, res.detail) end

  -- Accepted: a yielded command still live is superseded by this one (unless its start already
  -- did that: craft_cancel supersedes a yielded craft before it touches the queue).
  if live and live.status == "yielded" then finish(live, "interrupted", "superseded") end
  remember(cmd)
  d.live = cmd
  if res and res.status then
    end_with(cmd, res, ctx) -- ended at once; a paused game stays paused
  else
    game.tick_paused = false  -- audit: 3
  end
  return {accepted = true, command_id = command_id}
end

local function get(command_id)
  local cmd = data().commands[command_id]
  if cmd == nil then refuse("unknown_command_id", tostring(command_id)) end
  return cmd
end

function runner.status(command_id)
  local cmd = get(command_id)
  local report = cmd.report
  if data().live == cmd then report = report_of(cmd, nil, nil) end
  return {command_id = cmd.command_id, status = cmd.status, reason = cmd.reason,
          report = report, events = cmd.events, tick = game.tick}
end

function runner.yield(command_id)
  local cmd = get(command_id)
  if cmd.status == "running" then
    cmd.status = "yielded"
    event(cmd, "yielded")
    if run.pauses_while_thinking() then
      game.tick_paused = true  -- audit: 3
    else
      local _, character = runner.resolve()
      halt(character)
    end
  end
  return runner.status(command_id)
end

function runner.continue(command_id)
  local cmd = get(command_id)
  if cmd.status ~= "yielded" then
    refuse("bad_args", "command " .. command_id .. " is " .. cmd.status .. ", not yielded")
  end
  if run.state() ~= "running" then refuse("no_run", "state is " .. run.state()) end
  cmd.status = "running"
  event(cmd, "continued")
  game.tick_paused = false  -- audit: 3
  -- paths the pathfinder finished while it was yielded (the game ran: no pause_while_thinking)
  local held = cmd.held_paths
  cmd.held_paths = nil
  for _, ev in ipairs(held or {}) do
    if cmd.status ~= "running" then break end
    runner.on_path(ev)
  end
  return runner.status(command_id)
end

function runner.cancel(command_id)
  local cmd = get(command_id)
  if cmd.status == "running" or cmd.status == "yielded" then
    finish(cmd, "interrupted", "cancelled")
  end
  return runner.status(command_id)
end

-- True while a command is running (not yielded, not ended).
function runner.running()
  local cmd = data().live
  return cmd ~= nil and cmd.status == "running"
end

-- For ap_poll: the live command, or nil.
function runner.summary()
  local cmd = data().live
  if cmd == nil then return nil end
  return {command_id = cmd.command_id, kind = cmd.kind, status = cmd.status}
end

---------------------------------------------------------------------------- interrupts / events

function runner.interrupt(reason)
  local cmd = data().live
  if cmd then finish(cmd, "interrupted", reason) end
end

local function declares(cmd, name)
  local module = kinds[cmd.kind]
  for _, n in ipairs(module and module.interrupt_on or {}) do
    if n == name then return true end
  end
  return false
end

-- Between commands (and while one is yielded) the character still answers an attack.
local function idle_defence()
  if run.state() ~= "running" then return end
  local _, character = runner.resolve()
  if character == nil or not character.valid then return end
  local ok, err = pcall(combat.idle_defend, character)
  if not ok then log("[claude-autopilot] idle defence failed: " .. tostring(err)) end
end

-- fn(character): run every tick while a run is running, before the command's tick (ride.lua: a
-- car left while it still rolled is braked to a stop and then left).
local every_tick = {}
function runner.every_tick(fn) every_tick[#every_tick + 1] = fn end

function runner.on_tick()
  local cmd = data().live
  if #every_tick > 0 and run.state() == "running" then
    local _, character = runner.resolve()
    if character ~= nil and character.valid then
      for _, fn in ipairs(every_tick) do
        local ok, err = pcall(fn, character)
        if not ok then log("[claude-autopilot] every_tick failed: " .. tostring(err)) end
      end
    end
  end
  if cmd == nil or cmd.status ~= "running" then
    idle_defence()
    return
  end
  local ctx = ctx_of(cmd)
  if ctx.character == nil then
    -- a command started while dead (wait) runs on until the character is back; any other ends
    if not cmd.dead_start or cmd.alive_seen then
      finish(cmd, "interrupted", "died", nil, ctx)
      return
    end
  elseif cmd.dead_start then
    cmd.alive_seen = true
  end
  cmd.ticks = cmd.ticks + 1
  crafting_events(cmd, ctx.character)
  local res = guarded(cmd, ctx, kinds[cmd.kind].tick, ctx)
  if res then
    end_with(cmd, res, ctx)
  elseif ctx.character ~= nil and not kinds[cmd.kind].defends_itself then
    -- the gun answers an enemy's attack during any other command, as a player's would
    cmd.defended = cmd.defended or combat.new_tally()
    local ok, err = pcall(combat.defend, ctx.character, cmd.defended)
    if not ok then log("[claude-autopilot] defence failed: " .. tostring(err)) end
  end
end

-- on_script_path_request_finished: handed to the live command's action.
function runner.on_path(ev)
  local cmd = data().live
  if cmd == nil then return end
  if cmd.status == "yielded" then
    -- kept for continue (the game runs while it waits only without pause_while_thinking)
    local held = cmd.held_paths or {}
    held[#held + 1] = {id = ev.id, path = ev.path, try_again_later = ev.try_again_later}
    cmd.held_paths = held
    return
  end
  local module = kinds[cmd.kind]
  if not module.on_event then return end
  local ctx = ctx_of(cmd)
  local res = guarded(cmd, ctx, module.on_event, ctx, "path", ev)
  if res then end_with(cmd, res, ctx) end
end

local function is_our_character(entity)
  if entity == nil then return false end
  local _, character = runner.resolve()
  return character ~= nil and entity == character
end

function runner.on_damaged(ev)
  local cmd = data().live
  if not is_our_character(ev.entity) then return end
  -- an enemy's hit opens the self-defence window; a command goes on while the gun can answer
  local _, character = runner.resolve()
  local answered = character ~= nil and combat.note_hit(character, ev)
  if cmd == nil or cmd.status ~= "running" or not declares(cmd, "damaged") then return end
  if answered then return end
  finish(cmd, "interrupted", "damaged")
end

-- on_player_died (player_index) or on_entity_died (entity): the run's character died. Its death
-- place is kept for runner.corpses (on_entity_died: the entity is still valid then), and the live
-- command ends interrupted / died.
function runner.on_died(ev)
  local mine = false
  if ev.player_index ~= nil then
    mine = ev.player_index == run.current().player_index
  else
    local tc = storage.test_character
    mine = ev.entity ~= nil and tc ~= nil and ev.entity == tc
    if not mine then
      local player = runner.resolve()
      mine = player ~= nil and ev.entity ~= nil and player.character == ev.entity
    end
    if mine and run.state() ~= "idle" then record_death(ev.entity) end
  end
  local cmd = data().live
  if cmd ~= nil and mine then finish(cmd, "interrupted", "died") end
end

-- A new run starts with no command history (ap_start): command ids are per run.
function runner.reset()
  local d = data()
  if d.live then finish(d.live, "interrupted", "run_ended") end
  storage.runner = nil
  crafting.reset()
  data()
end

return runner
