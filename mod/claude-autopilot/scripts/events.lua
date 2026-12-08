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
--   destroyed          on_entity_died: {name, unit_number, position, cause?} for the force's
--                      buildings (not trees, rocks, ore, items on the ground, ghosts, corpses, nor
--                      the run's character, whose death the runner reports as an interrupt).
--   alert              player.get_alerts{} read when the events are read, only when the run has
--                      a player (none on the test server): {alert (type name), name (target or
--                      prototype), position?, message?}; each alert is reported once while it
--                      stays up (keyed by type and target), again if it goes away and comes back.
-- At most MAX events are kept; later ones are counted in `dropped` and reported with the list.
-- ap_start clears the buffer (a new run starts with no old events).

local run = require("scripts.run")
local runner = require("scripts.runner")

local events = {}

events.MAX = 50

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
local function run_force()
  if run.state() ~= "running" then return nil end
  local _, character = runner.resolve()
  if character == nil or not character.valid then return nil end
  return character.force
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
  if muted > 0 then return end
  local force = run_force()
  local e = ev.entity
  if force == nil or e == nil or not e.valid or NOT_BUILDINGS[e.type] then return end
  if not same_force(e.force, force) then return end
  push({event = "built", name = e.name, unit_number = e.unit_number, position = pos_of(e.position),
        by = ev.player_index and "player" or "script"})
end

function events.on_entity_died(ev)
  local force = run_force()
  local e = ev.entity
  if force == nil or e == nil or not e.valid or NOT_BUILDINGS[e.type] then return end
  if not same_force(e.force, force) then return end
  local cause = nil
  if ev.cause and ev.cause.valid then cause = ev.cause.name end
  push({event = "destroyed", name = e.name, unit_number = e.unit_number,
        position = pos_of(e.position), cause = cause})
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
  for _, by_type in pairs(all) do
    for t, list in pairs(by_type) do
      for _, a in pairs(list) do
        local target = a.target
        local tvalid = target ~= nil and target.valid
        local where = a.position or (tvalid and target.position) or nil
        local id = tvalid and target.unit_number or
                   (where and (r2(where.x) .. "," .. r2(where.y))) or tostring(a.tick)
        local key = tostring(t) .. "@" .. tostring(id)
        seen[key] = true
        if not d.alerts_seen[key] then
          local name = tvalid and target.name or (a.prototype and a.prototype.name) or nil
          local msg = nil
          if a.message ~= nil and type(a.message) == "string" then msg = a.message end
          push({event = "alert", alert = alert_name(t), name = name, position = pos_of(where),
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
