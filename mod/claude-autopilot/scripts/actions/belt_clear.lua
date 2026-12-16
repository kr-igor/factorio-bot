-- belt_clear {unit_number | x, y, item?, max_belts?}: pick the items off a belt line by hand, as a
-- player holding the pick-up key (F) walks along the belts (honesty.lua's audit list, item 27).
--
-- The line through the belt is followed both ways (belts.lua's walk: belt_neighbours,
-- undergrounds, splitters; not across a side-load), at most max_belts belts (default 50, cap 200).
-- Belts of the character's force within reach (honesty.reach_entity, the game's can_reach_entity)
-- are cleared nearest first: per transport line, every item (or only `item`) goes into the
-- character's main inventory (honesty.take_from_belt: inventory first, then only what went in is
-- removed from the belt). Belts out of reach are not touched: the ones holding the items are
-- counted (out_of_reach_belts) and the nearest is named (next_belt) so the caller can walk there.
--
-- Time: F picks only what lies within the character's item pick-up distance (about a tile), so a
-- player clears a line by walking along it. Each belt holding the items costs the ticks needed to
-- walk one tile at the character's running speed (base 0.15 tiles a tick: 7 ticks a belt, 50
-- belts in about 6 seconds); belts with nothing to take cost nothing. Belts upstream keep moving
-- meanwhile: a belt is read at the tick it is picked.
--
-- Refused before anything changes: no belt there, not your belt, an unknown item, a bad
-- max_belts -> bad_args. No belt of the line within reach while some hold the items -> blocked /
-- out_of_reach (with next_belt). Ends: finished when every belt in reach was picked; blocked /
-- inventory_full when something did not fit (what fitted is kept).
-- Report: {removed = {item = count}, belts_cleared, out_of_reach_belts, next_belt? {x, y,
-- unit_number}, left_on_belts? {item = count} (inventory_full), snapped_from? {x, y} and belt
-- {unit_number, position} (x, y named no belt: the only one of yours within 1.5 tiles was
-- used)}. No belt there and none to snap to: the refusal lists the nearest 3.

local honesty = require("scripts.honesty")
local belts = require("scripts.belts")
local targets = require("scripts.target")
local geom = require("scripts.geom")

local belt_clear = {interrupt_on = {"damaged"}}

belt_clear.DEFAULT_BELTS = 50
belt_clear.MAX_BELTS = 200
local BASE_RUNNING_SPEED = 0.15

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r2(v) return math.floor(v * 100 + 0.5) / 100 end

-- Ticks to walk one tile at the character's running speed.
function belt_clear.ticks_per_belt(c)
  local sp = try(function() return c.character_running_speed end)
  if type(sp) ~= "number" or sp <= 0 then sp = BASE_RUNNING_SPEED end
  return math.max(1, math.ceil(1 / sp))
end

-- Whether belt `e` holds `item` (nil: anything) on any transport line.
local function holds(e, item)
  local li = belts.lane_items(e)
  for _, lane in ipairs({"left", "right"}) do
    for k, n in pairs(li[lane]) do
      if n > 0 and (item == nil or k == item) then return true end
    end
  end
  return false
end

local function find_belt(c, args)
  if args.unit_number ~= nil then
    local e, why = targets.find({character = c}, {unit_number = args.unit_number})
    if e == nil then return nil, why end
    if not belts.valid(e) then return nil, e.name .. " is not a belt" end
    return e
  end
  if not (targets.finite(args.x) and targets.finite(args.y)) then
    return nil, "give unit_number, or x and y of a belt"
  end
  -- on that tile, else the only belt of yours within 1.5 tiles (live run 2026-12-16: 38 calls
  -- refused for a point beside a belt), else the refusal lists the nearest
  return belts.at_point(c.surface, args.x, args.y,
                        function(b) return b.force == c.force end, "belt of yours")
end

function belt_clear.start(ctx, args)
  local c, slot = ctx.character, ctx.slot
  local start, why, snapped_from = find_belt(c, args)
  if start == nil then return {error = "bad_args", detail = why} end
  slot.snapped_from = snapped_from
  if snapped_from then
    slot.belt_unit, slot.belt_pos = start.unit_number, belts.pos_of(start.position)
  end
  if start.force ~= c.force then
    return {error = "bad_args", detail = start.name .. " is not your belt"}
  end
  local item = args.item
  if item ~= nil then
    if type(item) ~= "string" or try(function() return prototypes.item[item] end) == nil then
      return {error = "bad_args", detail = "unknown item " .. tostring(item)}
    end
  end
  local max = args.max_belts or belt_clear.DEFAULT_BELTS
  if type(max) ~= "number" or max < 1 or max ~= math.floor(max) then
    return {error = "bad_args", detail = "max_belts must be a positive integer"}
  end
  max = math.min(max, belt_clear.MAX_BELTS)
  local sight = honesty.sight(c.force, c.surface)
  local w = belts.walk(start, max, function(b) return sight.entity(b) end)
  local queue, far, nearest, nearest_d = {}, 0, nil, nil
  for _, n in ipairs(w.list) do
    local e = n.e
    if e.force == c.force then
      if honesty.reach_entity(c, e) then
        queue[#queue + 1] = e
      elseif holds(e, item) then
        far = far + 1
        local d = geom.distance(c.position, e.position)
        if nearest_d == nil or d < nearest_d then nearest, nearest_d = e, d end
      end
    end
  end
  table.sort(queue, function(a, b)
    local da, db = geom.distance(c.position, a.position), geom.distance(c.position, b.position)
    if da ~= db then return da < db end
    return a.unit_number < b.unit_number
  end)
  slot.item = item
  slot.queue, slot.i = queue, 1
  slot.removed, slot.cleared, slot.far = {}, 0, far
  if nearest then
    slot.next_belt = {x = r2(nearest.position.x), y = r2(nearest.position.y),
                      unit_number = nearest.unit_number}
  end
  slot.per_belt = belt_clear.ticks_per_belt(c)
  local any = false
  for _, e in ipairs(queue) do if holds(e, item) then any = true break end end
  if not any then
    if far > 0 then return {status = "blocked", reason = "out_of_reach"} end
    return {status = "finished"}
  end
  slot.next_at = game.tick + slot.per_belt
end

function belt_clear.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  if game.tick < slot.next_at then return nil end
  while slot.i <= #slot.queue do
    local e = slot.queue[slot.i]
    slot.i = slot.i + 1
    if e.valid and holds(e, slot.item) then
      if not honesty.reach_entity(c, e) then
        slot.far = slot.far + 1
      else
        local left = {}
        local n = try(function() return e.get_max_transport_line_index() end) or 0
        for i = 1, n do
          local line = try(function() return e.get_transport_line(i) end)
          if line then
            local moved, stayed = honesty.take_from_belt(c, line, slot.item)
            for k, v in pairs(moved) do slot.removed[k] = (slot.removed[k] or 0) + v end
            for k, v in pairs(stayed) do left[k] = (left[k] or 0) + v end
          end
        end
        slot.cleared = slot.cleared + 1
        if next(left) ~= nil then
          slot.left = left
          return {status = "blocked", reason = "inventory_full"}
        end
        -- the next belt in reach that holds the items: walked to in per_belt ticks
        while slot.i <= #slot.queue do
          local nx = slot.queue[slot.i]
          if nx.valid and holds(nx, slot.item) then
            slot.next_at = game.tick + slot.per_belt
            return nil
          end
          slot.i = slot.i + 1
        end
        return {status = "finished"}
      end
    end
  end
  return {status = "finished"}
end

function belt_clear.report(ctx)
  local slot = ctx.slot
  local r = {removed = slot.removed or {}, belts_cleared = slot.cleared or 0,
             out_of_reach_belts = slot.far or 0}
  if slot.next_belt and (slot.far or 0) > 0 then r.next_belt = slot.next_belt end
  if slot.left then r.left_on_belts = slot.left end
  if slot.snapped_from then
    r.snapped_from = slot.snapped_from
    r.belt = {unit_number = slot.belt_unit, position = slot.belt_pos}
  end
  return r
end

function belt_clear.stop(_ctx) end

return belt_clear
