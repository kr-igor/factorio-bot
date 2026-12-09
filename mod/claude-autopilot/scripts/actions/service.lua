-- service {targets, insert?, take?, keep?, on_short?, order?}: fill and / or empty many of your
-- buildings on one walked route, with insert's and take's own steps, one transfer per game tick.
--
-- targets: a list of unit numbers (at most MAX_TARGETS, no repeats), or {area = {x1, y1, x2, y2}
--   (at most MAX_SIDE tiles per side), names?, types?}: the character's force's buildings with an
--   inventory standing in the area, on the character's surface, resolved once at start (in
--   unit-number order). Every target is checked first: bad_args naming the first bad one
--   (targets[i]) and nothing changes: not a building of your force, no inventory, no such
--   inventory for take, or on another surface (a player's hands reach only where the character
--   stands).
-- insert: {item = n | "fill" | {upto = n}}: n moves n into each target (fewer when the character
--   holds fewer); "fill" offers one stack (the item's stack size) and the building keeps what
--   fits; {upto = n} tops up to n of the item in the building (its fuel, input, chest and ammo
--   inventories). Items in name order, one transfer each.
-- take: {items = [item, ...] | "all", inventory?}: take's own rules (default inventory output,
--   else chest, else ammo; one transfer per item, or one for "all").
-- keep: {item = n}: insert never lets the character's own count fall below n.
-- on_short: "skip" (default) or "stop", for out_of_item: the character holds none of an insert
--   item (or only `keep`). stop ends the command (blocked out_of_item when nothing moved, else
--   finished with report.stopped); skip goes on with the other items (and stops when no insert
--   item is left and there is nothing to take).
-- order: "route" (default): stances, nearest first from the character, re-chosen after each
--   stance: the nearest target not yet served is the stance's anchor; the stance point is the
--   anchor's position, or that moved towards another target by at most reach_distance -
--   WALK_TOLERANCE, whichever covers most targets; every target whose box is within that radius
--   of the point joins the stance; "given": the list's order, one stance per target. This is pathing, as build_plan's stances are: it chooses no
--   building and no item.
--
-- Per stance: walk.lua's steps towards the anchor until every target of the stance is within
-- reach (honesty.reach_entity) or the walk ends; then, for each target of the stance, one
-- transfer per game tick through transfer.lua's own insert.start / take.start (their reach
-- check at that tick, the per-item rules, the stack-size cap, blocked / short). A target still
-- out of reach goes back to the pool once (its own stance next time), then is skipped
-- out_of_reach. A stance the walk can't reach (no_path, stuck) skips its targets still out of
-- reach as unreachable. A target gone meanwhile is gone. take filling the character's inventory
-- (take's full) stops the command (blocked inventory_full when nothing moved, else finished with
-- report.stopped). Interrupts: damaged (and the runner's take_back, died, run_ended, cancelled).
--
-- Report: {targets, served, skipped, skipped_by = {reason = n}, moved_in = {item = n},
-- moved_out = {item = n}, per_target = [[unit_number, name, {item = +n | -n}, reason?], ...]
-- (visit order, at most PER_TARGET_CAP; per_target_total), remaining = [unit_number, ...] (not
-- done yet; remaining_total), walked (tiles), stances, transfers, stopped?, detail?, ticks}.
-- A target whose work would move nothing as it stands (every insert an {upto} it already holds,
-- every take finding nothing there) is read from afar, as a player reads the force's own
-- buildings, and not walked to: served with reason nothing_needed.
-- A target is served when it was visited and nothing refused it, skipped when nothing moved and
-- a reason says why. The command is blocked (reason: the first skip reason) when nothing moved
-- at all and some target was skipped.
--
-- Honesty: writes nothing itself (audit item 20): every world write is walk.lua's (item 1) or
-- transfer.lua's insert / take (item 8, through honesty.insert_into / take_from), each with its
-- own checks; the stance grouping only reads (box distances, reach_entity).

local honesty = require("scripts.honesty")
local geom = require("scripts.geom")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")
local transfer = require("scripts.actions.transfer")

local service = {interrupt_on = {"damaged"}}

local MAX_TARGETS = 500     -- a result-size bound (the companion's 12 KB), not a monitoring cap
local MAX_SIDE = 256        -- area: tiles per side
local MAX_ITEMS = 20        -- insert / take / keep entries
local MAX_COUNT = 1000000
local PER_TARGET_CAP = 60
local WALK_TOLERANCE = 3    -- tiles: the walk to a stance's anchor ends within this
local TAKE_INVENTORIES = {output = true, fuel = true, input = true, chest = true, ammo = true,
                          any = true}
local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true}
local UPTO_CLASSES = {fuel = true, input = true, chest = true, ammo = true}

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

local function known_item(name)
  if type(name) ~= "string" or name == "" then return false end
  local ok, p = pcall(function() return prototypes.item[name] end)
  return ok and p ~= nil
end

local function stack_size(name)
  local ok, p = pcall(function() return prototypes.item[name] end)
  if ok and p and p.stack_size then return p.stack_size end
  return 1
end

local function count_int(v, min)
  return targets.finite(v) and v >= min and v == math.floor(v) and v <= MAX_COUNT
end

local function is_list(t)
  if type(t) ~= "table" then return false end
  local n = 0
  for _ in pairs(t) do n = n + 1 end
  return n == #t
end

local function sorted_keys(t)
  local out = {}
  for k in pairs(t) do out[#out + 1] = k end
  table.sort(out)
  return out
end

local function surface_name(s)
  local ok, n = pcall(function() return s.name end)
  return ok and n or "?"
end

---------------------------------------------------------------------------- arguments

local function parse_insert(v)
  if v == nil then return {} end
  if type(v) ~= "table" or (next(v) ~= nil and is_list(v)) then
    return nil, "insert must be {item: count | \"fill\" | {upto: n}}"
  end
  local out, n = {}, 0
  for _, item in ipairs(sorted_keys(v)) do
    n = n + 1
    local spec = v[item]
    local where = "insert." .. tostring(item) .. ": "
    if not known_item(item) then return nil, where .. "not a known item name" end
    if spec == "fill" then
      out[#out + 1] = {item = item, fill = true}
    elseif type(spec) == "table" then
      if not count_int(spec.upto, 1) then
        return nil, where .. "{upto: n} needs n a positive integer"
      end
      for k in pairs(spec) do
        if k ~= "upto" then return nil, where .. "only {upto: n} is allowed, got " .. k end
      end
      out[#out + 1] = {item = item, upto = spec.upto}
    elseif count_int(spec, 1) then
      out[#out + 1] = {item = item, count = spec}
    else
      return nil, where .. "must be a positive integer, \"fill\" or {upto: n}"
    end
  end
  if n > MAX_ITEMS then return nil, "insert: at most " .. MAX_ITEMS .. " items" end
  return out
end

local function parse_take(v)
  if v == nil then return nil end
  if type(v) ~= "table" or (next(v) ~= nil and is_list(v)) then
    return nil, "take must be {items: [item, ...] | \"all\", inventory?}"
  end
  for k in pairs(v) do
    if k ~= "items" and k ~= "inventory" then
      return nil, "take: unknown field " .. tostring(k) .. " (items, inventory)"
    end
  end
  local out = {inventory = v.inventory, items = {}}
  if v.inventory ~= nil and not TAKE_INVENTORIES[v.inventory] then
    return nil, "take.inventory must be output, fuel, input, chest, ammo or any"
  end
  if v.items == "all" then
    out.all = true
  elseif is_list(v.items) and #v.items >= 1 and #v.items <= MAX_ITEMS then
    local seen = {}
    for i, item in ipairs(v.items) do
      if not known_item(item) then
        return nil, "take.items[" .. i .. "]: not a known item name"
      end
      if seen[item] then return nil, "take.items[" .. i .. "]: " .. item .. " is listed twice" end
      seen[item] = true
      out.items[#out.items + 1] = item
    end
  else
    return nil, "take.items must be \"all\" or a list of 1 to " .. MAX_ITEMS .. " item names"
  end
  return out
end

local function parse_keep(v)
  if v == nil then return {} end
  if type(v) ~= "table" or (next(v) ~= nil and is_list(v)) then
    return nil, "keep must be {item: count}"
  end
  local out = {}
  for _, item in ipairs(sorted_keys(v)) do
    if not known_item(item) then return nil, "keep." .. tostring(item) .. ": not a known item" end
    if not count_int(v[item], 0) then
      return nil, "keep." .. item .. ": must be a non-negative integer"
    end
    out[item] = v[item]
  end
  return out
end

-- The entity with unit number u anywhere: the game's lookup, else the force's entities on the
-- character's surface, then on the other surfaces (searched once each, at start only).
local function resolver(c)
  local index = nil
  return function(u)
    local e = targets.by_unit_number(c, u)
    if e ~= nil then return e end
    if index == nil then
      index = {}
      local function add(surface)
        for _, f in pairs(surface.find_entities_filtered{force = c.force}) do
          if f.valid and f.unit_number and index[f.unit_number] == nil then
            index[f.unit_number] = f
          end
        end
      end
      add(c.surface)
      for _, s in pairs(game.surfaces) do
        if s ~= c.surface and surface_name(s) ~= surface_name(c.surface) then add(s) end
      end
    end
    return index[u]
  end
end

local function classes_of(e)
  local have = {}
  for _, inv in ipairs(honesty.entity_inventories(e)) do have[inv.class] = true end
  return have
end

-- Why `e` can't be a target (nil when it can).
local function refusal(c, e, take)
  if NOT_BUILDINGS[e.type] then
    return e.name .. " (type " .. e.type .. ") is not a building you can put items into or "
           .. "take them from"
  end
  if e.force ~= c.force then return e.name .. " is not your building" end
  if surface_name(e.surface) ~= surface_name(c.surface) then
    return "you are on " .. surface_name(c.surface) .. "; that building (" .. e.name ..
           ") is on " .. surface_name(e.surface)
  end
  local have = classes_of(e)
  if next(have) == nil then return e.name .. " has no inventory you can use" end
  if take then
    local which = take.inventory
    if which == nil then
      if honesty.default_take_class(have) == nil then
        return e.name .. " has no output, chest or ammo: give take.inventory (it has " ..
               table.concat(sorted_keys(have), ", ") .. ")"
      end
    elseif which ~= "any" and not have[which] then
      return e.name .. " has no " .. which .. " inventory (it has " ..
             table.concat(sorted_keys(have), ", ") .. ")"
    end
  end
  return nil
end

local function record(e)
  local box = e.bounding_box or e.selection_box
  return {entity = e, unit_number = e.unit_number, name = e.name,
          position = {x = e.position.x, y = e.position.y},
          box = {left_top = {x = box.left_top.x, y = box.left_top.y},
                 right_bottom = {x = box.right_bottom.x, y = box.right_bottom.y}}}
end

local function parse_list(c, list, take)
  if #list == 0 then return nil, "targets: give at least one unit_number" end
  if #list > MAX_TARGETS then
    return nil, string.format("targets: at most %d buildings per call, got %d", MAX_TARGETS,
                              #list)
  end
  local find = resolver(c)
  local seen, out = {}, {}
  for i, u in ipairs(list) do
    local where = string.format("targets[%d]: ", i)
    if not targets.finite(u) or u <= 0 or u ~= math.floor(u) then
      return nil, where .. "must be a positive integer (a unit_number)"
    end
    if seen[u] then return nil, where .. u .. " is listed twice" end
    seen[u] = true
    local e = find(u)
    if e == nil then return nil, where .. "no building with unit_number " .. u end
    local why = refusal(c, e, take)
    if why then return nil, where .. why end
    out[#out + 1] = record(e)
  end
  return out
end

local function name_list(v, what)
  if v == nil then return nil end
  if not is_list(v) or #v == 0 then return nil, what .. " must be a non-empty list of names" end
  for _, n in ipairs(v) do
    if type(n) ~= "string" or n == "" then return nil, what .. " must hold names" end
  end
  return v
end

local function parse_area(c, spec, take)
  for k in pairs(spec) do
    if k ~= "area" and k ~= "names" and k ~= "types" then
      return nil, "targets: unknown field " .. tostring(k) .. " (area, names, types)"
    end
  end
  local a = spec.area
  if type(a) ~= "table" then return nil, "targets.area must be {x1, y1, x2, y2}" end
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    if not targets.finite(a[k]) then return nil, "targets.area." .. k .. " must be a number" end
  end
  if a.x2 <= a.x1 or a.y2 <= a.y1 then
    return nil, "targets.area: x2 must be greater than x1 and y2 greater than y1"
  end
  if a.x2 - a.x1 > MAX_SIDE or a.y2 - a.y1 > MAX_SIDE then
    return nil, "targets.area is at most " .. MAX_SIDE .. " tiles per side"
  end
  local names, why = name_list(spec.names, "targets.names")
  if why then return nil, why end
  local types
  types, why = name_list(spec.types, "targets.types")
  if why then return nil, why end
  local filter = {area = {{a.x1, a.y1}, {a.x2, a.y2}}, force = c.force}
  if names then filter.name = names end
  if types then filter.type = types end
  local found = {}
  for _, e in pairs(c.surface.find_entities_filtered(filter)) do
    if e.valid and e.unit_number and not NOT_BUILDINGS[e.type] and
       #honesty.entity_inventories(e) > 0 then
      found[#found + 1] = e
    end
  end
  table.sort(found, function(p, q) return p.unit_number < q.unit_number end)
  if #found == 0 then
    return nil, "targets: no building of yours with an inventory in that area" ..
                ((names or types) and " (with those names / types)" or "")
  end
  if #found > MAX_TARGETS then
    return nil, string.format("targets: the area holds %d of your buildings with an inventory; "
                              .. "at most %d per call: give a smaller area or names / types",
                              #found, MAX_TARGETS)
  end
  local out = {}
  for i, e in ipairs(found) do
    local bad = refusal(c, e, take)
    if bad then
      return nil, string.format("targets (area) entry %d, unit_number %d: %s", i, e.unit_number,
                                bad)
    end
    out[#out + 1] = record(e)
  end
  return out
end

local function parse(ctx, args)
  local c = ctx.character
  local ins, why = parse_insert(args.insert)
  if ins == nil then return nil, why end
  local take
  take, why = parse_take(args.take)
  if why then return nil, why end
  if #ins == 0 and take == nil then
    return nil, "give insert and / or take: what to move"
  end
  local keep
  keep, why = parse_keep(args.keep)
  if keep == nil then return nil, why end
  local on_short = args.on_short or "skip"
  if on_short ~= "skip" and on_short ~= "stop" then
    return nil, "on_short must be skip or stop"
  end
  local order = args.order or "route"
  if order ~= "route" and order ~= "given" then return nil, "order must be route or given" end
  local t = args.targets
  if type(t) ~= "table" then
    return nil, "targets is required: a list of unit_numbers, or {area: {x1, y1, x2, y2}, "
                .. "names?, types?}"
  end
  local list
  if t.area ~= nil or (next(t) ~= nil and not is_list(t)) then
    list, why = parse_area(c, t, take)
  else
    list, why = parse_list(c, t, take)
  end
  if list == nil then return nil, why end
  local ops = {}
  for _, spec in ipairs(ins) do ops[#ops + 1] = {op = "insert", spec = spec} end
  if take then
    if take.all then
      ops[#ops + 1] = {op = "take"}
    else
      for _, item in ipairs(take.items) do ops[#ops + 1] = {op = "take", item = item} end
    end
  end
  return {list = list, ops = ops, ins = ins, take = take, keep = keep, on_short = on_short,
          order = order}
end

---------------------------------------------------------------------------- state

function service.start(ctx, args)
  local p, why = parse(ctx, args)
  if p == nil then return {error = "bad_args", detail = why} end
  local slot = ctx.slot
  slot.p = p
  for i, t in ipairs(p.list) do
    t.index, t.next_op, t.moved, t.moved_any = i, 1, {}, false
  end
  slot.visits = {}          -- target indexes in visit order (per_target)
  slot.moved_in, slot.moved_out = {}, {}
  slot.walked, slot.stances, slot.transfers = 0, 0, 0
  slot.stance = nil          -- {members = {i, ...}, anchor = i, pos = 1}
  return nil -- from the next tick, while the game runs
end

local function add(map, item, n)
  map[item] = (map[item] or 0) + n
end

local function visit(slot, t)
  if not t.visited then
    t.visited = true
    slot.visits[#slot.visits + 1] = t.index
  end
end

local function skip(slot, t, reason)
  visit(slot, t)
  t.done = true
  if t.reason == nil then t.reason = reason end
end

local function close_walk(ctx)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w)
  local ok, rep = pcall(walk.report, wctx)
  if ok and rep then slot.walked = slot.walked + (rep.distance_walked or 0) end
  walk.stop(wctx)  -- audit: 20
  slot.walk = nil
end

local function in_reach(c, t)
  return t.entity.valid and honesty.reach_entity(c, t.entity)
end

local function available(c, p, item)
  return honesty.item_count(c, item) - (p.keep[item] or 0)
end

local function in_building(e, item)
  local n = 0
  for _, inv in ipairs(honesty.entity_inventories(e)) do
    if UPTO_CLASSES[inv.class] then n = n + inv.inventory.get_item_count(item) end
  end
  return n
end

local function any_moved(slot)
  return next(slot.moved_in) ~= nil or next(slot.moved_out) ~= nil
end

-- How many (of `item`, nil = any) the inventories take would take from hold.
local function take_there(e, item, which)
  local have = classes_of(e)
  if which == nil then which = honesty.default_take_class(have) or "chest" end
  local n = 0
  for _, inv in ipairs(honesty.entity_inventories(e)) do
    if which == "any" or inv.class == which then
      if item then
        n = n + inv.inventory.get_item_count(item)
      else
        for _, it in pairs(inv.inventory.get_contents()) do n = n + it.count end
      end
    end
  end
  return n
end

-- True when what is left to do for t would move nothing as the building stands now: every
-- insert left is an {upto} it already holds, every take finds nothing. Read from afar, as a
-- player reads the force's own buildings (their contents show without opening them); such a
-- target is not walked to.
local function needs_nothing(slot, t)
  local p = slot.p
  for k = t.next_op, #p.ops do
    local op = p.ops[k]
    if op.op == "insert" then
      if not op.spec.upto or op.spec.upto - in_building(t.entity, op.spec.item) > 0 then
        return false
      end
    elseif take_there(t.entity, op.item, p.take.inventory) > 0 then
      return false
    end
  end
  return true
end

-- Pending targets: not done, still there (a target gone meanwhile is marked gone), and with
-- something to move.
local function pending(slot)
  local out = {}
  for i, t in ipairs(slot.p.list) do
    if not t.done then
      if not t.entity.valid then
        skip(slot, t, "gone")
      elseif needs_nothing(slot, t) then
        visit(slot, t)
        t.done = true
        if t.reason == nil then t.reason = "nothing_needed" end
      else
        out[#out + 1] = i
      end
    end
  end
  return out
end

local function first_skip_reason(slot)
  for _, i in ipairs(slot.visits) do
    local t = slot.p.list[i]
    if t.reason and not t.moved_any and t.reason ~= "nothing_needed" then return t.reason end
  end
  return nil
end

local function finish_all(slot)
  if not any_moved(slot) then
    local reason = first_skip_reason(slot)
    if reason then return {status = "blocked", reason = reason} end
  end
  return {status = "finished"}
end

-- End early (stop rules): blocked when nothing moved, else finished with report.stopped.
local function stop_with(slot, reason, detail)
  slot.stopped, slot.detail = reason, detail
  if any_moved(slot) then return {status = "finished"} end
  return {status = "blocked", reason = reason}
end

---------------------------------------------------------------------------- stances

local function new_stance(ctx)
  local slot, c = ctx.slot, ctx.character
  local p = slot.p
  local todo = pending(slot)
  if #todo == 0 then return nil end
  local anchor
  if p.order == "given" then
    anchor = todo[1]
  else
    local pos, best_d = c.position, nil
    for _, i in ipairs(todo) do
      local d = geom.distance(pos, p.list[i].position)
      if best_d == nil or d < best_d then anchor, best_d = i, d end
    end
  end
  local a = p.list[anchor]
  local point, members = {x = a.position.x, y = a.position.y}, {anchor}
  if p.order ~= "given" and not a.retried then
    -- The stance point: the anchor's position moved towards another target by at most
    -- `radius` (so the anchor stays covered), the one covering the most targets (ties: the
    -- candidate listed first, the anchor itself first).
    local radius = c.reach_distance - WALK_TOLERANCE
    local near = {}
    for _, i in ipairs(todo) do
      local t = p.list[i]
      if i ~= anchor and not t.retried and
         honesty.box_distance(a.position, t.box) <= 2 * radius then
        near[#near + 1] = i
      end
    end
    local function covered(q)
      local out = {}
      for _, i in ipairs(near) do
        local t = p.list[i]
        local d = honesty.box_distance(q, t.box)
        if d <= radius then out[#out + 1] = {i = i, d = geom.distance(q, t.position)} end
      end
      return out
    end
    local best = covered(point)
    for _, i in ipairs(near) do
      local tp = p.list[i].position
      local d = geom.distance(a.position, tp)
      local f = d > radius and radius / d or 1
      local q = {x = a.position.x + (tp.x - a.position.x) * f,
                 y = a.position.y + (tp.y - a.position.y) * f}
      local cov = covered(q)
      if #cov > #best then best, point = cov, q end
    end
    table.sort(best, function(x, y)
      if x.d ~= y.d then return x.d < y.d end
      return x.i < y.i
    end)
    for _, n in ipairs(best) do members[#members + 1] = n.i end
  end
  slot.stances = slot.stances + 1
  return {members = members, anchor = anchor, point = point, pos = 1,
          shifted = point.x ~= a.position.x or point.y ~= a.position.y}
end

local function all_in_reach(ctx, stance)
  local c, list = ctx.character, ctx.slot.p.list
  for _, i in ipairs(stance.members) do
    local t = list[i]
    if t.entity.valid and not in_reach(c, t) then return false end
  end
  return true
end

-- After a walk ended without reaching everyone: members out of reach go back to the pool once
-- (their own stance at their own position next time), or are skipped with `reason`. A walk to
-- a shifted stance point that found no path gives its members that second chance too.
local function drop_unreached(ctx, stance, reason)
  local c, slot = ctx.character, ctx.slot
  local keep = {}
  for _, i in ipairs(stance.members) do
    local t = slot.p.list[i]
    if not t.entity.valid then
      skip(slot, t, "gone")
    elseif in_reach(c, t) then
      keep[#keep + 1] = i
    elseif t.retried or (reason == "unreachable" and not stance.shifted) then
      skip(slot, t, reason)
    else
      t.retried = true
    end
  end
  stance.members = keep
end

---------------------------------------------------------------------------- transfers

-- The next transfer of the current stance: performs at most one transfer (true when it did one),
-- or returns a result that ends the command, or nil, false when the stance has nothing left.
local function next_transfer(ctx)
  local slot, c = ctx.slot, ctx.character
  local p, stance = slot.p, slot.stance
  while stance.pos <= #stance.members do
    local t = p.list[stance.members[stance.pos]]
    if t.done then
      stance.pos = stance.pos + 1
    elseif not t.entity.valid then
      skip(slot, t, "gone")
      stance.pos = stance.pos + 1
    elseif t.next_op > #p.ops then
      visit(slot, t)
      t.done = true
      if not t.moved_any and t.reason == nil then t.reason = "nothing_needed" end
      stance.pos = stance.pos + 1
    else
      local op = p.ops[t.next_op]
      local tctx = sub(ctx, {})
      if op.op == "insert" then
        local s = op.spec
        local avail = available(c, p, s.item)
        local count
        if s.fill then
          count = math.min(avail, stack_size(s.item))
        elseif s.upto then
          local need = s.upto - in_building(t.entity, s.item)
          if need > 0 then count = math.min(avail, need) end
        else
          count = math.min(avail, s.count)
        end
        if count == nil then
          t.next_op = t.next_op + 1           -- already holds enough: no transfer
        elseif avail <= 0 then
          if p.on_short == "stop" then
            visit(slot, t)
            if t.reason == nil then t.reason = "out_of_item" end
            return stop_with(slot, "out_of_item", "you hold no " .. s.item ..
                             ((p.keep[s.item] or 0) > 0 and " beyond keep" or "") .. " to insert")
          end
          if t.reason == nil then t.reason = "out_of_item" end
          t.next_op = t.next_op + 1
          -- skip: if no insert item is left and there is nothing to take, stop here
          if p.take == nil then
            local left = false
            for _, spec in ipairs(p.ins) do
              if available(c, p, spec.item) > 0 then left = true end
            end
            if not left then
              visit(slot, t)
              return stop_with(slot, "out_of_item", "you hold none of the insert items" ..
                               (next(p.keep) and " beyond keep" or "") .. " any more")
            end
          end
        else
          local res = transfer.insert.start(tctx, {unit_number = t.unit_number,  -- audit: 20
                                                   item = s.item, count = count})
          return true, res, t, op
        end
      else
        local res = transfer.take.start(tctx, {unit_number = t.unit_number,  -- audit: 20
                                               item = op.item, inventory = p.take.inventory})
        return true, res, t, op
      end
    end
  end
  return nil, false
end

-- The outcome of one transfer for target t; a result when it ends the command.
local function after_transfer(ctx, res, t, op)
  local slot = ctx.slot
  visit(slot, t)
  slot.transfers = slot.transfers + 1
  slot.last_transfer = game.tick
  res = res or {}
  local rep = res.report or {}
  local moved = rep.moved or {}
  for item, n in pairs(moved) do
    if n > 0 then
      t.moved_any = true
      if op.op == "insert" then
        add(slot.moved_in, item, n)
        add(t.moved, item, n)
      else
        add(slot.moved_out, item, n)
        add(t.moved, item, -n)
      end
    end
  end
  if res.error then
    if not t.entity.valid then skip(slot, t, "gone") return nil end
    t.reason = t.reason or "refused"
    t.detail = res.detail
    t.next_op = t.next_op + 1
    return nil
  end
  if res.status == "blocked" and res.reason == "out_of_reach" then
    -- moved nothing: back to the pool once, else skipped
    if t.retried then skip(slot, t, "out_of_reach") else t.retried = true end
    slot.stance.pos = slot.stance.pos + 1
    return nil
  end
  t.next_op = t.next_op + 1
  if op.op == "take" then
    if (res.status == "blocked" and res.reason == "full") or
       (res.status == "finished" and rep.short_reason == "full") then
      if res.status == "blocked" and t.reason == nil then t.reason = "inventory_full" end
      return stop_with(slot, "inventory_full", "your inventory is full")
    end
    return nil  -- no_item (nothing there yet) is not a refusal
  end
  if res.status == "blocked" then
    if res.reason == "no_item" then
      t.reason = t.reason or "out_of_item"
    elseif t.reason == nil then
      t.reason = res.reason
    end
  end
  return nil
end

---------------------------------------------------------------------------- steps

local step -- forward

local function start_walk(ctx)
  local slot, c = ctx.slot, ctx.character
  local stance = slot.stance
  local w = {}
  slot.walk = w
  local res = walk.start(sub(ctx, w), {x = stance.point.x, y = stance.point.y,  -- audit: 20
                                       tolerance = WALK_TOLERANCE})
  if res and (res.error or res.status) then
    close_walk(ctx)
    drop_unreached(ctx, stance, res.status == "finished" and "out_of_reach" or "unreachable")
    return step(ctx)
  end
  return nil
end

-- One tick's work outside a walk: at most one transfer, then stance changes.
step = function(ctx)
  local slot = ctx.slot
  for _ = 1, 4 * #slot.p.list + 8 do
    if slot.stance == nil then
      slot.stance = new_stance(ctx)
      if slot.stance == nil then return finish_all(slot) end
      if not all_in_reach(ctx, slot.stance) then return start_walk(ctx) end
    end
    if slot.last_transfer == game.tick then return nil end -- one transfer per game tick
    local did, res, t, op = next_transfer(ctx)
    if did == true then
      return after_transfer(ctx, res, t, op)
    elseif did ~= nil then
      return did -- a stop rule ended the command
    end
    slot.stance = nil -- this stance is done
  end
  return nil
end

local function walk_ended(ctx, res)
  local slot = ctx.slot
  close_walk(ctx)
  drop_unreached(ctx, slot.stance,
                 res.status == "finished" and "out_of_reach" or "unreachable")
  return step(ctx)
end

function service.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    if all_in_reach(ctx, slot.stance) then
      close_walk(ctx)
      return step(ctx)
    end
    local res = walk.tick(sub(ctx, slot.walk))
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  return step(ctx)
end

function service.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx, res)
end

function service.report(ctx)
  local slot = ctx.slot
  if slot.p == nil then return {} end
  local list = slot.p.list
  local walked = slot.walked
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local served, skipped, skipped_by = 0, 0, {}
  local per_target = {}
  for _, i in ipairs(slot.visits) do
    local t = list[i]
    local failed = t.reason ~= nil and t.reason ~= "nothing_needed"
    if t.moved_any or not failed then
      if t.done or t.moved_any then served = served + 1 end
    else
      skipped = skipped + 1
      skipped_by[t.reason] = (skipped_by[t.reason] or 0) + 1
    end
    if #per_target < PER_TARGET_CAP then
      local e = {t.unit_number, t.name, t.moved}
      if t.reason then e[4] = t.reason end
      per_target[#per_target + 1] = e
    end
  end
  local remaining = {}
  for _, t in ipairs(list) do
    if not t.done and t.entity.valid then
      remaining[#remaining + 1] = t.unit_number
    end
  end
  local r = {targets = #list, served = served, skipped = skipped, skipped_by = skipped_by,
             moved_in = slot.moved_in, moved_out = slot.moved_out, per_target = per_target,
             per_target_total = #slot.visits, remaining = remaining,
             remaining_total = #remaining, walked = round(walked), stances = slot.stances,
             transfers = slot.transfers, stopped = slot.stopped, detail = slot.detail}
  return r
end

function service.stop(ctx)
  close_walk(ctx)
end

return service
