-- mine {unit_number} | {x, y, name}, count?: mine a tree, rock or resource by hand.
--
-- Trees and rocks have no unit_number in 2.x (only entities with an owner do), so they are named
-- by position and name, as scan reports them; the nearest entity of that name within 0.5 tiles
-- of (x, y) is the target. Buildings are not minable in this stage (bad_args).
--
-- Every tick, while the target stays in reach (can_reach_entity, checked before anything is set:
-- out of reach ends `blocked`/`out_of_reach` and changes nothing):
--   * select exactly the target: assign `selected`, else try update_selected_entity at the
--     target's position and at points inside its selection box. update_selected_entity can pick
--     an overlapping neighbour, and mining without the target selected makes no progress
--     (assumption check, item 3); no point selects it -> blocked / cannot_select;
--   * re-assert mining_state {mining = true, position}.
-- The game does the mining at the character's real speed; progress carries over between
-- commands on the same entity.
--
-- Ends: trees/rocks finished when the target itself is gone (interrupted / target_gone if it
-- vanished without anything gained); resources finished when `count` of the product was gained
-- (blocked / depleted if the tile ran out first); blocked / no_progress when mining progress and
-- the inventory haven't changed for 120 ticks (e.g. inventory full, or the game refuses).
-- Report: {gained = {item = count}, target = {name, position}, ticks}.

local geom = require("scripts.geom")

local mine = {interrupt_on = {"damaged"}}

local MINABLE = {tree = true, ["simple-entity"] = true, resource = true}
local NO_PROGRESS_TICKS = 120
-- fractions of the selection box tried after its centre
local OFFSETS = {
  {0.25, 0.25}, {0.75, 0.25}, {0.25, 0.75}, {0.75, 0.75},
  {0.5, 0.1}, {0.5, 0.9}, {0.1, 0.5}, {0.9, 0.5},
  {0.1, 0.1}, {0.9, 0.1}, {0.1, 0.9}, {0.9, 0.9},
}

local function finite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function find_target(ctx, args)
  if args.unit_number ~= nil then
    if args.x ~= nil or args.y ~= nil or args.name ~= nil then
      return nil, "give unit_number, or x, y and name, not both"
    end
    local n = args.unit_number
    if not finite(n) or n <= 0 or n ~= math.floor(n) then
      return nil, "unit_number must be a positive integer"
    end
    local e = game.get_entity_by_unit_number(n)
    if e == nil or not e.valid then return nil, "no entity with unit_number " .. n end
    return e
  end
  if not (finite(args.x) and finite(args.y)) or type(args.name) ~= "string" or args.name == "" then
    return nil, "give unit_number, or x and y (numbers) and name"
  end
  local pos = {x = args.x, y = args.y}
  local best, best_d = nil, nil
  for _, e in pairs(ctx.character.surface.find_entities_filtered{
      position = pos, radius = 0.5, name = args.name}) do
    local d = geom.distance(pos, e.position)
    if best_d == nil or d < best_d then best, best_d = e, d end
  end
  if best == nil then
    return nil, "no " .. args.name .. " within 0.5 tiles of (" .. args.x .. ", " .. args.y .. ")"
  end
  return best
end

local function product_names(target)
  local names = {}
  local mp = target.prototype.mineable_properties
  for _, p in pairs(mp and mp.products or {}) do
    if p.type == nil or p.type == "item" then names[#names + 1] = p.name end
  end
  return names
end

local function counts(c, names)
  local out = {}
  for _, n in ipairs(names) do out[n] = c.get_item_count(n) end
  return out
end

local function gained(ctx)
  local slot, c = ctx.slot, ctx.character
  local out = {}
  if not (c and c.valid) then return slot.last_gained or out end
  for name, before in pairs(slot.before) do
    local d = c.get_item_count(name) - before
    if d > 0 then out[name] = d end
  end
  slot.last_gained = out
  return out
end

local function total(t)
  local n = 0
  for _, v in pairs(t) do n = n + v end
  return n
end

-- Distance from p to the nearest point of box.
local function box_distance(p, box)
  local lt, rb = box.left_top, box.right_bottom
  local dx = math.max(lt.x - p.x, 0, p.x - rb.x)
  local dy = math.max(lt.y - p.y, 0, p.y - rb.y)
  return math.sqrt(dx * dx + dy * dy)
end

-- The game's own reach check; for resource tiles also the (shorter) resource reach.
local function in_reach(c, target)
  if not c.can_reach_entity(target) then return false end
  if target.type == "resource" then
    local box = target.bounding_box or target.selection_box
    return box_distance(c.position, box) <= c.resource_reach_distance
  end
  return true
end

function mine.start(ctx, args)
  local target, why = find_target(ctx, args)
  if target == nil then return {error = "bad_args", detail = why} end
  if not MINABLE[target.type] then
    return {error = "bad_args", detail = "cannot mine " .. target.name .. " (type " .. target.type ..
            "): only trees, rocks and resources"}
  end
  local slot = ctx.slot
  local count = args.count
  if target.type == "resource" then
    if not finite(count) or count < 1 or count ~= math.floor(count) then
      return {error = "bad_args", detail = "count (a positive integer) is required for resources"}
    end
  elseif count ~= nil and count ~= 1 then
    return {error = "bad_args", detail = "count must be 1 (or left out) for trees and rocks"}
  end
  slot.target = target
  slot.resource = target.type == "resource"
  slot.count = count or 1
  slot.target_info = {name = target.name, position = {x = target.position.x, y = target.position.y}}
  local products = product_names(target)
  slot.product = products[1]
  slot.before = counts(ctx.character, products)
  if not in_reach(ctx.character, target) then
    return {status = "blocked", reason = "out_of_reach"}
  end
end

-- Make the character's selection exactly the target; false if no point does.
local function select_target(c, target)
  pcall(function() c.selected = target end)
  if c.selected == target then return true end
  local candidates = {target.position}
  local box = target.selection_box
  if box then
    local lt, rb = box.left_top, box.right_bottom
    local w, h = rb.x - lt.x, rb.y - lt.y
    candidates[#candidates + 1] = {x = lt.x + w / 2, y = lt.y + h / 2}
    for _, f in ipairs(OFFSETS) do
      candidates[#candidates + 1] = {x = lt.x + w * f[1], y = lt.y + h * f[2]}
    end
  end
  for _, p in ipairs(candidates) do
    c.update_selected_entity(p)
    if c.selected == target then return true end
  end
  return false
end

local function progress_of(c)
  local ok, mp = pcall(function() return c.mining_progress end)
  return (ok and mp) or 0
end

function mine.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local target = slot.target
  local got = gained(ctx)
  if slot.resource then
    if (got[slot.product] or 0) >= slot.count then return {status = "finished"} end
    if not target.valid then return {status = "blocked", reason = "depleted"} end
  elseif not target.valid then
    if total(got) > 0 then return {status = "finished"} end
    return {status = "interrupted", reason = "target_gone"}
  end
  if not in_reach(c, target) then return {status = "blocked", reason = "out_of_reach"} end
  if not select_target(c, target) then return {status = "blocked", reason = "cannot_select"} end
  slot.mining = true
  c.mining_state = {mining = true, position = target.position}

  local mp, n = progress_of(c), total(got)
  if slot.last_progress == nil or mp ~= slot.last_progress or n ~= slot.last_total then
    slot.last_progress, slot.last_total, slot.progress_tick = mp, n, game.tick
  elseif game.tick - slot.progress_tick >= NO_PROGRESS_TICKS then
    return {status = "blocked", reason = "no_progress"}
  end
  return nil
end

function mine.report(ctx)
  return {gained = gained(ctx), target = ctx.slot.target_info}
end

function mine.stop(ctx)
  local c = ctx.character
  if c and c.valid and ctx.slot.mining then
    c.mining_state = {mining = false}
  end
end

return mine
