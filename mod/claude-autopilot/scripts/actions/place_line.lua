-- place_line {item, from = {x, y}, to = {x, y}, direction?}: build a straight line of belts, pipes,
-- walls or electric poles from `from` to `to`, walking along it as a player dragging the cursor
-- does.
--
-- The line: `from` and `to` are snapped as place snaps them (honesty.snap); they must share x or y
-- (else bad_args: an L is two commands). Belts, pipes and walls go on every tile from `from` to
-- `to`. Electric poles go every `spacing` tiles, spacing = floor(the pole's max wire distance)
-- (small electric pole, the 2.x "wooden" pole: 7.5 -> 7; medium: 9), so each pole reaches the
-- one before it and the game connects them as it does for a player's build; both ends get a pole
-- (the last gap may be shorter). Belts face along the line (from -> to) unless `direction` is
-- given; direction is refused for the other items. At most MAX_POSITIONS positions.
--
-- Refused with nothing changed:
--   bad_args (error): item missing / unknown / not a belt, pipe, wall or electric pole; from / to
--     not {x, y} numbers; not straight; too long; direction not north/east/south/west, or given
--     for something that is not a belt.
--   blocked / no_item at once (ticks 0): the character holds fewer than the line needs
--     (report.need / have). Nothing is placed: craft first. (Refusing up front rather than
--     building part of the line: Claude can craft the rest first, and a half line is rarely what
--     it wants.)
--
-- Then, from the next tick, one tile at a time in order from `from` to `to`:
--   * if the tile is out of build reach (honesty.reach_build) or the character stands on it
--     (honesty.in_the_way), the character walks: an ordinary walk_to step (actions/walk.lua run as
--     a sub-step: the game's pathfinder, walking_state re-asserted every tick, walking speed; no
--     teleporting) to a stance AHEAD tiles further along the line (at most its end) and
--     SIDE_GAP tiles beside the entity's edge, on the side the character is on (the side of the
--     last walk that worked, so it doesn't cross the line), so it never stands
--     on the line and the next ~AHEAD+10 tiles are in reach. If that walk fails (no_path / stuck:
--     the stance may be in water when the line runs into a lake) the other side is tried, then a
--     stance level with the tile itself on each side; if all four fail, or after a finished walk
--     the tile is still out of reach -> blocked / out_of_reach.
--   * else the tile is built by place.lua itself (place.start, then place.tick in the same tick
--     when place waits for a running tick: the player path's build_from_cursor refuses while
--     paused, and place_line only builds in its ticks, while the game runs). Every honesty check
--     of place runs for every tile. place blocked -> this command blocked with place's reason
--     (cannot_place: water, a tree, a building in the way; no_item; out_of_reach) and detail.
-- Rate: at most one tile per game tick (a player dragging a belt places one per tile the cursor
-- crosses; 60 per second is the fastest the game itself polls the cursor). After a walk ends, the
-- next tile can be built in the same tick.
--
-- Interrupts: damaged (as walk_to), and the runner's take_back / died / run_ended / cancelled /
-- superseded. stop() stops the walking; what was built stays built and is reported.
--
-- Report: {item, entity, direction? (belts), spacing? (poles), total, placed = [{name, position,
-- direction, unit_number}], remaining = [{x, y}] (not built, in order), walked (tiles),
-- walks = [{to, distance_walked, status, reason?}], path = {player = n, fallback = n},
-- picked_up?, left_on_ground?, failed? = {position, reason, detail}, need / have (no_item),
-- connected? (poles: every pole wired to the one before it), ticks}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")
local place = require("scripts.actions.place")

local place_line = {interrupt_on = {"damaged"}}

local MAX_POSITIONS = 200
local AHEAD = 8          -- tiles along the line from the next tile to the walking stance
local SIDE_GAP = 1.5     -- tiles between the entity's edge and the stance
local WALK_TOLERANCE = 1
local CANDIDATES = 4     -- stances tried for one tile (start_walk)

local LINE_TYPES = {["transport-belt"] = true, pipe = true, wall = true, ["electric-pole"] = true}
local DIRECTIONS = {"north", "east", "south", "west"}

local function lookup(kind, name)
  local ok, p = pcall(function() return prototypes[kind][name] end)
  if ok then return p end
  return nil
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function is_direction(d)
  for _, n in ipairs(DIRECTIONS) do
    if n == d then return true end
  end
  return false
end

local function point(p)
  if type(p) ~= "table" then return nil end
  local x, y = p.x, p.y
  if x == nil and y == nil then x, y = p[1], p[2] end
  if targets.finite(x) and targets.finite(y) then return {x = x, y = y} end
  return nil
end

local function max_wire_distance(proto)
  local ok, d = pcall(function() return proto.get_max_wire_distance() end)
  if ok and type(d) == "number" then return d end
  ok, d = pcall(function() return proto.max_wire_distance end)
  if ok and type(d) == "number" then return d end
  return nil
end

-- args -> the plan {item, name, type, direction, positions, spacing, axis}; or nil, why.
local function parse(args)
  local item = args.item
  if type(item) ~= "string" or item == "" then
    return nil, "item (transport-belt, pipe, stone-wall, small-electric-pole, ...) is required"
  end
  local item_proto = lookup("item", item)
  if item_proto == nil then return nil, "unknown item " .. item end
  local result = item_proto.place_result
  if result == nil or not LINE_TYPES[result.type] then
    return nil, item .. " cannot be laid in a line (belts, pipes, walls and electric poles "
           .. "only; use place for one building)"
  end
  local name, etype = result.name, result.type
  local eproto = lookup("entity", name) or result
  local from, to = point(args.from), point(args.to)
  if from == nil or to == nil then
    return nil, "from and to must be positions {x, y} (numbers)"
  end
  if args.direction ~= nil then
    if not is_direction(args.direction) then
      return nil, "direction must be north, east, south or west, got " .. tostring(args.direction)
    end
    if etype ~= "transport-belt" then
      return nil, "direction is for belts only (" .. item .. " has none)"
    end
  end
  local north = defines.direction.north
  local a = honesty.snap(name, from, north)
  local b = honesty.snap(name, to, north)
  if a == nil or b == nil then return nil, "unknown entity " .. name end
  if a.x ~= b.x and a.y ~= b.y then
    return nil, string.format("the line must be straight: from (%s, %s) and to (%s, %s) share "
                              .. "neither x nor y after snapping to the grid (an L is two lines)",
                              a.x, a.y, b.x, b.y)
  end
  local dx = (b.x > a.x and 1) or (b.x < a.x and -1) or 0
  local dy = (b.y > a.y and 1) or (b.y < a.y and -1) or 0
  local length = math.abs(b.x - a.x) + math.abs(b.y - a.y)
  local size = math.max(eproto.tile_width or 1, eproto.tile_height or 1)
  local step, spacing = size, nil
  if etype == "electric-pole" then
    local wire = max_wire_distance(eproto)
    if wire == nil then return nil, "cannot read the wire reach of " .. name end
    spacing = math.max(size, math.floor(wire))
    step = spacing
  end
  if length / step + 2 > MAX_POSITIONS then
    return nil, string.format("the line is too long (%s tiles): at most %d %s per command",
                              length, MAX_POSITIONS, item)
  end
  local positions = {}
  local k = 0
  while k * step < length do
    positions[#positions + 1] = {x = a.x + dx * k * step, y = a.y + dy * k * step}
    k = k + 1
  end
  positions[#positions + 1] = {x = b.x, y = b.y}
  local direction = nil
  if etype == "transport-belt" then
    direction = args.direction
    if direction == nil then
      direction = (dx > 0 and "east") or (dx < 0 and "west") or (dy > 0 and "south") or
                  (dy < 0 and "north") or "north"
    end
  end
  return {item = item, name = name, type = etype, direction = direction, positions = positions,
          spacing = spacing, from = a, axis = {x = dx, y = dy}, size = size}
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

local function along(slot, pos)
  local ax = slot.axis
  return (pos.x - slot.from.x) * ax.x + (pos.y - slot.from.y) * ax.y
end

local function line_point(slot, t)
  local ax = slot.axis
  return {x = slot.from.x + ax.x * t, y = slot.from.y + ax.y * t}
end

-- The perpendicular unit vector (a single-tile line counts as east-west).
local function perpendicular(slot)
  local ax = slot.axis
  if ax.x == 0 and ax.y == 0 then return {x = 0, y = 1} end
  return {x = -ax.y, y = ax.x}
end

local function remaining(slot)
  local out = {}
  for i = slot.next, #slot.positions do
    local p = slot.positions[i]
    out[#out + 1] = {x = p.x, y = p.y}
  end
  return out
end

local function needs_walk(ctx, pos)
  local slot, c = ctx.slot, ctx.character
  local dir = slot.direction and defines.direction[slot.direction] or nil
  local ok = honesty.reach_build(c, slot.name, pos, dir)
  return not ok or honesty.in_the_way(c, slot.name, pos, dir)
end

-- Poles: is every pole wired (copper) to the one before it? nil when it can't be read.
local function poles_connected(ctx)
  local slot, c = ctx.slot, ctx.character
  if slot.type ~= "electric-pole" or #slot.placed < 2 then return nil end
  local ok, res = pcall(function()
    local id = defines.wire_connector_id.pole_copper
    local prev = nil
    for _, p in ipairs(slot.placed) do
      local e = c.surface.find_entity(p.name, p.position)
      if e == nil then return false end
      if prev ~= nil then
        local linked = false
        for _, conn in pairs(e.get_wire_connector(id, false).connections) do
          if conn.target.owner == prev then linked = true break end
        end
        if not linked then return false end
      end
      prev = e
    end
    return true
  end)
  if ok then return res end
  return nil
end

local function blocked(ctx, reason, detail)
  local slot = ctx.slot
  local p = slot.positions[slot.next]
  slot.failed = {position = p and {x = p.x, y = p.y} or nil, reason = reason, detail = detail}
  slot.connected = poles_connected(ctx)
  return {status = "blocked", reason = reason}
end

-- Record the sub-walk's end and clear it (walking stopped).
local function close_walk(ctx, status, reason)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w.slot)
  local dist = 0
  local ok, rep = pcall(walk.report, wctx)
  if ok and rep then dist = rep.distance_walked or 0 end
  walk.stop(wctx)
  slot.walked = slot.walked + dist
  slot.walks[#slot.walks + 1] = {to = w.to, distance_walked = round(dist), status = status,
                                 reason = reason}
  slot.walk = nil
end

local step -- forward

-- Walk towards a stance from which tile `i` can be built. Candidates, tried in order when a walk
-- fails: 1 AHEAD on the character's side, 2 AHEAD on the other, 3 level with the tile on the
-- character's side, 4 level on the other. Returns nil (walking) or a result.
local function start_walk(ctx, i, cand)
  local slot, c = ctx.slot, ctx.character
  local last = along(slot, slot.positions[#slot.positions])
  local ahead = cand <= 2 and AHEAD or 0
  local t = math.min(along(slot, slot.positions[i]) + ahead, last)
  local base = line_point(slot, t)
  local perp = perpendicular(slot)
  local side = slot.side
  if side == nil then
    local off = (c.position.x - base.x) * perp.x + (c.position.y - base.y) * perp.y
    side = off < 0 and -1 or 1
    slot.side = side
  end
  if cand % 2 == 0 then side = -side end
  local gap = slot.size / 2 + SIDE_GAP
  local goal = {x = base.x + perp.x * side * gap, y = base.y + perp.y * side * gap}
  local wslot = {}
  slot.walk = {slot = wslot, to = goal, cand = cand, tile = i, side = side}
  ctx.note("line_walk", {to = goal, tile = i})
  local res = walk.start(sub(ctx, wslot), {x = goal.x, y = goal.y, tolerance = WALK_TOLERANCE})
  if res and res.error then
    close_walk(ctx, "blocked", res.error)
    return blocked(ctx, "internal_error", tostring(res.detail))
  end
  if res and res.status then
    close_walk(ctx, res.status, res.reason)
    if res.status ~= "finished" then
      return blocked(ctx, "out_of_reach", "could not walk near the line: " .. tostring(res.reason))
    end
    return step(ctx)
  end
  return nil
end

-- The sub-walk ended with `res`: on to the next tile, or the other side, or out_of_reach.
local function walk_ended(ctx, res)
  local slot = ctx.slot
  local w = slot.walk
  close_walk(ctx, res.status, res.reason)
  if res.status == "finished" then
    slot.side = w.side -- later stances stay on this side: no crossing the line
    return step(ctx)
  end
  if w.cand < CANDIDATES then return start_walk(ctx, w.tile, w.cand + 1) end
  local p = slot.positions[w.tile]
  return blocked(ctx, "out_of_reach", string.format("could not walk within build reach of "
                 .. "(%s, %s) from either side of the line (last walk: %s)", p.x, p.y,
                 tostring(res.reason)))
end

-- Build the next tile, or start walking to it, or finish.
step = function(ctx)
  local slot = ctx.slot
  local i = slot.next
  if i > #slot.positions then
    slot.connected = poles_connected(ctx)
    return {status = "finished"}
  end
  local pos = slot.positions[i]
  if needs_walk(ctx, pos) then
    if slot.walked_for == i then
      local _, d = honesty.reach_build(ctx.character, slot.name, pos, nil)
      return blocked(ctx, "out_of_reach", string.format("(%s, %s) is still %s tiles away after "
                     .. "walking (or the character is on it); build reach is %s", pos.x, pos.y,
                     d and round(d) or "?", ctx.character.build_distance))
    end
    slot.walked_for = i
    return start_walk(ctx, i, 1)
  end
  local pctx = sub(ctx, {})
  local res = place.start(pctx, {item = slot.item, x = pos.x, y = pos.y,
                                 direction = slot.direction})
  if res and res.error then
    return blocked(ctx, "internal_error", tostring(res.detail))
  end
  if res == nil then res = place.tick(pctx) end
  local rep = pctx.slot.report or {}
  if rep.path then slot.path[rep.path] = (slot.path[rep.path] or 0) + 1 end
  for k, field in pairs({picked_up = "picked_up", left_on_ground = "left_on_ground"}) do
    for name, n in pairs(rep[k] or {}) do
      slot[field] = slot[field] or {}
      slot[field][name] = (slot[field][name] or 0) + n
    end
  end
  if res.status ~= "finished" then
    return blocked(ctx, res.reason, rep.detail)
  end
  local e = rep.entity
  slot.placed[#slot.placed + 1] = {name = e.name, position = e.position, direction = e.direction,
                                   unit_number = e.unit_number}
  slot.next = i + 1
  if slot.next > #slot.positions then
    slot.connected = poles_connected(ctx)
    return {status = "finished"}
  end
  return nil
end

function place_line.start(ctx, args)
  local plan, why = parse(args)
  if plan == nil then return {error = "bad_args", detail = why} end
  local slot = ctx.slot
  for k, v in pairs(plan) do slot[k] = v end
  slot.next, slot.placed, slot.walks, slot.walked = 1, {}, {}, 0
  slot.path = {player = 0, fallback = 0}
  local need = #plan.positions
  local have = honesty.item_count(ctx.character, plan.item)
  if have < need then
    slot.need, slot.have = need, have
    slot.failed = {reason = "no_item", detail = string.format("the line needs %d %s, you hold %d: "
                   .. "craft or fetch %d more first", need, plan.item, have, need - have)}
    return {status = "blocked", reason = "no_item"}
  end
  return nil -- builds from the next tick, while the game runs
end

function place_line.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  return step(ctx)
end

function place_line.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx, res)
end

function place_line.report(ctx)
  local slot = ctx.slot
  if slot.positions == nil then return {} end
  local walked = slot.walked or 0
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk.slot))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local r = {item = slot.item, entity = slot.name, direction = slot.direction,
             spacing = slot.spacing, total = #slot.positions, placed = slot.placed,
             remaining = remaining(slot), walked = round(walked), walks = slot.walks,
             path = slot.path, picked_up = slot.picked_up, left_on_ground = slot.left_on_ground,
             failed = slot.failed, need = slot.need, have = slot.have,
             connected = slot.connected}
  if slot.failed then r.detail = slot.failed.detail end
  return r
end

-- Stops the walking; what was built stays (it is in the report).
function place_line.stop(ctx)
  if ctx.slot.walk then close_walk(ctx, "interrupted", nil) end
end

return place_line
