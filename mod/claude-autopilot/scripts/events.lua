-- The "since last report" event buffer: what happened in the world that Claude did not ask for,
-- handed to the companion when it asks (ap_poll / ap_status with game_events = true) and cleared
-- on that read. Reads only; it changes nothing (honesty.lua's audit list, item 12).
--
-- Recorded only while a run is running, and only for the run's force (the force of the character
-- the runner drives):
--   research_finished  on_research_finished: {technology, by_script?}
--   built              on_built_entity / script_raised_built: {name, unit_number, position, by}
--                      (by = "player" for on_built_entity, "script" otherwise). The mod's OWN
--                      builds (place: the player path's build_from_cursor and the fallback's
--                      create_entity{raise_built}) are muted: the action's report already names
--                      the entity, so they would only repeat it. What is left is someone else
--                      building for the force (another player, another mod).
--   destroyed          on_entity_died: {name, unit_number, position, cause?, direction?, recipe?,
--                      belt_type?} (what a rebuild needs, read before the entity is gone) for the force's
--                      buildings (not trees, rocks, ore, items on the ground, ghosts, corpses, nor
--                      the run's character, whose death the runner reports as an interrupt).
--   alert              player.get_alerts{} read when the events are read, only when the run has
--                      a player (none on the test server): {alert (type name), name (target or
--                      prototype), position?, message?}; each alert is reported once while it
--                      stays up (keyed by type and target), again if it goes away and comes back.
--   attacked           on_entity_damaged by a force that is the run force's enemy (biters), on a
--                      building of the run's force or its character: {name, unit_number?,
--                      position, cause?, health}; at most once per entity per ATTACK_THROTTLE
--                      ticks (10 s). Every hit is counted (attack_counts, for ap_pollution).
--   power_low          an electric network of the run's force whose consumers got less than they
--                      asked for (flow_last_tick.consumption_satisfaction < 1) for POWER_LOW_TICKS
--                      (5 s) in a row, checked every POWER_CHECK_TICKS: {network, satisfaction,
--                      demand_w, production_max_w, position (a pole)}; again only after it
--                      recovered.
--   pollution_at_spawner  the first time an enemy spawner's chunk holds pollution, checked every
--                      SPAWNER_CHECK_TICKS: {name, unit_number, position, pollution, distance
--                      (from the force's spawn)}; once per spawner per run. Only spawners in
--                      chunks the run's force has charted (honesty.sight: Claude sees only what
--                      its map shows); one in an uncharted chunk is reported once it is charted.
-- At most MAX events are kept; later ones are counted in `dropped` and reported with the list.
-- ap_start clears the buffer and the counters (a new run starts with no old events).

local run = require("scripts.run")
local runner = require("scripts.runner")
local honesty = require("scripts.honesty")
local surfaces = require("scripts.surfaces")

local events = {}

events.MAX = 50
events.ATTACK_THROTTLE = 600     -- ticks: one attacked event per entity per 10 s
events.POWER_CHECK_TICKS = 60
events.POWER_LOW_TICKS = 300     -- satisfaction below 1 this long: power_low
events.POLE_REFRESH_TICKS = 600  -- after a pole was built or died: the networks' poles are
                                 -- looked up again, at most this often
events.POLE_FULL_REFRESH_TICKS = 18000  -- and at least this often (a pole mined, a robot's
                                        -- build: no event here says so)
events.SPAWNER_CHECK_TICKS = 600

local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true,
                       ["item-request-proxy"] = true, explosion = true, projectile = true,
                       ["rail-remnants"] = true}

-- the mod's own builds in progress (a transient counter within one API call; not saved)
local muted = 0

local function data()
  local d = storage.events
  if d == nil then
    d = {list = {}, dropped = 0, alerts_seen = {}}
    storage.events = d
  end
  -- (fields added later are filled in for a save made by an older version)
  d.attacks = d.attacks or {hits = 0, attacked = 0, lost = 0}
  d.attacked_at = d.attacked_at or {}
  d.attacked_n = d.attacked_n or 0
  d.power = d.power or {low_since = {}, reported = {}}
  d.spawners_polluted = d.spawners_polluted or {}
  return d
end

function events.init()
  data()
end

function events.reset()
  storage.events = nil
  data()
end

-- Run fn (the mod's own build) with built events muted.
function events.own_build(fn)
  muted = muted + 1
  local ok, a, b = pcall(fn)
  muted = muted - 1
  if not ok then error(a, 0) end
  return a, b
end

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function pos_of(p) return p and {x = r2(p.x), y = r2(p.y)} or nil end

-- The run's force, or nil when no run is running / no character.
-- Every surface the force has buildings on, and the character's (surfaces.lua).
local function watched_surfaces(character)
  local out, seen = {}, {}
  for _, r in ipairs(surfaces.watched(character.force)) do
    out[#out + 1] = r.surface
    seen[r.surface] = true
  end
  if not seen[character.surface] then out[#out + 1] = character.surface end
  return out
end

local function run_force()
  if run.state() ~= "running" then return nil end
  -- the character's force; while it is dead, the player's (runner.force)
  return runner.force(runner.resolve())
end

-- The name of the surface an entity stands on (nil when it can't be read).
local function surface_name(e)
  local ok, n = pcall(function() return e.surface.name end)
  if ok then return n end
  return nil
end

local function push(e)
  local d = data()
  e.tick = e.tick or game.tick
  if #d.list >= events.MAX then
    d.dropped = d.dropped + 1
    return
  end
  d.list[#d.list + 1] = e
end

events.push = push

local function same_force(a, b)
  if a == nil or b == nil then return false end
  if a == b then return true end
  local ok, eq = pcall(function() return a.name == b.name end)
  return ok and eq
end

function events.on_research_finished(ev)
  local force = run_force()
  local r = ev.research
  if force == nil or r == nil or not same_force(r.force, force) then return end
  push({event = "research_finished", technology = r.name,
        by_script = ev.by_script and true or nil})
end

-- on_built_entity (player_index set) and script_raised_built.
function events.on_built(ev)
  local built = ev.entity
  if built ~= nil and built.valid and built.type == "electric-pole" then
    data().poles_dirty = true
  end
  if muted > 0 then return end
  local force = run_force()
  local e = ev.entity
  if force == nil or e == nil or not e.valid or NOT_BUILDINGS[e.type] then return end
  if not same_force(e.force, force) then return end
  push({event = "built", surface = surface_name(e), name = e.name, unit_number = e.unit_number, position = pos_of(e.position),
        by = ev.player_index and "player" or "script"})
end

function events.on_entity_died(ev)
  local force = run_force()
  local e = ev.entity
  if e ~= nil and e.valid and e.type == "electric-pole" then data().poles_dirty = true end
  if force == nil or e == nil or not e.valid or NOT_BUILDINGS[e.type] then return end
  if not same_force(e.force, force) then return end
  local cause = nil
  if ev.cause and ev.cause.valid then cause = ev.cause.name end
  if events.is_enemy(force, ev.force) then
    local a = data().attacks
    a.lost = a.lost + 1
  end
  -- what a rebuild needs, read before the entity is gone: its facing (north / east / south /
  -- west, where it has one), a crafting machine's recipe, an underground belt's end
  local direction, recipe, belt_type = nil, nil, nil
  local okd, dv = pcall(function() return e.direction end)
  if okd and dv ~= nil then
    for _, n in ipairs({"north", "east", "south", "west"}) do
      if defines.direction[n] == dv then direction = n end
    end
  end
  local okr, r = pcall(function() return e.get_recipe and e.get_recipe() end)
  if okr and r then recipe = r.name end
  local okb, bt = pcall(function() return e.belt_to_ground_type end)
  if okb and (bt == "input" or bt == "output") then belt_type = bt end
  push({event = "destroyed", surface = surface_name(e), name = e.name, unit_number = e.unit_number,
        position = pos_of(e.position), cause = cause, direction = direction, recipe = recipe,
        belt_type = belt_type})
end

-- Whether `other` (a LuaForce, or nil) is an enemy of `force`.
function events.is_enemy(force, other)
  if force == nil or other == nil or same_force(force, other) then return false end
  local ok, enemy = pcall(function() return force.is_enemy(other) end)
  if ok then return enemy == true end
  local okn, name = pcall(function() return other.name end)
  return okn and name == "enemy"
end

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

-- on_entity_damaged: a hit on the run force's building or character by an enemy force.
function events.on_entity_damaged(ev)
  local force = run_force()
  local e = ev.entity
  if force == nil or e == nil or not e.valid then return end
  if e.type ~= "character" and NOT_BUILDINGS[e.type] then return end
  if not same_force(e.force, force) or not events.is_enemy(force, ev.force) then return end
  local d = data()
  d.attacks.hits = d.attacks.hits + 1
  local key = e.unit_number and tostring(e.unit_number) or
              (e.name .. "@" .. r2(e.position.x) .. "," .. r2(e.position.y))
  local last = d.attacked_at[key]
  if last ~= nil and game.tick - last < events.ATTACK_THROTTLE then return end
  if last == nil then d.attacked_n = d.attacked_n + 1 end
  d.attacked_at[key] = game.tick
  if d.attacked_n > 500 then  -- forget the ones not hit for a while
    local keep, n = {}, 0
    for k, t in pairs(d.attacked_at) do
      if game.tick - t < events.ATTACK_THROTTLE then keep[k] = t; n = n + 1 end
    end
    d.attacked_at, d.attacked_n = keep, n
  end
  d.attacks.attacked = d.attacks.attacked + 1
  local cause = nil
  if ev.cause and ev.cause.valid then cause = ev.cause.name end
  local health = nil
  local okh, h = pcall(function() return e.health end)
  if okh and type(h) == "number" then health = r1(h) end
  push({event = "attacked", surface = surface_name(e), name = e.name, unit_number = e.unit_number,
        position = pos_of(e.position), cause = cause, health = health})
end

-- The tick an enemy last hit the run force's entity `unit_number` (its attacked event), or nil.
function events.last_hit(unit_number)
  local d = storage.events
  local at = d and d.attacked_at
  return at and at[tostring(unit_number)] or nil
end

-- Since the run started: hits (damage events by enemies), attacked (attacked events, throttled),
-- lost (buildings destroyed by an enemy force).
function events.attack_counts()
  local a = data().attacks
  return {hits = a.hits, attacked = a.attacked, lost = a.lost}
end

-- One pole per electric network of the force. Looking them up reads every pole of the surface
-- (tens of milliseconds in one tick at 200k buildings: docs/archive/superpowers/specs/
-- 2026-12-09-perf-results.md), so it is done again only when a kept pole is gone, a pole was
-- built or died since (at most every POLE_REFRESH_TICKS), or POLE_FULL_REFRESH_TICKS passed.
local function network_poles(character)
  local d = data()
  local age = d.poles_tick and game.tick - d.poles_tick or nil
  local stale = d.poles == nil or age == nil or age >= events.POLE_FULL_REFRESH_TICKS or
                (d.poles_dirty and age >= events.POLE_REFRESH_TICKS)
  if not stale then
    for _, p in pairs(d.poles) do
      if not p.valid then stale = true break end
    end
  end
  if stale then
    local by_id = {}
    for _, s in ipairs(watched_surfaces(character)) do
      local ok, found = pcall(function()
        return s.find_entities_filtered{type = "electric-pole", force = character.force}
      end)
      for _, p in pairs(ok and found or {}) do
        local id = p.electric_network_id
        if id ~= nil and by_id[id] == nil then by_id[id] = p end
      end
    end
    d.poles, d.poles_tick, d.poles_dirty = by_id, game.tick, nil
  end
  return d.poles
end

local function check_power(character)
  local d = data()
  local seen = {}
  for id, pole in pairs(network_poles(character)) do
    if pole.valid then
      local ok, flow = pcall(function() return pole.electric_network.parent_network.flow_last_tick end)
      if ok and flow ~= nil and (flow.maximum_consumption or 0) > 0 then
        seen[id] = true
        local s = flow.consumption_satisfaction or 0
        if s < 0.999 then
          local since = d.power.low_since[id]
          if since == nil then
            d.power.low_since[id] = game.tick
          elseif game.tick - since >= events.POWER_LOW_TICKS and not d.power.reported[id] then
            d.power.reported[id] = true
            push({event = "power_low", surface = surface_name(pole), network = id,
                  satisfaction = math.floor(s * 100 + 0.5) / 100,
                  demand_w = math.floor(flow.maximum_consumption * 60 + 0.5),
                  production_max_w = math.floor((flow.maximum_production or 0) * 60 + 0.5),
                  position = pos_of(pole.position)})
          end
        else
          d.power.low_since[id], d.power.reported[id] = nil, nil
        end
      end
    end
  end
  for id in pairs(d.power.low_since) do
    if not seen[id] then d.power.low_since[id], d.power.reported[id] = nil, nil end
  end
end

local check_spawners_on

local function check_spawners(character)
  for _, surface in ipairs(watched_surfaces(character)) do
    check_spawners_on(character, surface)
  end
end

function check_spawners_on(character, surface)
  local d = data()
  local force = character.force
  local ok, spawners = pcall(function()
    return surface.find_entities_filtered{type = "unit-spawner"}
  end)
  if not ok then return end
  local spawn = {x = 0, y = 0}
  local oks, sp = pcall(function() return force.get_spawn_position(surface) end)
  if oks and sp then spawn = sp end
  local sight = honesty.sight(force, surface)
  for _, s in pairs(spawners or {}) do
    if s.valid and s.unit_number and not d.spawners_polluted[s.unit_number] and
       sight.entity(s) then
      local okp, p = pcall(function() return surface.get_pollution(s.position) end)
      if okp and type(p) == "number" and p > 0 then
        d.spawners_polluted[s.unit_number] = true
        local dx, dy = s.position.x - spawn.x, s.position.y - spawn.y
        push({event = "pollution_at_spawner", surface = surface.name, name = s.name, unit_number = s.unit_number,
              position = pos_of(s.position), pollution = r1(p),
              distance = r1(math.sqrt(dx * dx + dy * dy))})
      end
    end
  end
end

-- Every tick (control.lua's on_tick): the periodic checks, only while a run is running.
function events.on_tick()
  local t = game.tick
  local power_due = t % events.POWER_CHECK_TICKS == 0
  local spawner_due = t % events.SPAWNER_CHECK_TICKS == 0
  if not power_due and not spawner_due then return end
  if run.state() ~= "running" then return end
  local _, character = runner.resolve()
  if character == nil or not character.valid then return end
  if power_due then check_power(character) end
  if spawner_due then check_spawners(character) end
end

local alert_names = nil
local function alert_name(t)
  if alert_names == nil then
    alert_names = {}
    for k, v in pairs(defines.alert_type or {}) do alert_names[v] = k end
  end
  return alert_names[t] or tostring(t)
end

-- New alerts of the run's player since the last read (nothing without a player).
local function read_alerts(player)
  if player == nil or not player.valid then return end
  local ok, all = pcall(function() return player.get_alerts{} end)
  if not ok or type(all) ~= "table" then return end
  local d = data()
  local seen = {}
  for surface_index, by_type in pairs(all) do
    local sname = nil
    local oks, sf = pcall(function() return game.get_surface(surface_index) end)
    if oks and sf ~= nil then sname = sf.name end
    for t, list in pairs(by_type) do
      for _, a in pairs(list) do
        local target = a.target
        local tvalid = target ~= nil and target.valid
        local where = a.position or (tvalid and target.position) or nil
        local id = tvalid and target.unit_number or
                   (where and (r2(where.x) .. "," .. r2(where.y))) or tostring(a.tick)
        local key = tostring(t) .. "@" .. tostring(id) .. "@" .. tostring(surface_index)
        seen[key] = true
        if not d.alerts_seen[key] then
          local name = tvalid and target.name or (a.prototype and a.prototype.name) or nil
          local msg = nil
          if a.message ~= nil and type(a.message) == "string" then msg = a.message end
          push({event = "alert", surface = sname, alert = alert_name(t), name = name, position = pos_of(where),
                message = msg})
        end
      end
    end
  end
  d.alerts_seen = seen
end

-- Everything since the last read, then clear: list, dropped (0 when none).
function events.take(player)
  if run.state() == "running" then read_alerts(player) end
  local d = data()
  local list, dropped = d.list, d.dropped
  d.list, d.dropped = {}, 0
  return list, dropped
end

return events
