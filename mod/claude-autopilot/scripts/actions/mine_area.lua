-- mine_area {x1, y1, x2, y2, kinds? = ["trees", "rocks"]}: clear the trees and / or rocks in a
-- rectangle by hand, nearest first, walking between them.
--
-- Targets: the trees (type tree) and rocks (type simple-entity) whose position lies in the
-- rectangle, minable, and that the force can see (honesty.sight: in a charted chunk; what stands
-- in an uncharted chunk is not a target and is counted only as uncharted_chunks, never what is
-- there). At most MAX_TARGETS (500), the rectangle at most MAX_SIDE (128) tiles per side; more ->
-- bad_args with the count (nothing changes).
--
-- Each target, nearest to the character first (re-chosen after every one):
--   * room: its products (honesty.pickup_items: wood, stone, ...) must fit in the main inventory
--     (honesty.fits), else the command ends blocked / inventory_full with slots_needed /
--     slots_free, before mining it;
--   * out of hand-mining reach (honesty.reach_mine) -> walk.lua's steps towards it (pathfinder,
--     walking_state every tick, walking speed), stopping as soon as it is in reach;
--   * then mine.lua's own start / tick for it: selected and mining_state re-asserted every tick,
--     the reach checked every tick, the game mining at the character's real speed.
-- A target the character can't get to (no path, stuck, still out of reach, cannot_select,
-- no_progress with room left) is skipped and listed in `unreached`; after GIVE_UP (5) such
-- targets in a row the command ends blocked / unreachable. A target that vanished meanwhile
-- counts as `gone`.
--
-- Ends: finished when every target is mined (or gone); blocked / unreachable when some were
-- skipped (in `remaining` / `unreached`); blocked / inventory_full; interrupted by damage,
-- take_back, died, cancel. It yields at the real-time cap like any command and continues where
-- it stopped (mining progress on a tree carries over).
--
-- Report: {targets, mined = {trees, rocks}, gained = {item = n} (sum of every mine step's
-- gain), remaining = {count, nearest = [{name, position}] (at most 20)}, unreached = [{name,
-- position, reason}] (at most 20; unreached_count), gone, walked (tiles), walks,
-- uncharted_chunks, current? = {name, position}, slots_needed? / slots_free?, ticks}.
--
-- Honesty: writes nothing itself (audit item 16): every world write is walk.lua's (item 1) or
-- mine.lua's / target.lua's (item 2), with their checks, one step at a time.

local honesty = require("scripts.honesty")
local geom = require("scripts.geom")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")
local mine = require("scripts.actions.mine")

local mine_area = {interrupt_on = {"damaged"}}

local MAX_SIDE = 128
local MAX_TARGETS = 500
local MAX_LISTED = 20
local GIVE_UP = 5
local KIND_TYPES = {trees = "tree", rocks = "simple-entity"}
local KIND_OF = {tree = "trees", ["simple-entity"] = "rocks"}

local finite = targets.finite

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

local function minable(e)
  local ok, m = pcall(function()
    local mp = e.prototype.mineable_properties
    return e.minable and mp ~= nil and mp.minable
  end)
  return ok and m
end

-- args -> area, list of entity types; or nil, why.
local function parse(args)
  local a = {}
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    if not finite(args[k]) then return nil, "x1, y1, x2, y2 (numbers: the area's corners) are required" end
    a[k] = args[k]
  end
  if a.x2 <= a.x1 or a.y2 <= a.y1 then
    return nil, "x2 must be greater than x1 and y2 greater than y1"
  end
  if a.x2 - a.x1 > MAX_SIDE or a.y2 - a.y1 > MAX_SIDE then
    return nil, "the area is at most " .. MAX_SIDE .. " tiles per side: split it"
  end
  local kinds = args.kinds
  if kinds == nil then kinds = {"trees", "rocks"} end
  if type(kinds) ~= "table" or #kinds == 0 then
    return nil, "kinds must be a list of \"trees\" and / or \"rocks\""
  end
  local types, seen = {}, {}
  for _, k in pairs(kinds) do
    local t = KIND_TYPES[k]
    if t == nil then return nil, "kinds must be a list of \"trees\" and / or \"rocks\", got " ..
                                 tostring(k) end
    if not seen[t] then types[#types + 1] = t end
    seen[t] = true
  end
  return a, types
end

function mine_area.start(ctx, args)
  local area, types = parse(args)
  if area == nil then return {error = "bad_args", detail = types} end
  local c = ctx.character
  local force, surface = c.force, c.surface
  local sight = honesty.sight(force, surface)
  local list = {}
  for _, e in pairs(surface.find_entities_filtered{
      area = {{area.x1, area.y1}, {area.x2, area.y2}}, type = types}) do
    -- the area query returns what touches the rectangle; a target's position must lie in it
    local p = e.valid and e.position
    if p and p.x >= area.x1 and p.x <= area.x2 and p.y >= area.y1 and p.y <= area.y2 and
       sight.entity(e) and minable(e) then
      list[#list + 1] = {entity = e, name = e.name, kind = KIND_OF[e.type],
                         position = {x = e.position.x, y = e.position.y}}
    end
  end
  if #list > MAX_TARGETS then
    return {error = "bad_args", detail = string.format("%d trees / rocks in that area, at most %d "
            .. "per command: give a smaller area", #list, MAX_TARGETS)}
  end
  local slot = ctx.slot
  slot.list = list
  slot.uncharted = honesty.charted_area(force, surface, area, nil, sight).uncharted
  slot.mined = {trees = 0, rocks = 0}
  slot.gained, slot.unreached, slot.gone, slot.fails = {}, {}, 0, 0
  slot.walked, slot.walks = 0, 0
  if #list == 0 then return {status = "finished"} end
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

local function close_mining(ctx)
  local slot = ctx.slot
  local m = slot.mining
  if m == nil then return end
  local mctx = sub(ctx, m.slot)
  local ok, rep = pcall(mine.report, mctx)
  if ok and rep then add_gained(slot, rep.gained) end
  mine.stop(mctx)
  slot.mining = nil
end

-- The nearest target not done yet, by index; targets that vanished are counted gone.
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

-- Skip target i; ends the command after GIVE_UP skips in a row.
local function unreached(ctx, i, reason)
  local slot = ctx.slot
  local t = slot.list[i]
  t.done = "unreached"
  slot.unreached[#slot.unreached + 1] = {name = t.name, position = t.position,
                                         reason = tostring(reason)}
  slot.fails = slot.fails + 1
  if slot.fails >= GIVE_UP then return {status = "blocked", reason = "unreachable"} end
  return nil
end

local function finished(ctx)
  if #ctx.slot.unreached > 0 then return {status = "blocked", reason = "unreachable"} end
  return {status = "finished"}
end

local step -- forward

local function start_mining(ctx, i)
  local slot = ctx.slot
  local t = slot.list[i]
  local mslot = {}
  local res = mine.start(sub(ctx, mslot), {x = t.position.x, y = t.position.y, name = t.name})
  if res and res.error then
    if not t.entity.valid then
      t.done, slot.gone = "gone", slot.gone + 1
      return step(ctx)
    end
    local r = unreached(ctx, i, res.detail)
    if r then return r end
    return step(ctx)
  end
  if res and res.status then -- refused at start (out_of_reach): nothing was set
    local r = unreached(ctx, i, res.reason)
    if r then return r end
    return step(ctx)
  end
  slot.mining = {slot = mslot, index = i}
  slot.current = i
  return nil
end

local function walk_tolerance(e)
  local ok, box = pcall(function() return e.prototype.collision_box end)
  local half = 0.5
  if ok and box then
    half = math.max(box.right_bottom.x - box.left_top.x, box.right_bottom.y - box.left_top.y) / 2
  end
  return math.min(3, 1.5 + half)
end

-- Mine the next target, or walk towards it, or finish.
step = function(ctx)
  local slot, c = ctx.slot, ctx.character
  local i = nearest(ctx)
  if i == nil then return finished(ctx) end
  local t = slot.list[i]
  slot.current = i
  local fits, room = honesty.fits(c, honesty.pickup_items(t.entity))
  if not fits then
    slot.room = room
    return {status = "blocked", reason = "inventory_full"}
  end
  if honesty.reach_mine(c, t.entity) then return start_mining(ctx, i) end
  if slot.walked_for == i then
    local r = unreached(ctx, i, "out_of_reach after walking")
    if r then return r end
    return step(ctx)
  end
  slot.walked_for = i
  local wslot = {}
  slot.walk = {slot = wslot, index = i}
  local res = walk.start(sub(ctx, wslot), {x = t.position.x, y = t.position.y,
                                           tolerance = walk_tolerance(t.entity)})
  if res and (res.error or res.status) then
    close_walk(ctx)
    if res.status == "finished" then return step(ctx) end
    local r = unreached(ctx, i, res.reason or res.detail)
    if r then return r end
    return step(ctx)
  end
  return nil
end

local function walk_ended(ctx, res)
  local slot = ctx.slot
  local i = slot.walk.index
  close_walk(ctx)
  local t = slot.list[i]
  if not t.entity.valid then return step(ctx) end
  if honesty.reach_mine(ctx.character, t.entity) then return start_mining(ctx, i) end
  local r = unreached(ctx, i, res.reason or "out_of_reach after walking")
  if r then return r end
  return step(ctx)
end

local function mine_ended(ctx, res)
  local slot = ctx.slot
  local i = slot.mining.index
  local t = slot.list[i]
  close_mining(ctx)
  if res.status == "finished" then
    t.done = "mined"
    slot.mined[t.kind] = slot.mined[t.kind] + 1
    slot.fails = 0
    return step(ctx)
  end
  if res.reason == "target_gone" or not t.entity.valid then
    t.done, slot.gone = "gone", slot.gone + 1
    return step(ctx)
  end
  if res.reason == "no_progress" then
    local fits, room = honesty.fits(ctx.character, honesty.pickup_items(t.entity))
    if not fits then
      slot.room = room
      return {status = "blocked", reason = "inventory_full"}
    end
  end
  local r = unreached(ctx, i, res.reason)
  if r then return r end
  return step(ctx)
end

function mine_area.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local t = slot.list[slot.walk.index]
    -- in reach on the way: stop walking and mine, as a player would
    if t.entity.valid and honesty.reach_mine(ctx.character, t.entity) then
      local i = slot.walk.index
      close_walk(ctx)
      return start_mining(ctx, i)
    end
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  if slot.mining then
    local res = mine.tick(sub(ctx, slot.mining.slot))
    if res == nil then return nil end
    return mine_ended(ctx, res)
  end
  return step(ctx)
end

function mine_area.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx, res)
end

function mine_area.report(ctx)
  local slot, c = ctx.slot, ctx.character
  if slot.list == nil then return {} end
  local gained = {}
  for k, v in pairs(slot.gained) do gained[k] = v end
  if slot.mining then
    local ok, rep = pcall(mine.report, sub(ctx, slot.mining.slot))
    for k, v in pairs(ok and rep and rep.gained or {}) do gained[k] = (gained[k] or 0) + v end
  end
  local walked = slot.walked
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk.slot))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local left = {}
  local pos = (c and c.valid) and c.position or {x = 0, y = 0}
  for _, t in ipairs(slot.list) do
    if t.done ~= "mined" and t.done ~= "gone" and t.entity.valid then
      left[#left + 1] = {name = t.name, position = t.position,
                         d = geom.distance(pos, t.position)}
    end
  end
  table.sort(left, function(a, b) return a.d < b.d end)
  local nearest_left = {}
  for k = 1, math.min(#left, MAX_LISTED) do
    nearest_left[k] = {name = left[k].name, position = left[k].position}
  end
  local un = {}
  for k = 1, math.min(#slot.unreached, MAX_LISTED) do un[k] = slot.unreached[k] end
  local r = {targets = #slot.list, mined = slot.mined, gained = gained,
             remaining = {count = #left, nearest = nearest_left}, unreached = un,
             unreached_count = #slot.unreached, gone = slot.gone, walked = round(walked),
             walks = slot.walks, uncharted_chunks = slot.uncharted}
  local cur = slot.current and slot.list[slot.current]
  if cur and cur.done == nil then r.current = {name = cur.name, position = cur.position} end
  if slot.room then r.slots_needed, r.slots_free = slot.room.slots_needed, slot.room.slots_free end
  return r
end

function mine_area.stop(ctx)
  close_walk(ctx)
  close_mining(ctx)
end

return mine_area
