-- insert_modules_area {x1, y1, x2, y2, module, count?, entity?, recipe?, replace?}: fill the
-- module slots of every machine of the character's force in the area (at most 64 x 64 tiles)
-- with `module` from the main inventory, nearest first (re-chosen after each), walking as
-- needed. `count`: how many of that module each machine should hold (default: all its slots);
-- `entity`: only machines of that name; `recipe`: only machines making it; replace = true: take
-- out lower-tier modules of the same category to make room (they come back to the inventory).
--
-- Checked first, nothing changes on a refusal (bad_args): the area, `module` a module item,
-- count a positive integer, entity / recipe known names.
--
-- Per machine: already holding `count` -> counted in `already`; refused without walking when
-- the game's own check says no (module_not_allowed: the machine or its recipe takes no such
-- module) or the slots are taken by other modules (slots_full; with replace only by modules
-- that are not lower tiers). Out of reach -> walk.lua's steps towards it (item 1), then
-- settings.fill (item 22: its reach check, take_items, the module inventory's insert). Nothing
-- is written here. A machine that still can't be filled is skipped with its reason; the
-- module running out stops it (blocked, no_item) with short_of = {module = n more}.
--
-- Report: {module, filled (machines given modules), used (modules put in), replaced? =
-- {module = n} (taken out, now in the inventory), already, skipped = {reason = n},
-- skipped_at = [{unit_number, reason}] (at most 5), short_of?, machines (matching the
-- filters), walked_tiles}.

local ghosts = require("scripts.ghosts")
local honesty = require("scripts.honesty")
local geom = require("scripts.geom")
local surfaces = require("scripts.surfaces")
local walk = require("scripts.actions.walk")
local settings = require("scripts.actions.settings")
local module_slots = require("scripts.module_slots")

local module_area = {interrupt_on = {"damaged"}}

local MAX_SIDE = 64
local MAX_SKIPPED_AT = 5
local WALK_TOLERANCE = 4

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function round(v) return math.floor(v * 100 + 0.5) / 100 end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

local function num(v) return type(v) == "number" and v == v and math.abs(v) < 1e9 end

local function parse(args)
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    if not num(args[k]) then return nil, k .. " must be a number" end
  end
  if args.x2 <= args.x1 or args.y2 <= args.y1 then
    return nil, "x2 must be greater than x1 and y2 greater than y1 (x1, y1 is the top-left corner)"
  end
  if args.x2 - args.x1 > MAX_SIDE or args.y2 - args.y1 > MAX_SIDE then
    return nil, "the area is at most " .. MAX_SIDE .. " x " .. MAX_SIDE .. " tiles: split it"
  end
  if not module_slots.is_module(args.module) then
    return nil, "module must be a module item, e.g. productivity-module; got " .. tostring(args.module)
  end
  local count = args.count
  if count ~= nil and (not num(count) or count < 1 or count ~= math.floor(count)) then
    return nil, "count must be a positive integer"
  end
  if args.entity ~= nil and (type(args.entity) ~= "string"
                             or get(function() return prototypes.entity[args.entity] end) == nil) then
    return nil, "unknown entity " .. tostring(args.entity)
  end
  if args.recipe ~= nil and (type(args.recipe) ~= "string"
                             or get(function() return prototypes.recipe[args.recipe] end) == nil) then
    return nil, "unknown recipe " .. tostring(args.recipe)
  end
  if args.replace ~= nil and type(args.replace) ~= "boolean" then
    return nil, "replace must be true or false"
  end
  if args.robots ~= nil and type(args.robots) ~= "boolean" then
    return nil, "robots must be true or false"
  end
  local is_robots = args.robots == true
  if args.surface ~= nil and not is_robots then
    return nil, "surface goes with robots = true (module requests)"
  end
  if is_robots and args.replace == true then
    return nil, "replace is not supported with robots = true (robots fill free module slots)"
  end
  return {module = args.module, count = count, entity = args.entity, recipe = args.recipe,
          replace = args.replace == true, robots = is_robots, surface = args.surface,
          area = {left_top = {x = args.x1, y = args.y1}, right_bottom = {x = args.x2, y = args.y2}}}
end

local function recipe_name(e)
  local r = get(function() return e.get_recipe() end)
  return r and r.name or nil
end

-- Without walking: is machine e a candidate (nil), or already done / refused (a reason)?
local function precheck(slot, e, mi)
  local want = math.min(slot.count or #mi, #mi)
  local holds = 0
  for _, it in pairs(get(function() return mi.get_contents() end) or {}) do
    local n = type(it.name) == "string" and it.name or get(function() return it.name.name end)
    if n == slot.module then holds = holds + it.count end
  end
  if holds >= want then return "already", want end
  local free = get(function() return mi.count_empty_stacks() end) or 0
  if free > 0 then
    if not mi.can_insert{name = slot.module} then return "module_not_allowed", want end
    return nil, want
  end
  local r = get(function() return e.get_recipe() end)
  local ok = module_slots.allowed(e.prototype, r and r.prototype or nil, slot.module)
  if not ok then return "module_not_allowed", want end
  if not slot.replace then return "slots_full", want end
  local new = module_slots.info(slot.module)
  for i = 1, #mi do
    local s = mi[i]
    local o = s.valid_for_read and module_slots.info(s.name) or nil
    if o and new and o.category == new.category and o.tier < new.tier then return nil, want end
  end
  return "slots_full", want
end

local function skip(slot, t, reason)
  t.done = "skipped"
  slot.skipped[reason] = (slot.skipped[reason] or 0) + 1
  if #slot.skipped_at < MAX_SKIPPED_AT then
    slot.skipped_at[#slot.skipped_at + 1] = {unit_number = t.unit_number, reason = reason}
  end
end

function module_area.start(ctx, args)
  local plan, why = parse(args)
  if plan == nil then return {error = "bad_args", detail = why} end
  local slot, c = ctx.slot, ctx.character
  for k, v in pairs(plan) do slot[k] = v end
  local surface = c.surface
  if plan.surface ~= nil then
    local s, serr = surfaces.lookup(c.force, plan.surface, c)
    if s == nil then return {error = "bad_args", detail = serr} end
    surface = s
  end
  slot.list, slot.skipped, slot.skipped_at = {}, {}, {}
  slot.filled, slot.used, slot.already, slot.machines, slot.walked = 0, 0, 0, 0, 0
  local found = surface.find_entities_filtered{area = plan.area, force = c.force,
                                               type = module_slots.TYPES, name = plan.entity}
  for _, e in pairs(found) do
    local mi = e.valid and module_slots.inventory(e) or nil
    if mi ~= nil and (plan.recipe == nil or recipe_name(e) == plan.recipe) then
      slot.machines = slot.machines + 1
      local t = {entity = e, unit_number = e.unit_number,
                 position = {x = e.position.x, y = e.position.y}}
      local reason, want = precheck(slot, e, mi)
      t.want = want
      if reason == "already" then
        slot.already = slot.already + 1
      elseif reason ~= nil then
        skip(slot, t, reason)
      else
        slot.list[#slot.list + 1] = t
      end
    end
  end
  if plan.robots then
    local sight = honesty.sight(c.force, surface)
    for _, t in ipairs(slot.list) do
      if not sight.position(t.position) then
        skip(slot, t, "uncharted")
      else
        local req = ghosts.request_modules(ctx, t.entity, {[plan.module] = t.want})
        if req.reason then
          skip(slot, t, req.reason)
        else
          local got = (req.modules or {})[plan.module] or 0
          if got > 0 then
            t.done = "filled"
            slot.filled = slot.filled + 1
            slot.used = slot.used + got
          else
            t.done = "already"
            slot.already = slot.already + 1
          end
        end
      end
    end
    local rep = module_area.report(ctx)
    rep.robots = true
    rep.ticks = 0
    return {status = "finished", report = rep}
  end
  return nil -- from the next tick, while the game runs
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

local function do_fill(ctx, i)
  local slot = ctx.slot
  local t = slot.list[i]
  local r = settings.fill(ctx.character, t.entity, slot.module, t.want, slot.replace)
  if r.moved > 0 then
    t.done = "filled"
    slot.filled = slot.filled + 1
    slot.used = slot.used + r.moved
    for n, k in pairs(r.removed or {}) do
      slot.replaced = slot.replaced or {}
      slot.replaced[n] = (slot.replaced[n] or 0) + k
    end
    if not honesty.has_items(ctx.character, slot.module, 1)
       and module_slots.lacking(t.entity, {[slot.module] = t.want}) ~= nil then
      slot.stopped = "no_item"  -- ran out half way through this machine
      return {status = "blocked", reason = "no_item"}
    end
    return nil
  end
  if r.reason == "already" then
    t.done = "already"
    slot.already = slot.already + 1
    return nil
  end
  if r.reason == "no_item" then
    slot.stopped = "no_item"
    return {status = "blocked", reason = "no_item"}
  end
  skip(slot, t, r.reason)
  return nil
end

step = function(ctx)
  local slot, c = ctx.slot, ctx.character
  local i = nearest(ctx)
  if i == nil then return {status = "finished"} end
  if not honesty.has_items(c, slot.module, 1) then
    slot.stopped = "no_item"
    return {status = "blocked", reason = "no_item"}
  end
  local t = slot.list[i]
  if honesty.reach_entity(c, t.entity) then return do_fill(ctx, i) end
  if slot.walked_for == i then
    skip(slot, t, "out_of_reach")
    return nil
  end
  slot.walked_for = i
  local wslot = {}
  slot.walk = {slot = wslot, index = i}
  local res = walk.start(sub(ctx, wslot), {x = t.position.x, y = t.position.y,
                                           tolerance = WALK_TOLERANCE})
  if res and (res.error or res.status) then
    close_walk(ctx)
    if res.status == "finished" then return step(ctx) end
    skip(slot, t, "out_of_reach")
  end
  return nil
end

local function walk_ended(ctx)
  close_walk(ctx)
  return step(ctx)
end

function module_area.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx)
  end
  return step(ctx)
end

function module_area.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx)
end

function module_area.report(ctx)
  local slot = ctx.slot
  if slot.list == nil then return {} end
  local walked = slot.walked
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk.slot))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local r = {module = slot.module, filled = slot.filled, used = slot.used, replaced = slot.replaced,
             already = slot.already, machines = slot.machines, walked_tiles = round(walked)}
  if next(slot.skipped) ~= nil then
    r.skipped, r.skipped_at = slot.skipped, slot.skipped_at
  end
  if slot.stopped == "no_item" then
    local more = 0
    for _, t in ipairs(slot.list) do
      if (t.done == nil or t.done == "filled") and t.entity.valid then
        local mi = module_slots.inventory(t.entity)
        local holds = mi and (module_slots.contents(mi)[slot.module] or 0) or 0
        more = more + math.max(0, t.want - holds)
      end
    end
    more = more - honesty.item_count(ctx.character, slot.module)
    if more > 0 then r.short_of = {[slot.module] = more} end
    r.detail = "out of " .. slot.module
  end
  return r
end

function module_area.stop(ctx)
  close_walk(ctx)
end

return module_area
