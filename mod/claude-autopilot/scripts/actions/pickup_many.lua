-- pickup_many {unit_numbers = [n, ...]}: pick up several of your buildings by hand, nearest
-- first, walking between them.
--
-- The whole list is checked first (bad_args naming unit_numbers[i], 1-based, and nothing
-- changes): at most MAX_UNITS (200) positive integers without repeats, each a building of the
-- character's force that can be picked up (pickup.refusal: not a tree / rock / resource, not
-- another force's, minable). The force's own buildings are always visible (honesty.lua, "what
-- the map shows"), so no building is hidden from this list.
--
-- Each building, nearest to the character first (re-chosen after every one):
--   * out of reach (honesty.reach_pickup: the game's can_reach_entity, 10 tiles to its box) ->
--     walk.lua's steps towards it, stopping as soon as it is in reach;
--   * then pickup.lua's own start / tick for it: the inventory check for the building and its
--     contents (honesty.fits), selected and mining_state every tick at the building's real
--     mining time; the game moves the building's item and its contents into the inventory.
-- The first one that can't be picked up stops the command (blocked with pickup's reason:
-- inventory_full with slots_needed / slots_free, out_of_reach when no walk gets near it,
-- cannot_select, no_progress), with `failed` saying which; the rest stays in `remaining`. A
-- building that vanished meanwhile counts as `gone`.
--
-- Report: {total, picked = [{unit_number, name, position}], gained = {item = n} (sum of every
-- pickup step's gain), remaining = [{unit_number, name, position}], gone, failed? = {unit_number,
-- name, position, reason}, walked (tiles), walks, slots_needed? / slots_free?, ticks}.
--
-- Honesty: writes nothing itself (audit item 17): every world write is walk.lua's (item 1) or
-- pickup.lua's / target.lua's (item 7), with their checks, one step at a time.

local honesty = require("scripts.honesty")
local geom = require("scripts.geom")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")
local pickup = require("scripts.actions.pickup")

local pickup_many = {interrupt_on = {"damaged"}}

local MAX_UNITS = 200
local WALK_TOLERANCE = 5

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

-- The force's entities by unit number, searched once over the surface for the ones the game
-- can't look up directly (get_entity_by_unit_number misses e.g. a stone furnace).
local function resolver(c)
  local index = nil
  return function(n)
    local e = targets.by_unit_number(c, n)
    if e ~= nil then return e end
    if index == nil then
      index = {}
      for _, f in pairs(c.surface.find_entities_filtered{force = c.force}) do
        if f.valid and f.unit_number then index[f.unit_number] = f end
      end
    end
    return index[n]
  end
end

local function parse(ctx, args)
  local list = args.unit_numbers
  if type(list) ~= "table" or #list == 0 then
    return nil, "unit_numbers (a list of your buildings' unit_numbers) is required"
  end
  local n = 0
  for _ in pairs(list) do n = n + 1 end
  if n ~= #list then return nil, "unit_numbers must be a list" end
  if #list > MAX_UNITS then
    return nil, string.format("at most %d buildings per command, got %d", MAX_UNITS, #list)
  end
  local c = ctx.character
  local find = resolver(c)
  local seen, out = {}, {}
  for i, u in ipairs(list) do
    local where = string.format("unit_numbers[%d]: ", i)
    if not targets.finite(u) or u <= 0 or u ~= math.floor(u) then
      return nil, where .. "must be a positive integer"
    end
    if seen[u] then return nil, where .. u .. " is listed twice" end
    seen[u] = true
    local e = find(u)
    if e == nil then return nil, where .. "no building with unit_number " .. u end
    local refused = pickup.refusal(c, e)
    if refused then return nil, where .. refused end
    out[#out + 1] = {entity = e, unit_number = u, name = e.name,
                     position = {x = e.position.x, y = e.position.y}}
  end
  return out
end

function pickup_many.start(ctx, args)
  local list, why = parse(ctx, args)
  if list == nil then return {error = "bad_args", detail = why} end
  local slot = ctx.slot
  slot.list, slot.picked, slot.gained, slot.gone = list, {}, {}, 0
  slot.walked, slot.walks = 0, 0
  return nil -- from the next tick, while the game runs
end

local function add_gained(slot, got)
  for name, n in pairs(got or {}) do slot.gained[name] = (slot.gained[name] or 0) + n end
end

local function close_walk(ctx)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w.slot)
  local ok, rep = pcall(walk.report, wctx)
  if ok and rep then slot.walked = slot.walked + (rep.distance_walked or 0) end
  walk.stop(wctx)
  slot.walks = slot.walks + 1
  slot.walk = nil
end

local function close_pickup(ctx)
  local slot = ctx.slot
  local p = slot.pickup
  if p == nil then return nil end
  local pctx = sub(ctx, p.slot)
  local ok, rep = pcall(pickup.report, pctx)
  if ok and rep then
    add_gained(slot, rep.gained)
    if rep.slots_needed then
      slot.room = {slots_needed = rep.slots_needed, slots_free = rep.slots_free}
    end
  end
  pickup.stop(pctx)
  slot.pickup = nil
end

local function nearest(ctx)
  local slot, pos = ctx.slot, ctx.character.position
  local best, best_d = nil, nil
  for i, t in ipairs(slot.list) do
    if t.done == nil then
      if not t.entity.valid then
        t.done = "gone"
        slot.gone = slot.gone + 1
      else
        local d = geom.distance(pos, t.position)
        if best_d == nil or d < best_d then best, best_d = i, d end
      end
    end
  end
  return best
end

local function fail(ctx, i, reason, detail)
  local t = ctx.slot.list[i]
  ctx.slot.failed = {unit_number = t.unit_number, name = t.name, position = t.position,
                     reason = reason, detail = detail}
  return {status = "blocked", reason = reason}
end

local step -- forward

local function start_pickup(ctx, i)
  local slot = ctx.slot
  local t = slot.list[i]
  local pslot = {}
  slot.pickup = {slot = pslot, index = i}
  local res = pickup.start(sub(ctx, pslot), {unit_number = t.unit_number})
  if res and res.error then
    close_pickup(ctx)
    if not t.entity.valid then
      t.done, slot.gone = "gone", slot.gone + 1
      return step(ctx)
    end
    return fail(ctx, i, "cannot_pickup", res.detail)
  end
  if res and res.status then -- refused at start (out_of_reach, inventory_full): nothing set
    close_pickup(ctx)
    return fail(ctx, i, res.reason)
  end
  return nil
end

step = function(ctx)
  local slot, c = ctx.slot, ctx.character
  local i = nearest(ctx)
  if i == nil then return {status = "finished"} end
  local t = slot.list[i]
  if honesty.reach_pickup(c, t.entity) then return start_pickup(ctx, i) end
  if slot.walked_for == i then
    return fail(ctx, i, "out_of_reach", "still out of reach after walking towards it")
  end
  slot.walked_for = i
  local wslot = {}
  slot.walk = {slot = wslot, index = i}
  local res = walk.start(sub(ctx, wslot), {x = t.position.x, y = t.position.y,
                                           tolerance = WALK_TOLERANCE})
  if res and (res.error or res.status) then
    close_walk(ctx)
    if res.status == "finished" then return step(ctx) end
    return fail(ctx, i, "out_of_reach", tostring(res.reason or res.detail))
  end
  return nil
end

local function walk_ended(ctx, res)
  local slot = ctx.slot
  local i = slot.walk.index
  close_walk(ctx)
  local t = slot.list[i]
  if not t.entity.valid then return step(ctx) end
  if honesty.reach_pickup(ctx.character, t.entity) then return start_pickup(ctx, i) end
  return fail(ctx, i, "out_of_reach", "could not walk within reach (" ..
              tostring(res.reason or res.status) .. ")")
end

local function pickup_ended(ctx, res)
  local slot = ctx.slot
  local i = slot.pickup.index
  local t = slot.list[i]
  close_pickup(ctx)
  if res.status == "finished" then
    t.done = "picked"
    slot.picked[#slot.picked + 1] = {unit_number = t.unit_number, name = t.name,
                                     position = t.position}
    return step(ctx)
  end
  if res.reason == "target_gone" then
    t.done, slot.gone = "gone", slot.gone + 1
    return step(ctx)
  end
  return fail(ctx, i, res.reason)
end

function pickup_many.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local t = slot.list[slot.walk.index]
    if t.entity.valid and honesty.reach_pickup(ctx.character, t.entity) then
      local i = slot.walk.index
      close_walk(ctx)
      return start_pickup(ctx, i)
    end
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  if slot.pickup then
    local res = pickup.tick(sub(ctx, slot.pickup.slot))
    if res == nil then return nil end
    return pickup_ended(ctx, res)
  end
  return step(ctx)
end

function pickup_many.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx, res)
end

function pickup_many.report(ctx)
  local slot = ctx.slot
  if slot.list == nil then return {} end
  local gained = {}
  for k, v in pairs(slot.gained) do gained[k] = v end
  if slot.pickup then
    local ok, rep = pcall(pickup.report, sub(ctx, slot.pickup.slot))
    for k, v in pairs(ok and rep and rep.gained or {}) do gained[k] = (gained[k] or 0) + v end
  end
  local walked = slot.walked
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk.slot))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local remaining = {}
  for _, t in ipairs(slot.list) do
    if t.done == nil and t.entity.valid then
      remaining[#remaining + 1] = {unit_number = t.unit_number, name = t.name,
                                   position = t.position}
    end
  end
  local r = {total = #slot.list, picked = slot.picked, gained = gained, remaining = remaining,
             gone = slot.gone, failed = slot.failed, walked = round(walked), walks = slot.walks}
  if slot.failed and slot.failed.detail then r.detail = slot.failed.detail end
  if slot.room then r.slots_needed, r.slots_free = slot.room.slots_needed, slot.room.slots_free end
  return r
end

function pickup_many.stop(ctx)
  close_walk(ctx)
  close_pickup(ctx)
end

return pickup_many
