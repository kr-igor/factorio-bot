-- wait {ticks} or {until, max_ticks?}: let game time pass, as a player standing still does. The
-- character does nothing (no state is set); the player's machines run, research progresses, the
-- character's own crafting queue goes on. Nothing is written to the world (honesty.lua's audit
-- list, item 15): only the runner unpauses and pauses the game (item 3; with the run's
-- pause_while_thinking off the game runs between commands too, and wait counts its own ticks).
--
--   ticks      1..MAX_TICKS game ticks pass, exactly (finished on the command's ticks-th tick).
--   until      exactly one condition, checked every tick (a few reads):
--                research_done = true          the research current when the wait starts is done
--                research_done = "<technology>"  that technology is researched
--                item_count = {name, count}    the character's main inventory holds >= count
--                entity_output = {unit_number, item, count}  a building's output (a chest's
--                                              contents when it has no output) holds >= count
--                entity_status = {unit_number, status}  a building's status is `status` (a
--                                              defines.entity_status name: working, no_fuel,
--                                              no_input_fluid, output_full, ...)
--                respawned = true              the run's character exists (after a death: the
--                                              game has respawned it)
--                queue_empty = true            the character's crafting queue is empty
--                crafted = {recipe | item, count?}  hand crafts (main crafts, scripts/crafting.lua):
--                                              with count, `count` crafts of the recipe (or
--                                              `count` of the item made by finished crafts) have
--                                              finished since the wait started; without count,
--                                              no craft of the recipe (or making the item) is
--                                              left in the queue (met at once when none is)
--   max_ticks  with until: give up after this many ticks (1..MAX_TICKS, default MAX_TICKS).
--
-- Refused with bad_args (nothing changed, no tick): neither or both of ticks / until, ticks or
-- max_ticks out of range, max_ticks with ticks, until not exactly one known condition, an unknown
-- item / technology / status, a building not found within target's search radius (64 tiles of
-- the character) or not of the character's force, entity_output on a building without an output
-- or chest (a burner drill drops its ore on the ground or into the building in front),
-- research_done = true with nothing being researched, crafted without exactly one of recipe and
-- item (an unknown recipe or item).
--
-- While the character is dead (runner.dead) wait is the one command that runs (while_dead): the
-- game time a player spends waiting for the respawn. Then only ticks, respawned and
-- research_done are taken (the others watch the character or a building near it); the command
-- runs on through the respawn (report.respawned says whether the character is back).
--
-- Ends: finished (condition_met = true) when the condition holds - at once (no tick) when it
-- already holds at the start; finished with reason max_ticks (condition_met = false) after
-- max_ticks; blocked / entity_gone when the watched building disappears; blocked /
-- inventory_full (crafted, queue_empty) when the game holds the crafting queue because a finished
-- craft does not fit in the inventory (it would never move on); interrupted as usual
-- (take_back, damaged, died, run_ended, cancelled; yielded at the companion's real-time cap).
-- Report: {waited (ticks waited), condition_met, value (the watched value now: a count, a status
-- name, research progress 0..1 / "researched"; queue_empty: crafts left in the queue; crafted:
-- crafts / items finished since the start with count, else crafts left), until or ticks (as
-- asked), ticks}.

local targets = require("scripts.target")
local honesty = require("scripts.honesty")
local crafting = require("scripts.crafting")

local wait = {interrupt_on = {"damaged"}, while_dead = true}

wait.MAX_TICKS = 36000

local CONDITIONS = {research_done = true, item_count = true, entity_output = true,
                    entity_status = true, respawned = true, queue_empty = true, crafted = true}
local CONDITION_NAMES = "research_done, item_count, entity_output, entity_status, respawned, "
                        .. "queue_empty or crafted"
local CRAFTING = {queue_empty = true, crafted = true}

local function positive_int(v, max)
  return targets.finite(v) and v >= 1 and v == math.floor(v) and v <= max
end

local function known_item(name)
  if type(name) ~= "string" or name == "" then return false end
  local ok, p = pcall(function() return prototypes.item[name] end)
  return ok and p ~= nil
end

local status_names = nil
-- defines.entity_status value -> name
function wait.status_name(v)
  if v == nil then return nil end
  if status_names == nil then
    status_names = {}
    for k, n in pairs(defines.entity_status or {}) do status_names[n] = k end
  end
  return status_names[v] or tostring(v)
end

local function status_of(e)
  local ok, s = pcall(function() return e.status end)
  if ok then return s end
  return nil
end

-- The inventories entity_output counts: output, or chest when the building has no output.
local function watched_inventories(e)
  local outs, chests = {}, {}
  for _, inv in ipairs(honesty.entity_inventories(e)) do
    if inv.class == "output" then outs[#outs + 1] = inv.inventory end
    if inv.class == "chest" then chests[#chests + 1] = inv.inventory end
  end
  if #outs > 0 then return outs end
  return chests
end

local function output_count(e, item)
  local n = 0
  for _, inv in ipairs(watched_inventories(e)) do n = n + inv.get_item_count(item) end
  return n
end

local function building(ctx, unit, what)
  if not positive_int(unit, 2 ^ 53) then
    return nil, what .. ".unit_number must be a positive integer"
  end
  local e, why = targets.find(ctx, {unit_number = unit})
  if e == nil then return nil, why end
  if e.force ~= ctx.character.force then
    return nil, e.name .. " " .. unit .. " is not one of your buildings"
  end
  return e
end

-- Checks `until`; fills slot.cond. Returns nil or a bad_args detail.
local function parse_until(ctx, u)
  if type(u) ~= "table" then
    return "until must be an object with one condition: " .. CONDITION_NAMES
  end
  local key, n = nil, 0
  for k in pairs(u) do
    n = n + 1
    key = k
  end
  if n ~= 1 or not CONDITIONS[key] then
    return "until must hold exactly one condition: " .. CONDITION_NAMES
  end
  local v = u[key]
  local cond = {kind = key}
  local slot = ctx.slot
  if ctx.character == nil and key ~= "research_done" and key ~= "respawned" then
    return "your character is dead: while dead, wait takes ticks or until respawned (or "
           .. "research_done)"
  end
  if key == "respawned" then
    if v ~= true then return "respawned must be true" end
  elseif key == "queue_empty" then
    if v ~= true then return "queue_empty must be true" end
  elseif key == "crafted" then
    if type(v) ~= "table" or (v.recipe == nil) == (v.item == nil) then
      return "crafted must be {recipe, count?} or {item, count?}: exactly one of recipe and item"
    end
    for k in pairs(v) do
      if k ~= "recipe" and k ~= "item" and k ~= "count" then
        return "crafted takes recipe or item, and count"
      end
    end
    if v.recipe ~= nil then
      local ok, r = pcall(function() return ctx.character.force.recipes[v.recipe] end)
      if type(v.recipe) ~= "string" or not ok or r == nil then
        return "crafted.recipe must be a known recipe name"
      end
      cond.recipe = v.recipe
    else
      if not known_item(v.item) then return "crafted.item must be a known item name" end
      cond.item = v.item
    end
    if v.count ~= nil then
      if not positive_int(v.count, 2 ^ 31) then return "crafted.count must be a positive integer" end
      cond.count = v.count
      crafting.look(ctx.character)
      cond.base = crafting.finished(ctx.character, cond.recipe, cond.item)
    end
  elseif key == "research_done" then
    local force = ctx.force
    if v == true then
      local cur = force.current_research
      if cur == nil then
        return "nothing is being researched: set_research first, or give research_done a "
               .. "technology name"
      end
      cond.technology = cur.name
    elseif type(v) == "string" and v ~= "" then
      local ok, t = pcall(function() return force.technologies[v] end)
      if not ok or t == nil then return "unknown technology " .. v end
      cond.technology = v
    else
      return "research_done must be true (the current research) or a technology name"
    end
  elseif key == "item_count" then
    if type(v) ~= "table" or not known_item(v.name) then
      return "item_count must be {name, count} with a known item name"
    end
    if not positive_int(v.count, 2 ^ 31) then
      return "item_count.count must be a positive integer"
    end
    cond.item, cond.count = v.name, v.count
  else
    if type(v) ~= "table" then return key .. " must be an object" end
    local e, why = building(ctx, v.unit_number, key)
    if e == nil then return why end
    cond.entity, cond.unit_number = e, v.unit_number
    if key == "entity_output" then
      if not known_item(v.item) then return "entity_output.item must be a known item name" end
      if not positive_int(v.count, 2 ^ 31) then
        return "entity_output.count must be a positive integer"
      end
      if #watched_inventories(e) == 0 then
        return e.name .. " has no output or chest inventory (a burner-mining-drill drops its ore "
               .. "in front of it: watch the building it feeds)"
      end
      cond.item, cond.count = v.item, v.count
    else
      if type(v.status) ~= "string" or (defines.entity_status or {})[v.status] == nil then
        local names = {}
        for k in pairs(defines.entity_status or {}) do names[#names + 1] = k end
        table.sort(names)
        return "entity_status.status must be one of: " .. table.concat(names, ", ")
      end
      if status_of(e) == nil then return e.name .. " has no status" end
      cond.status = v.status
    end
  end
  slot.cond = cond
  return nil
end

-- The watched value now, and whether the condition holds; nil when the building is gone.
local function check(ctx)
  local cond = ctx.slot.cond
  if cond.kind == "respawned" then
    return ctx.character ~= nil, ctx.character ~= nil
  elseif cond.kind == "queue_empty" then
    local n = crafting.total(crafting.queue(ctx.character))
    return n, n == 0
  elseif cond.kind == "crafted" then
    if cond.count then
      local n = crafting.finished(ctx.character, cond.recipe, cond.item) - cond.base
      return n, n >= cond.count
    end
    local left = crafting.left(ctx.character, cond.recipe, cond.item)
    return left, left == 0
  elseif cond.kind == "research_done" then
    local force = ctx.force
    local t = force.technologies[cond.technology]
    if t.researched then return "researched", true end
    local p = 0
    local cur = force.current_research
    if cur ~= nil and cur.name == cond.technology then
      local ok, v = pcall(function() return force.research_progress end)
      p = ok and v or 0
    end
    return math.floor(p * 100 + 0.5) / 100, false
  elseif cond.kind == "item_count" then
    local n = honesty.item_count(ctx.character, cond.item)
    return n, n >= cond.count
  end
  local e = cond.entity
  if e == nil or not e.valid then return nil, false, true end
  if cond.kind == "entity_output" then
    local n = output_count(e, cond.item)
    return n, n >= cond.count
  end
  local s = status_of(e)
  local name = wait.status_name(s)
  return name, name == cond.status
end

function wait.start(ctx, args)
  local slot = ctx.slot
  slot.waited = 0
  if ctx.character == nil then slot.dead_start = true end
  if (args.ticks == nil) == (args["until"] == nil) then
    return {error = "bad_args", detail = "give ticks (1.." .. wait.MAX_TICKS .. ") or until "
            .. "(one condition), not both"}
  end
  if args.ticks ~= nil then
    if args.max_ticks ~= nil then
      return {error = "bad_args", detail = "max_ticks goes with until; with ticks the wait is "
              .. "exactly that long"}
    end
    if not positive_int(args.ticks, wait.MAX_TICKS) then
      return {error = "bad_args", detail = "ticks must be an integer from 1 to " .. wait.MAX_TICKS
              .. " (60 ticks = 1 second)"}
    end
    slot.ticks = args.ticks
    return nil
  end
  local max = args.max_ticks
  if max == nil then max = wait.MAX_TICKS end
  if not positive_int(max, wait.MAX_TICKS) then
    return {error = "bad_args", detail = "max_ticks must be an integer from 1 to "
            .. wait.MAX_TICKS}
  end
  slot.max_ticks = max
  local why = parse_until(ctx, args["until"])
  if why then return {error = "bad_args", detail = why} end
  slot["until"] = args["until"]
  local value, met = check(ctx)
  slot.value = value
  if met then
    slot.met = true
    return {status = "finished"}
  end
  return nil
end

function wait.tick(ctx)
  local slot = ctx.slot
  slot.waited = slot.waited + 1
  if slot.ticks then
    if slot.waited >= slot.ticks then
      slot.met = true
      return {status = "finished"}
    end
    return nil
  end
  local value, met, gone = check(ctx)
  if gone then return {status = "blocked", reason = "entity_gone"} end
  slot.value = value
  if met then
    slot.met = true
    return {status = "finished"}
  end
  -- held through this wait's own ticks too (a hold seen at the start may be freed already: the
  -- room made before the wait shows only once the game moves the queue on)
  if CRAFTING[slot.cond.kind] then
    slot.held_ticks = crafting.held() and (slot.held_ticks or 0) + 1 or 0
    if slot.held_ticks > crafting.HELD_TICKS then
      return {status = "blocked", reason = "inventory_full"}
    end
  end
  if slot.waited >= slot.max_ticks then
    return {status = "finished", reason = "max_ticks"}
  end
  return nil
end

function wait.report(ctx)
  local slot = ctx.slot
  local r = {waited = slot.waited or 0, condition_met = slot.met == true}
  if slot.dead_start then r.respawned = ctx.character ~= nil end
  if slot.ticks then
    r.wait_ticks = slot.ticks
  else
    r["until"] = slot["until"]
    r.max_ticks = slot.max_ticks
    r.value = slot.value
  end
  return r
end

function wait.stop(ctx)
end

return wait
