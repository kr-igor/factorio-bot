-- upgrade {x1, y1, x2, y2, from, to, max?}: the character's upgrade planner. Every building of the
-- character's force named `from` in the area (at most 64 x 64 tiles) is fast-replaced by `to`
-- (inserter -> fast-inserter, transport-belt -> fast-transport-belt, assembling-machine-1 ->
-- assembling-machine-2, stone-furnace -> steel-furnace), one at a time, nearest first
-- (re-chosen after each), at the same position and direction.
--
-- Checked first, nothing changes on a refusal (bad_args): the area, both names are entities with
-- the same non-empty fast_replaceable_group, `to` differs from `from`, neither is an underground
-- belt / pipe-to-ground / loader (their pairs and ends are not swapped here: use place), `to` has
-- an item to place it and is unlocked (the item's recipe is enabled for the force, or the
-- character already holds the item).
--
-- Per building: out of build reach -> walk.lua's steps towards it (item 1), then place.lua's own
-- start / tick (every place check: items, reach, can_place, the fast-replace, the old item back
-- into the inventory). Nothing is written here. A building that can't be replaced is skipped with
-- its reason and the run goes on; 5 failures in a row stop it (blocked, too_many_failures); the
-- `to` items running out stops it (blocked, no_item) with needed_items.
--
-- Report: {replaced, remaining_in_area, needed_items? = {to-item = n more}, skipped =
-- [{unit_number, reason}] (at most 10; skipped_total), walked_tiles, from, to}.
--
-- robots = true: the upgrade planner from remote view instead (honesty.lua item G): every such
-- building in the area, on `surface` (any surface of the force; default the character's), in a
-- charted chunk, gets an upgrade order (`order_upgrade`), at once, no walking and no item:
-- construction robots bring `to` from the network's storage and take the old one back. At most
-- MAX_ORDERS per call. Report {robots, from, to, ordered, already (orders standing), uncharted,
-- need = {to-item = n}, surface}; nothing ordered and none standing: blocked / nothing_to_upgrade.

local honesty = require("scripts.honesty")
local geom = require("scripts.geom")
local surfaces = require("scripts.surfaces")
local walk = require("scripts.actions.walk")
local place = require("scripts.actions.place")

local upgrade = {interrupt_on = {"damaged"}}

local MAX_SIDE = 64
local MAX_ORDERS = 500
local MAX_FAILS = 5
local MAX_SKIPPED = 10
local WALK_TOLERANCE = 5
local SKIP_TYPES = {["underground-belt"] = true, ["pipe-to-ground"] = true, loader = true,
                    ["loader-1x1"] = true, ["linked-belt"] = true}

local function round(v) return math.floor(v * 100 + 0.5) / 100 end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

local function proto(name)
  local ok, p = pcall(function() return prototypes.entity[name] end)
  return ok and p or nil
end

local function group_of(p)
  local ok, g = pcall(function() return p.fast_replaceable_group end)
  if ok and g ~= "" then return g end
  return nil
end

local function item_of(p)
  local ok, list = pcall(function() return p.items_to_place_this end)
  local first = ok and list and list[1] or nil
  return first and first.name or nil
end

local function direction_name(d)
  for _, n in ipairs({"north", "east", "south", "west"}) do
    if defines.direction[n] == d then return n end
  end
  return "north"
end

local function num(v) return type(v) == "number" and v == v and math.abs(v) < 1e9 end

local function parse(ctx, args)
  local c = ctx.character
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    if not num(args[k]) then return nil, k .. " must be a number" end
  end
  if args.x2 <= args.x1 or args.y2 <= args.y1 then
    return nil, "x2 must be greater than x1 and y2 greater than y1 (x1, y1 is the top-left corner)"
  end
  if args.x2 - args.x1 > MAX_SIDE or args.y2 - args.y1 > MAX_SIDE then
    return nil, "the area is at most " .. MAX_SIDE .. " x " .. MAX_SIDE .. " tiles: split it"
  end
  local from, to = args.from, args.to
  if type(from) ~= "string" or type(to) ~= "string" then
    return nil, "from and to must be entity names"
  end
  local pf, pt = proto(from), proto(to)
  if pf == nil then return nil, "unknown entity " .. from end
  if pt == nil then return nil, "unknown entity " .. to end
  if from == to then return nil, "from and to are the same entity" end
  if SKIP_TYPES[pf.type] or SKIP_TYPES[pt.type] then
    return nil, from .. " / " .. to .. " are underground or loader pieces, which come in pairs "
           .. "with an input and an output end: swap them with place, not upgrade"
  end
  local gf, gt = group_of(pf), group_of(pt)
  if gf == nil or gf ~= gt then
    return nil, to .. " is not a fast-replace of " .. from .. " (fast_replaceable_group "
           .. tostring(gf) .. " vs " .. tostring(gt) .. ")"
  end
  local item = item_of(pt)
  if item == nil then return nil, to .. " has no item to place it" end
  local unlocked = honesty.has_items(c, item, 1)
  if not unlocked then
    local ok, r = pcall(function() return c.force.recipes[item] end)
    unlocked = ok and r ~= nil and r.enabled == true
  end
  if not unlocked then
    return nil, to .. " is not unlocked: " .. item .. " is not researched yet (needs research)"
  end
  local max = args.max
  if max ~= nil and (not num(max) or max < 1 or max ~= math.floor(max)) then
    return nil, "max must be a positive integer"
  end
  return {from = from, to = to, item = item, max = max,
          area = {left_top = {x = args.x1, y = args.y1}, right_bottom = {x = args.x2, y = args.y2}}}
end

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

-- robots = true: upgrade orders for the robots, from remote view (the header).
local function orders(ctx, args, plan)
  local c, slot = ctx.character, ctx.slot
  local surface, why = surfaces.lookup(c.force, args.surface, c)
  if surface == nil then return {error = "bad_args", detail = why} end
  local sight = honesty.sight(c.force, surface)
  local r = {robots = true, from = plan.from, to = plan.to, ordered = 0, already = 0,
             uncharted = 0, surface = surface.name}
  local cap = math.min(plan.max or MAX_ORDERS, MAX_ORDERS)
  for _, e in pairs(surface.find_entities_filtered{area = plan.area, name = plan.from,
                                                   force = c.force}) do
    if e.valid then
      if not sight.position(e.position) then
        r.uncharted = r.uncharted + 1
      elseif try(function() return e.to_be_upgraded() end) then
        r.already = r.already + 1
      elseif r.ordered < cap then
        local q = try(function() return e.quality.name end)
        local spec = {target = q and {name = plan.to, quality = q} or plan.to, force = c.force}
        if ctx.player ~= nil then spec.player = ctx.player end
        if try(function() return e.order_upgrade(spec) end) then  -- audit: G
          r.ordered = r.ordered + 1
        end
      else
        r.capped = true
      end
    end
  end
  if r.ordered > 0 then r.need = {[plan.item] = r.ordered} end
  slot.report = r
  if r.ordered + r.already == 0 then
    r.detail = "no " .. plan.from .. " of yours in a charted part of the area"
    return {status = "blocked", reason = "nothing_to_upgrade"}
  end
  return {status = "finished"}
end

function upgrade.start(ctx, args)
  local plan, why = parse(ctx, args)
  if plan == nil then return {error = "bad_args", detail = why} end
  if args.robots ~= nil and type(args.robots) ~= "boolean" then
    return {error = "bad_args", detail = "robots must be true or false"}
  end
  if args.surface ~= nil and args.robots ~= true then
    return {error = "bad_args", detail = "surface goes with robots = true (upgrade orders)"}
  end
  if args.robots then return orders(ctx, args, plan) end
  local slot, c = ctx.slot, ctx.character
  for k, v in pairs(plan) do slot[k] = v end
  slot.list = {}
  for _, e in pairs(c.surface.find_entities_filtered{area = plan.area, name = plan.from,
                                                      force = c.force}) do
    if e.valid then
      slot.list[#slot.list + 1] = {entity = e, unit_number = e.unit_number,
                                   position = {x = e.position.x, y = e.position.y},
                                   direction = direction_name(e.direction)}
    end
  end
  slot.replaced, slot.skipped, slot.skipped_total = 0, {}, 0
  slot.fails, slot.walked = 0, 0
  return nil -- from the next tick, while the game runs
end

local function open_count(slot)
  local n = 0
  for _, t in ipairs(slot.list) do
    if t.done == nil and t.entity.valid then n = n + 1 end
  end
  return n
end

local function nearest(ctx)
  local slot, pos = ctx.slot, ctx.character.position
  local best, best_d = nil, nil
  for i, t in ipairs(slot.list) do
    if t.done == nil then
      if not t.entity.valid then
        t.done = "gone"
      else
        local d = geom.distance(pos, t.position)
        if best_d == nil or d < best_d then best, best_d = i, d end
      end
    end
  end
  return best
end

local function skip(ctx, i, reason)
  local slot = ctx.slot
  local t = slot.list[i]
  t.done = "skipped"
  slot.skipped_total = slot.skipped_total + 1
  if #slot.skipped < MAX_SKIPPED then
    slot.skipped[#slot.skipped + 1] = {unit_number = t.unit_number, reason = reason}
  end
  slot.fails = slot.fails + 1
  if slot.fails >= MAX_FAILS then
    slot.stopped = "too_many_failures"
    return {status = "blocked", reason = "too_many_failures"}
  end
  return nil
end

local function close_walk(ctx)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w.slot)
  local ok, rep = pcall(walk.report, wctx)
  if ok and rep then slot.walked = slot.walked + (rep.distance_walked or 0) end
  walk.stop(wctx)
  slot.walk = nil
end

local step -- forward

local function do_place(ctx, i)
  local slot = ctx.slot
  local t = slot.list[i]
  local pctx = sub(ctx, {})
  local res = place.start(pctx, {item = slot.item, x = t.position.x, y = t.position.y,
                                 direction = t.direction, through_enemies = true})  -- it stands
  if res == nil then res = place.tick(pctx) end
  if res.error then return skip(ctx, i, res.error) end
  if res.status ~= "finished" then
    if res.reason == "no_item" then
      slot.stopped = "no_item"
      return {status = "blocked", reason = "no_item"}
    end
    return skip(ctx, i, tostring(res.reason))
  end
  t.done = "replaced"
  slot.replaced = slot.replaced + 1
  slot.fails = 0
  return nil
end

step = function(ctx)
  local slot, c = ctx.slot, ctx.character
  if slot.max and slot.replaced >= slot.max then return {status = "finished"} end
  local i = nearest(ctx)
  if i == nil then return {status = "finished"} end
  if not honesty.has_items(c, slot.item, 1) then
    slot.stopped = "no_item"
    return {status = "blocked", reason = "no_item"}
  end
  local t = slot.list[i]
  local ok = honesty.reach_build(c, slot.to, t.position, defines.direction[t.direction])
  if ok then return do_place(ctx, i) end
  if slot.walked_for == i then return skip(ctx, i, "out_of_reach") end
  slot.walked_for = i
  local wslot = {}
  slot.walk = {slot = wslot, index = i}
  local res = walk.start(sub(ctx, wslot), {x = t.position.x, y = t.position.y,
                                           tolerance = WALK_TOLERANCE})
  if res and (res.error or res.status) then
    close_walk(ctx)
    if res.status == "finished" then return step(ctx) end
    return skip(ctx, i, "out_of_reach")
  end
  return nil
end

local function walk_ended(ctx)
  close_walk(ctx)
  return step(ctx)
end

function upgrade.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx)
  end
  return step(ctx)
end

function upgrade.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx)
end

function upgrade.report(ctx)
  local slot = ctx.slot
  if slot.report ~= nil then return slot.report end
  if slot.list == nil then return {} end
  local walked = slot.walked
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk.slot))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local left = open_count(slot)
  local r = {from = slot.from, to = slot.to, replaced = slot.replaced,
             remaining_in_area = left + slot.skipped_total, skipped = slot.skipped,
             walked_tiles = round(walked)}
  if slot.skipped_total > #slot.skipped then r.skipped_total = slot.skipped_total end
  if slot.stopped == "no_item" then
    local want = left
    if slot.max then want = math.min(want, slot.max - slot.replaced) end
    local more = want - honesty.item_count(ctx.character, slot.item)
    if more > 0 then r.needed_items = {[slot.item] = more} end
    r.detail = "out of " .. slot.item
  elseif slot.stopped then
    r.detail = "5 failures in a row: see skipped"
  end
  return r
end

function upgrade.stop(ctx)
  close_walk(ctx)
end

return upgrade
