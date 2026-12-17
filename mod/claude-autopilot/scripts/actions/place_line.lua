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
-- Pipes go underground (the player's rule, 2026-12-08), unless `underground = false`: the line is
-- covered with pipe-to-ground pairs (plan_pipes below), an entrance facing back along the line
-- (its open side towards `from`) and its exit facing forward, up to span = the prototype's
-- max_underground_distance + 1 tiles apart inclusive (2.1.25: 10 -> 11; measured: a pair 10 apart
-- connects, 11 apart doesn't). Nothing is built on the tiles a pair runs under (anything may be
-- there, water too; only lava / empty space stop an underground pipe, none on nauvis). Plain pipe
-- only where an underground can't work, reported per segment: `remainder` (one tile left),
-- `no_exit_within_reach` (no free tile within span to end a pair), `blocked` (the tile itself is
-- taken: planned as a pipe whose build fails, so the command stops there), and
-- `end_connects_sideways` (something holding fluid stands beside `from` / `to` off the line: an
-- underground's only open side faces along the line). Exits are moved back so the next tile is
-- free when they can be. A pair never runs under an underground pipe already on the line facing
-- along it (it would take the connection, measured). Item check: pipe-to-ground and pipe
-- counted separately. After the last pipe the command waits one tick and reports `connected`
-- (all built pipes in one fluid segment: the game joins segments on its next update).
--
-- Refused with nothing changed:
--   bad_args (error): item missing / unknown / not a belt, pipe, wall or electric pole; from / to
--     not {x, y} numbers; not straight; too long; direction not north/east/south/west, or given
--     for something that is not a belt; underground not a boolean, or given for a non-pipe.
--   blocked / no_item at once (ticks 0): the character holds fewer than the line needs of any item
--     (report.need / have per item). Nothing is placed: craft first. (Refusing up front rather than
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
-- Report: {item, entity, direction? (belts), spacing? (poles), segments? (pipes: [{kind =
-- underground | pipe, from, to, tiles, reason?}]), total, placed = [{name, position,
-- direction, unit_number}], remaining = [{x, y}] (not built, in order), walked (tiles),
-- walks = [{to, distance_walked, status, reason?}], path = {player = n, fallback = n},
-- picked_up?, left_on_ground?, failed? = {position, reason, detail}, need / have ({item = n}),
-- connected? (poles: every pole wired to the one before it; pipes: one fluid segment), ticks}.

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

local underground_of -- forward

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

-- The underground pipe for pipe `pipe_name`: {name, item, span} or nil. span = tiles from an
-- entrance to its exit inclusive = max_underground_distance + 1 (2.1.25: max_underground_distance
-- 10; a pair 10 tiles apart (9 between) connects, 11 apart does not: measured).
underground_of = function(pipe_name)
  if pipe_name ~= "pipe" then return nil end
  local proto = lookup("entity", "pipe-to-ground")
  if proto == nil then return nil end
  local dist = nil
  pcall(function()
    for _, fb in pairs(proto.fluidbox_prototypes) do
      for _, pc in pairs(fb.pipe_connections) do
        if pc.connection_type == "underground" and pc.max_underground_distance then
          dist = pc.max_underground_distance
        end
      end
    end
  end)
  local items = proto.items_to_place_this
  local item = items and items[1] and items[1].name or nil
  if dist == nil or dist < 1 or item == nil then return nil end
  return {name = proto.name, item = item, span = dist + 1}
end

-- The underground plan for a straight pipe line of n tiles (pure, unit-tested):
--   free[i]       tile i can hold a pipe or underground pipe (false: water, a building, ...)
--   span          an entrance and its exit at most span tiles apart, inclusive
--   start_plain   tile 1 must be a plain pipe (something beside it, off the line, takes fluid:
--                 an underground's one open side faces along the line only); end_plain likewise
--   cut[i]        an underground pipe facing along the line already lies on tile i: a pair may
--                 not run under it (it would take the connection, measured 2.1.25)
-- Greedy from the start: at tile i (free) the pair's exit is the farthest free tile j within span
-- (and before any cut), preferring a j whose next tile is free too (so the line can go on); no
-- such j (the last tile, or nothing free within span) -> a plain pipe at i. A tile that is not
-- free where something must stand is planned as a plain pipe: its build fails (cannot_place) and
-- the command stops there, reported. Returns a list of kinds per tile ("pipe", "in", "out", or
-- "under": crossed by a pair, nothing built) and the segments [{kind, first, last, reason?}].
function place_line.plan_pipes(n, free, span, start_plain, end_plain, cut)
  cut = cut or {}
  local kinds, segs = {}, {}
  local function plain(i, reason)
    kinds[i] = "pipe"
    local last = segs[#segs]
    if last and last.kind == "pipe" and last.last == i - 1 and last.reason == reason then
      last.last = i
    else
      segs[#segs + 1] = {kind = "pipe", first = i, last = i, reason = reason}
    end
  end
  local limit = end_plain and n - 1 or n
  local i = 1
  if start_plain and n >= 1 then plain(1, "end_connects_sideways") i = 2 end
  while i <= limit do
    local j_any, j_good = nil, nil
    if free[i] then
      local top = math.min(i + span - 1, limit)
      for k = i + 1, top do
        if cut[k] then top = k - 1 break end
      end
      for j = top, i + 1, -1 do
        if free[j] then
          j_any = j_any or j
          if j == limit or free[j + 1] then j_good = j break end
        end
      end
    end
    local j = j_good or j_any
    if j then
      kinds[i], kinds[j] = "in", "out"
      for k = i + 1, j - 1 do kinds[k] = "under" end
      segs[#segs + 1] = {kind = "underground", first = i, last = j}
      i = j + 1
    else
      local reason = (not free[i] and "blocked") or (i == limit and "remainder") or
                     "no_exit_within_reach"
      plain(i, reason)
      i = i + 1
    end
  end
  if end_plain and n >= 2 then plain(n, "end_connects_sideways") end
  return kinds, segs
end

local MAX_POINTS = 20

-- args -> the plan {item, name, type, direction, positions, spacing, axis, segs, from}; or nil, why.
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
  local north = defines.direction.north
  local pts = {}
  if args.points ~= nil then
    if args.from ~= nil or args.to ~= nil then
      return nil, "give points OR from and to, not both"
    end
    if type(args.points) ~= "table" or #args.points < 2 or #args.points > MAX_POINTS then
      return nil, string.format("points must be a list of 2 to %d positions {x, y}", MAX_POINTS)
    end
    for i = 1, #args.points do
      local raw = point(args.points[i])
      if raw == nil then
        return nil, string.format("points[%d] must be a position {x, y} (numbers)", i)
      end
      local s = honesty.snap(name, raw, north)
      if s == nil then return nil, "unknown entity " .. name end
      pts[i] = s
    end
  else
    local from, to = point(args.from), point(args.to)
    if from == nil or to == nil then
      return nil, "from and to must be positions {x, y} (numbers)"
    end
    local a = honesty.snap(name, from, north)
    local b = honesty.snap(name, to, north)
    if a == nil or b == nil then return nil, "unknown entity " .. name end
    pts = {a, b}
  end
  if args.direction ~= nil then
    if not is_direction(args.direction) then
      return nil, "direction must be north, east, south or west, got " .. tostring(args.direction)
    end
    if etype ~= "transport-belt" then
      return nil, "direction is for belts only (" .. item .. " has none)"
    end
    if #pts > 2 then
      return nil, "direction is only for a straight line (from/to or 2 points); multi-segment "
             .. "paths follow each leg, use end_direction for the last tile"
    end
  end
  if args.end_direction ~= nil then
    if not is_direction(args.end_direction) then
      return nil, "end_direction must be north, east, south or west, got "
             .. tostring(args.end_direction)
    end
    if etype ~= "transport-belt" then
      return nil, "end_direction is for belts only (" .. item .. " has none)"
    end
  end
  if args.underground ~= nil then
    if type(args.underground) ~= "boolean" then
      return nil, "underground must be true or false"
    end
    if etype ~= "pipe" then return nil, "underground is for pipes only" end
  end
  if etype == "pipe" and #pts > 2 then
    return nil, "pipes need one straight line per run so they go underground; give from/to per leg"
  end
  local size = math.max(eproto.tile_width or 1, eproto.tile_height or 1)
  local step, spacing = size, nil
  if etype == "electric-pole" then
    local wire = max_wire_distance(eproto)
    if wire == nil then return nil, "cannot read the wire reach of " .. name end
    spacing = math.max(size, math.floor(wire))
    step = spacing
  end
  local positions, segs = {}, {}
  local seen = step == 1 and #pts > 2 and {} or nil
  local last_seg_dir = "north"
  local total_segs = #pts - 1
  for s = 1, total_segs do
    local a, b = pts[s], pts[s + 1]
    if a.x ~= b.x and a.y ~= b.y then
      if total_segs == 1 then
        return nil, string.format("the line must be straight: from (%s, %s) and to (%s, %s) "
                                  .. "share neither x nor y after snapping to the grid",
                                  a.x, a.y, b.x, b.y)
      end
      return nil, string.format("points[%d] (%s, %s) -> points[%d] (%s, %s) must be straight "
                                .. "(share x or y)", s, a.x, a.y, s + 1, b.x, b.y)
    end
    local dx = (b.x > a.x and 1) or (b.x < a.x and -1) or 0
    local dy = (b.y > a.y and 1) or (b.y < a.y and -1) or 0
    local length = math.abs(b.x - a.x) + math.abs(b.y - a.y)
    if total_segs > 1 and length == 0 then
      return nil, string.format("points[%d] -> points[%d] has zero length", s, s + 1)
    end
    if #positions + length / step + 2 > MAX_POSITIONS then
      return nil, string.format("the line is too long (%s tiles): at most %d %s per command",
                                #positions + length, MAX_POSITIONS, item)
    end
    local seg_dir = (dx > 0 and "east") or (dx < 0 and "west") or (dy > 0 and "south") or
                    (dy < 0 and "north") or "north"
    last_seg_dir = seg_dir
    segs[s] = {from = a, axis = {x = dx, y = dy}, last = length}
    local pdir = etype == "transport-belt" and (args.direction or seg_dir) or nil
    local function push_pos(px, py)
      if seen then
        local key = px .. "," .. py
        if seen[key] then
          return string.format("points crosses itself at (%s, %s)", px, py)
        end
        seen[key] = true
      end
      positions[#positions + 1] = {x = px, y = py, direction = pdir, seg = s}
      return nil
    end
    local k = 0
    while k * step < length do
      local err = push_pos(a.x + dx * k * step, a.y + dy * k * step)
      if err then return nil, err end
      k = k + 1
    end
    if s == total_segs then
      local err = push_pos(b.x, b.y)
      if err then return nil, err end
    end
  end
  local direction = nil
  if etype == "transport-belt" then
    if total_segs == 1 then
      direction = args.direction or last_seg_dir
      if #positions == 1 and args.direction == nil and args.end_direction ~= nil then
        direction = args.end_direction
      end
    end
    if args.end_direction ~= nil then
      positions[#positions]["direction"] = args.end_direction
    end
  end
  local ug = nil
  if etype == "pipe" and args.underground ~= false and
     (segs[1].axis.x ~= 0 or segs[1].axis.y ~= 0) then
    ug = underground_of(name)
  end
  return {item = item, name = name, type = etype, direction = direction, positions = positions,
          spacing = spacing, from = pts[1], axis = segs[1].axis, segs = segs, size = size, ug = ug}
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

local OPPOSITE = {north = "south", south = "north", east = "west", west = "east"}

local function axis_name(ax)
  return (ax.x > 0 and "east") or (ax.x < 0 and "west") or (ax.y > 0 and "south") or "north"
end

-- Something beside tile `pos` (off the line) that holds fluid: an underground pipe's open side
-- can't face it.
-- `beside(q)` (optional, build_plan): something PLANNED (not built yet) holds fluid at q.
local function fluid_beside(c, slot, pos, beside)
  local perp = perpendicular(slot)
  for _, s in ipairs({-1, 1}) do
    local q = {x = pos.x + perp.x * s, y = pos.y + perp.y * s}
    if beside and beside(q) then return true end
    for _, e in pairs(c.surface.find_entities_filtered{
        area = {{q.x - 0.4, q.y - 0.4}, {q.x + 0.4, q.y + 0.4}}}) do
      local ok, fbs = pcall(function() return e.prototype.fluidbox_prototypes end)
      if e.valid and e ~= c and ok and fbs and #fbs > 0 then return true end
    end
  end
  return false
end

-- Turn slot.positions (every tile) into the underground plan: entrances, exits and plain pipes
-- (the tiles a pair runs under drop out), and slot.segments for the report.
local function plan_underground(ctx)
  local slot, c = ctx.slot, ctx.character
  local ug, pos = slot.ug, slot.positions
  local fwd = axis_name(slot.axis)
  local back = OPPOSITE[fwd]
  local free, cut = {}, {}
  for i, p in ipairs(pos) do
    free[i] = honesty.ground_allows(c, ug.name, p, defines.direction[fwd])
    for _, e in pairs(c.surface.find_entities_filtered{
        area = {{p.x - 0.4, p.y - 0.4}, {p.x + 0.4, p.y + 0.4}}, name = ug.name}) do
      if e.direction == defines.direction[fwd] or e.direction == defines.direction[back] then
        cut[i] = true
      end
    end
  end
  local kinds, segs = place_line.plan_pipes(#pos, free, ug.span,
                                            fluid_beside(c, slot, pos[1], ctx.beside),
                                            fluid_beside(c, slot, pos[#pos], ctx.beside), cut)
  local out = {}
  for i, p in ipairs(pos) do
    local k = kinds[i]
    if k == "pipe" then
      out[#out + 1] = {x = p.x, y = p.y}
    elseif k == "in" or k == "out" then
      out[#out + 1] = {x = p.x, y = p.y, item = ug.item, name = ug.name,
                       direction = k == "in" and back or fwd}
    end
  end
  local segments = {}
  for _, sg in ipairs(segs) do
    local a, b = pos[sg.first], pos[sg.last]
    segments[#segments + 1] = {kind = sg.kind, from = {x = a.x, y = a.y}, to = {x = b.x, y = b.y},
                               tiles = sg.last - sg.first + 1, reason = sg.reason}
  end
  slot.positions, slot.segments = out, segments
end

-- What each position needs: {item = count}.
local function needs(slot)
  local need = {}
  for _, p in ipairs(slot.positions) do
    local it = p.item or slot.item
    need[it] = (need[it] or 0) + 1
  end
  return need
end

-- Pipes: are all the pipes built in one fluid system (one fluid segment)? nil when unreadable.
local function pipes_connected(ctx)
  local slot, c = ctx.slot, ctx.character
  if slot.type ~= "pipe" or #slot.placed < 2 then return nil end
  local ok, res = pcall(function()
    local seg = nil
    for _, p in ipairs(slot.placed) do
      local e = c.surface.find_entity(p.name, p.position)
      if e == nil then return false end
      local id = e.get_fluid_segment_id(1)
      if seg == nil then seg = id elseif id ~= seg then return false end
    end
    return true
  end)
  if ok then return res end
  return nil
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
  local d = pos.direction or slot.direction
  local dir = d and defines.direction[d] or nil
  local name = pos.name or slot.name
  local ok = honesty.reach_build(c, name, pos, dir)
  return not ok or honesty.in_the_way(c, name, pos, dir)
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
  local seg = (slot.segs and slot.segs[slot.positions[i].seg or 1]) or {
    from = slot.from, axis = slot.axis, last = along(slot, slot.positions[#slot.positions]),
  }
  local ahead = cand <= 2 and AHEAD or 0
  local t = math.min(along(seg, slot.positions[i]) + ahead, seg.last)
  local base = line_point(seg, t)
  local perp = perpendicular(seg)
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
    -- poles are wired by the build itself; fluid segments are joined on the game's next update,
    -- so pipes are checked one tick after the last one (measured: right after a build the
    -- segment ids are not yet joined)
    if slot.type == "pipe" then
      slot.connected = pipes_connected(ctx)
    else
      slot.connected = poles_connected(ctx)
    end
    return {status = "finished"}
  end
  local pos = slot.positions[i]
  if needs_walk(ctx, pos) then
    if slot.walked_for == i then
      local _, d = honesty.reach_build(ctx.character, pos.name or slot.name, pos, nil)
      return blocked(ctx, "out_of_reach", string.format("(%s, %s) is still %s tiles away after "
                     .. "walking (or the character is on it); build reach is %s", pos.x, pos.y,
                     d and round(d) or "?", ctx.character.build_distance))
    end
    slot.walked_for = i
    return start_walk(ctx, i, 1)
  end
  local pctx = sub(ctx, {})
  local res = place.start(pctx, {item = pos.item or slot.item, x = pos.x, y = pos.y,
                                 direction = pos.direction or slot.direction})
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
  if slot.next > #slot.positions and slot.type ~= "pipe" then
    slot.connected = poles_connected(ctx)
    return {status = "finished"}
  end
  return nil -- the next tick builds the next tile (or, for pipes, checks the connection)
end

function place_line.start(ctx, args)
  local plan, why = parse(args)
  if plan == nil then return {error = "bad_args", detail = why} end
  local slot = ctx.slot
  for k, v in pairs(plan) do slot[k] = v end
  slot.next, slot.placed, slot.walks, slot.walked = 1, {}, {}, 0
  slot.path = {player = 0, fallback = 0}
  if slot.ug then plan_underground(ctx) end
  local need, have, short = needs(slot), {}, {}
  for it, n in pairs(need) do
    have[it] = honesty.item_count(ctx.character, it)
    if have[it] < n then
      short[#short + 1] = string.format("%d more %s (needs %d, you hold %d)", n - have[it], it, n,
                                        have[it])
    end
  end
  slot.need, slot.have = need, have
  if #short > 0 then
    table.sort(short)
    slot.failed = {reason = "no_item", detail = "the line needs " .. table.concat(short, ", ") ..
                   ": craft or fetch them first; nothing was built"}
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
             connected = slot.connected, segments = slot.segments}
  if slot.failed then r.detail = slot.failed.detail end
  return r
end

-- Stops the walking; what was built stays (it is in the report).
function place_line.stop(ctx)
  if ctx.slot.walk then close_walk(ctx, "interrupted", nil) end
end

-- For build_plan (lines laid as part of a plan): the line's tiles before any underground plan,
-- {positions = [{x, y}], type, name, item, direction}; or nil, why (bad_args). Pure.
function place_line.line_tiles(args)
  return parse(args)
end

-- For build_plan: the entities a line is built from, exactly as place_line would build them
-- (underground pipe pairs included): {entries = [{item, name, x, y, direction?}], item, entity,
-- spacing?, segments?}; or nil, why (bad_args). `beside(q)` -> true when something the plan will
-- build holds fluid at q (a line's end beside it stays a plain pipe). Reads the world only.
function place_line.expand(character, args, beside)
  local plan, why = parse(args)
  if plan == nil then return nil, why end
  if plan.ug then plan_underground({character = character, slot = plan, beside = beside}) end
  local out = {}
  for _, p in ipairs(plan.positions) do
    out[#out + 1] = {item = p.item or plan.item, name = p.name or plan.name, x = p.x, y = p.y,
                     direction = p.direction or plan.direction}
  end
  return {entries = out, item = plan.item, entity = plan.name, spacing = plan.spacing,
          segments = plan.segments, type = plan.type}
end

return place_line
