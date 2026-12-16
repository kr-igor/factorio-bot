-- walk_to {x, y, tolerance=1}: walk the character to a position at walking speed.
--
-- Asks the game's pathfinder for a path with the character's collision box and mask (the request
-- is asynchronous and finishes only while the game runs, so the command is running meanwhile).
-- Then steers to each waypoint in turn with walking_state, one of eight directions, re-asserted
-- every tick (the game drops a walking_state that is not re-asserted, and the mod's value wins
-- over the attached player's keys: assumption check, item 2). A waypoint counts as reached within
-- 0.5 tiles; after the last one it steers to the goal itself.
--
-- Ends: finished within `tolerance` of the goal; blocked no_path (the pathfinder found none);
-- blocked stuck (distance to the current waypoint not reduced by 0.1 tiles in 60 ticks: the
-- character walks into something with walking still set, item 2b; not while the self-defence
-- fires, combat.fighting); blocked goal_uncharted (the
-- goal lies in a chunk that is not generated or, while a player is connected, not charted by the
-- force: no path is requested; the report's `detail` and `nearest_charted` name the last charted point toward
-- the goal, probed every 32 tiles along the straight line, at most 200 probes).
-- A no_path first retries once from the nearest free spot, but only when the character's box
-- really collides at its position (a box query that leaves the character itself out), not on a
-- rounding difference. A no_path report carries `detail`: what is known about the goal (a
-- building or tile there, the nearest free ground) or that the way there is closed.
-- A goal inside something the character collides with (a building's own position: live run
-- 2026-12-16, walk_to a furnace's or drill's position was no_path 9 times in 40 minutes) is
-- moved to the nearest free ground around it, when none lies within the tolerance less
-- GOAL_RING (rings GOAL_RING apart up to the entity's size + GOAL_MARGIN tiles; on a ring the
-- point nearest the character, so the near side): report.goal_adjusted {from, to, because =
-- "<name> stands there"}.
-- Belts: stepping across a belt is fine; walking along one is not (it carries the character and
-- slows it). When the path found runs over belts for more than MAX_ON_BELT tiles in a row, a
-- second path is asked with belts as obstacles; it is taken when it is at most DETOUR_FACTOR x
-- the first's length + DETOUR_EXTRA tiles (note `belts_avoided`), else the first path is walked
-- (note `belts_walked`, with the tiles on belts). A path walked along belts is then moved off
-- them where it can be (live run 2026-12-13: 63 walks rode belts, up to 88 tiles, mostly where
-- belt lines closed the base so no belt-free path existed): each stretch of more than
-- MAX_ON_BELT tiles on belts is shifted sideways, 1 to MAX_SHIFT tiles, onto ground where every
-- probe is off belts and the character's box collides with nothing; the shifted stretch is
-- joined to the path by short crossings (note `belts_shifted` {stretches, on_belt}: the tiles
-- still on belts). A goal on a belt is moved to the nearest free ground within the tolerance, so
-- the walk does not end standing on a belt (note `goal_off_belt`; beyond the tolerance, up to
-- MAX_SHIFT tiles, when no free ground is nearer). A character wearing
-- belt-immunity equipment is not checked.
-- Report: {position, distance_walked, ticks}.
--
-- Enemies (walk_to only: opts.enemies; scripts/danger.lua): the known enemy bases (charted
-- spawners, worms, turrets) are zones the walk keeps out of. A goal in one is refused
-- (blocked goal_in_enemy_zone, report.base); a straight line through one gets a detour of
-- waypoints, each walked as a leg with its own path (report.detour {bases, extra}); a detour
-- longer than danger.plan allows, or none, is refused (blocked enemy_on_route, report.bases and
-- report.waypoints, the detour found if any). Each leg's path from the game is checked too: one
-- that enters a zone gets a waypoint pushed out of it (MAX_SPLITS per walk, then blocked
-- enemy_on_route). opts.through walks anyway. A character with no gun + ammunition and no armour
-- whose route passes near a zone or near uncharted land gets report.warning.
--
-- Honesty: walking needs no reach or inventory check; the speed and collisions are the game's own.
-- The walking_state it writes is item 1 of the audit list in scripts/honesty.lua.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")
local danger = require("scripts.danger")
local combat = require("scripts.combat")

local walk = {interrupt_on = {"damaged"}}

local ADVANCE = 0.5       -- tiles: a waypoint is reached
local STUCK_TICKS = 60
local STUCK_PROGRESS = 0.1
local MIN_TOLERANCE, MAX_TOLERANCE = 0.25, 32
local LEG_TOLERANCE = 3   -- tiles: a detour's waypoint is reached
local MAX_SPLITS = 4      -- paths pushed out of an enemy zone per walk
local WARNING = "you have no gun with ammunition and no armour, and the route passes near "

local function finite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function round(v)
  return math.floor(v * 1000 + 0.5) / 1000
end

local PROBE_STEP, MAX_PROBES, CHUNK = 32, 200, 32

-- "ungenerated", "uncharted" or nil for the chunk holding p. A dedicated server with no player
-- charts nothing at all (honesty.lua, "what the map shows"), so "uncharted" is judged only while
-- a player is connected.
local function chunk_problem(c, p)
  local cx, cy = math.floor(p.x / CHUNK), math.floor(p.y / CHUNK)
  local ok, gen = pcall(function() return c.surface.is_chunk_generated({x = cx, y = cy}) end)
  if ok and gen == false then return "ungenerated" end
  local okp, players = pcall(function() return #game.connected_players end)
  if okp and players > 0 and not honesty.chunk_charted(c.force, c.surface, cx, cy) then
    return "uncharted"
  end
  return nil
end
walk.chunk_problem = chunk_problem

-- The last point of the straight line from the character toward `goal` before its first chunk
-- that is ungenerated or uncharted; nil when there is none.
local function nearest_charted(c, goal)
  local from = c.position
  local d = geom.distance(from, goal)
  local last = nil
  for i = 0, MAX_PROBES do
    local t = math.min(1, i * PROBE_STEP / math.max(d, 1e-9))
    local p = {x = from.x + (goal.x - from.x) * t, y = from.y + (goal.y - from.y) * t}
    if chunk_problem(c, p) then break end
    last = {x = round(p.x), y = round(p.y)}
    if t >= 1 then break end
  end
  return last
end

-- Whether the character's collision box overlaps something at its own position: another entity
-- or a tile that collides with the character's collision layers. (Not entity_prototype_collides,
-- can_place_entity or find_non_colliding_position: measured on 2.1.25, they count the character
-- itself, so they always answer "collides".)
local function start_collides(c)
  local ok, v = pcall(function()
    local proto, pos = c.prototype, c.position
    local b = proto.collision_box
    local area = {{pos.x + b.left_top.x, pos.y + b.left_top.y},
                  {pos.x + b.right_bottom.x, pos.y + b.right_bottom.y}}
    local layers = {}
    for name in pairs(proto.collision_mask.layers) do layers[#layers + 1] = name end
    for _, e in pairs(c.surface.find_entities_filtered{area = area, collision_mask = layers}) do
      if e ~= c then return true end
    end
    return #c.surface.find_tiles_filtered{area = area, collision_mask = layers, limit = 1} > 0
  end)
  return ok and v == true
end

-- The first entity (other than the character) whose collision box covers `p` and that the
-- character collides with; nil when none.
local function occupant(c, p)
  local ok, v = pcall(function()
    local layers = {}
    for name in pairs(c.prototype.collision_mask.layers) do layers[#layers + 1] = name end
    local area = {{p.x - 0.01, p.y - 0.01}, {p.x + 0.01, p.y + 0.01}}
    for _, e in pairs(c.surface.find_entities_filtered{area = area, collision_mask = layers}) do
      if e ~= c then return e end
    end
    return nil
  end)
  if ok then return v end
  return nil
end

-- The tile at `p` the character collides with (water, a wall of the map); nil when none.
local function blocking_tile(c, p)
  local ok, v = pcall(function()
    local layers = {}
    for name in pairs(c.prototype.collision_mask.layers) do layers[#layers + 1] = name end
    local area = {{p.x - 0.01, p.y - 0.01}, {p.x + 0.01, p.y + 0.01}}
    return c.surface.find_tiles_filtered{area = area, collision_mask = layers, limit = 1}[1]
  end)
  if ok then return v end
  return nil
end

local BELT_LAYER = "transport_belt"
local BELT_TYPES = {"transport-belt", "underground-belt", "splitter"}
local MAX_ON_BELT = 3      -- tiles in a row on belts that count as walking along them
local DETOUR_FACTOR = 1.5
local DETOUR_EXTRA = 10    -- tiles
local SAMPLE = 0.5         -- tiles between belt probes along the path
local MAX_SHIFT = 3        -- tiles a stretch along belts may be moved sideways
local SHIFTS = {1, -1, 1.5, -1.5, 2, -2, 2.5, -2.5, 3, -3}

-- The belt collision layer exists in this game version (a mask naming an unknown layer errors).
local function belt_layer_known()
  local ok, v = pcall(function() return prototypes.collision_layer[BELT_LAYER] ~= nil end)
  return ok and v == true
end

-- True when the character wears belt-immunity equipment (belts then do not move it).
local function belt_immune(c)
  local ok, v = pcall(function()
    local grid = c.grid
    if grid == nil then return false end
    for _, eq in pairs(grid.equipment) do
      if eq.type == "belt-immunity-equipment" then return true end
    end
    return false
  end)
  return ok and v == true
end

-- The character's collision mask, with belts as obstacles when the walk avoids them.
local function path_mask(proto, avoid_belts)
  local mask = proto.collision_mask
  if not avoid_belts then return mask end
  local layers = {}
  for name in pairs(mask.layers) do layers[name] = true end
  layers[BELT_LAYER] = true
  local out = {}
  for k, v in pairs(mask) do out[k] = v end
  out.layers = layers
  return out
end

local function on_belt(surface, p)
  local ok, n = pcall(function()
    -- an area query meets the belts' boxes (a radius query measures to their centres)
    return surface.count_entities_filtered{area = {{p.x - 0.2, p.y - 0.2}, {p.x + 0.2, p.y + 0.2}},
                                           type = BELT_TYPES, limit = 1}
  end)
  return ok and n > 0
end

-- The path's length, and its longest stretch (tiles) on belts.
local function measure(surface, from, pts)
  local len, run, best = 0, 0, 0
  local prev = from
  for _, q in ipairs(pts) do
    local dx, dy = q.x - prev.x, q.y - prev.y
    local d = math.sqrt(dx * dx + dy * dy)
    local steps = math.max(1, math.floor(d / SAMPLE))
    for i = 1, steps do
      local t = i / steps
      if on_belt(surface, {x = prev.x + dx * t, y = prev.y + dy * t}) then
        run = run + d / steps
        if run > best then best = run end
      else
        run = 0
      end
    end
    len = len + d
    prev = q
  end
  return len, best
end

-- Whether the character's box at `p` overlaps an entity or tile it collides with (belts never:
-- the character's mask has no belt layer).
local function blocked_at(c, p)
  local ok, v = pcall(function()
    local proto = c.prototype
    local b = proto.collision_box
    local area = {{p.x + b.left_top.x, p.y + b.left_top.y}, {p.x + b.right_bottom.x, p.y + b.right_bottom.y}}
    local layers = {}
    for name in pairs(proto.collision_mask.layers) do layers[#layers + 1] = name end
    for _, e in pairs(c.surface.find_entities_filtered{area = area, collision_mask = layers}) do
      if e ~= c then return true end
    end
    return #c.surface.find_tiles_filtered{area = area, collision_mask = layers, limit = 1} > 0
  end)
  return not ok or v == true
end

-- The path as points SAMPLE apart (from the start), each with whether it is on a belt.
local function samples(surface, from, pts)
  local out = {{x = from.x, y = from.y, on = on_belt(surface, from)}}
  local prev = from
  for _, q in ipairs(pts) do
    local dx, dy = q.x - prev.x, q.y - prev.y
    local steps = math.max(1, math.ceil(math.sqrt(dx * dx + dy * dy) / SAMPLE))
    for i = 1, steps do
      local p = {x = prev.x + dx * i / steps, y = prev.y + dy * i / steps}
      p.on = on_belt(surface, p)
      out[#out + 1] = p
    end
    prev = q
  end
  return out
end

-- The points a..b (inclusive) of `d` moved `off` tiles to the side of the path's local
-- direction, or nil when one of them is on a belt or blocked, or a crossing to them is blocked.
local function shifted(c, d, a, b, off)
  local out = {}
  for k = a, b do
    local p, q = d[math.max(1, k - 1)], d[math.min(#d, k + 1)]
    local ux, uy = q.x - p.x, q.y - p.y
    local n = math.sqrt(ux * ux + uy * uy)
    if n < 1e-9 then return nil end
    local s = {x = d[k].x - uy / n * off, y = d[k].y + ux / n * off}
    if on_belt(c.surface, s) or blocked_at(c, s) then return nil end
    out[#out + 1] = s
  end
  -- the crossings from the path to the shifted stretch and back
  for _, pair in ipairs({{d[math.max(1, a - 1)], out[1]}, {out[#out], d[math.min(#d, b + 1)]}}) do
    local p, q = pair[1], pair[2]
    local dx, dy = q.x - p.x, q.y - p.y
    local steps = math.max(1, math.ceil(math.sqrt(dx * dx + dy * dy) / SAMPLE))
    for i = 1, steps - 1 do
      if blocked_at(c, {x = p.x + dx * i / steps, y = p.y + dy * i / steps}) then return nil end
    end
  end
  return out
end

-- Drop points on a straight line between their neighbours.
local function simplify(pts)
  if #pts <= 2 then return pts end
  local out = {pts[1]}
  for k = 2, #pts - 1 do
    local p, q, r = out[#out], pts[k], pts[k + 1]
    local cross = (q.x - p.x) * (r.y - q.y) - (q.y - p.y) * (r.x - q.x)
    if math.abs(cross) > 1e-6 then out[#out + 1] = q end
  end
  out[#out + 1] = pts[#pts]
  return out
end

-- `pts` with each stretch of more than MAX_ON_BELT tiles on belts moved sideways where it can be;
-- also the stretches moved and the tiles still on belts.
local function off_belts(c, from, pts)
  local d = samples(c.surface, from, pts)
  local out, moved, on_left = {}, 0, 0
  local k = 2
  while k <= #d do
    if d[k].on then
      local b = k
      while b + 1 <= #d and d[b + 1].on do b = b + 1 end
      local tiles = (b - k + 1) * SAMPLE
      local s = nil
      if tiles > MAX_ON_BELT and b < #d then  -- (a goal on a belt stays: the walk ends there)
        for _, off in ipairs(SHIFTS) do
          s = shifted(c, d, k, b, off)
          if s then break end
        end
      end
      if s then
        moved = moved + 1
        for _, p in ipairs(s) do out[#out + 1] = {x = p.x, y = p.y} end
      else
        on_left = on_left + tiles
        for j = k, b do out[#out + 1] = {x = d[j].x, y = d[j].y} end
      end
      k = b + 1
    else
      out[#out + 1] = {x = d[k].x, y = d[k].y}
      k = k + 1
    end
  end
  return simplify(out), moved, on_left
end

-- The direct path walked along belts: moved off them where it can be.
local function walk_belts(ctx, pts, on)
  local moved, left
  pts, moved, left = off_belts(ctx.character, ctx.character.position, pts)
  ctx.note("belts_walked", {tiles = round(on)})
  if moved > 0 then ctx.note("belts_shifted", {stretches = moved, on_belt = round(left)}) end
  return pts
end

-- The nearest point within `tol` of `goal` that is off belts and free, searched on rings
-- 0.5 tiles apart; nil when there is none.
local function stand_off_belt(c, goal, tol)
  for r = 0.5, tol, 0.5 do
    local n = math.max(8, math.floor(2 * math.pi * r / 0.5))
    for i = 0, n - 1 do
      local a = 2 * math.pi * i / n
      local p = {x = goal.x + r * math.cos(a), y = goal.y + r * math.sin(a)}
      if not on_belt(c.surface, p) and not blocked_at(c, p) then return p, r end
    end
  end
  return nil
end

local function pos_of(p) return {x = round(p.x), y = round(p.y)} end

local GOAL_RING = 0.5     -- tiles between the rings searched around an occupied goal
local GOAL_MARGIN = 2     -- tiles past the occupant's box the search goes
local GOAL_MAX = 16       -- tiles: the farthest ring

-- The nearest free point around `goal` (the character's box collides with nothing there; off
-- belts when `belts`), searched on rings GOAL_RING apart up to `max_r`; on each ring the point
-- nearest the character. nil when there is none.
local function nearest_free(c, goal, max_r, belts)
  local from = c.position
  for r = GOAL_RING, max_r, GOAL_RING do
    local n = math.max(8, math.floor(2 * math.pi * r / 0.25))
    local best, best_d = nil, nil
    for i = 0, n - 1 do
      local a = 2 * math.pi * i / n
      local p = {x = goal.x + r * math.cos(a), y = goal.y + r * math.sin(a)}
      if not blocked_at(c, p) and not (belts and on_belt(c.surface, p)) then
        local d = geom.distance(from, p)
        if best_d == nil or d < best_d then best, best_d = p, d end
      end
    end
    if best then return best, r end
  end
  return nil
end

-- How far the occupant's box reaches from `p` (tiles), at most GOAL_MAX - GOAL_MARGIN.
local function reach_of(e, p)
  local ok, v = pcall(function()
    local b = e.bounding_box
    local lt, rb = b.left_top or b[1], b.right_bottom or b[2]
    local x1, y1, x2, y2 = lt.x or lt[1], lt.y or lt[2], rb.x or rb[1], rb.y or rb[2]
    local dx = math.max(math.abs(p.x - x1), math.abs(x2 - p.x))
    local dy = math.max(math.abs(p.y - y1), math.abs(y2 - p.y))
    return math.sqrt(dx * dx + dy * dy)
  end)
  local r = (ok and finite(v)) and v or 3
  return math.min(r, GOAL_MAX - GOAL_MARGIN)
end

-- A goal inside an entity the character collides with, and no free ground within the
-- tolerance: the goal moved to the nearest free ground around it (report.goal_adjusted).
local function adjust_occupied_goal(ctx)
  local c, slot = ctx.character, ctx.slot
  local e = occupant(c, slot.goal)
  if e == nil then return end
  local p, r = nearest_free(c, slot.goal, reach_of(e, slot.goal) + GOAL_MARGIN, slot.belt_check)
  -- (free ground just inside the radius is not enough: live, a stone furnace with free ground 0.99
  -- tiles from its centre was no_path with tolerance 1)
  if p == nil or r <= slot.tolerance - GOAL_RING then return end
  slot.goal_adjusted = {from = pos_of(slot.goal), to = pos_of(p),
                        because = tostring(e.name or "something") .. " stands there"}
  ctx.note("goal_adjusted", slot.goal_adjusted)
  slot.goal = {x = p.x, y = p.y}
end

-- What is known about a goal no path was found to (report.detail of no_path).
local function no_path_detail(ctx)
  local c, slot = ctx.character, ctx.slot
  local g = slot.goal
  local at = "(" .. round(g.x) .. ", " .. round(g.y) .. ")"
  local e = occupant(c, g)
  local tile = e == nil and blocking_tile(c, g) or nil
  local why
  if e ~= nil then
    why = "the goal " .. at .. " is inside " .. tostring(e.name or "something")
  elseif tile ~= nil then
    why = "the goal " .. at .. " is on " .. tostring(tile.name) .. ", which you cannot walk on"
  else
    local problem = chunk_problem(c, g)
    if problem then
      why = "the goal " .. at .. " lies in an " .. problem .. " chunk"
    else
      why = "no way found to " .. at .. " within " .. slot.tolerance ..
            " tiles: it may be closed in by buildings, water or cliffs"
    end
  end
  if e ~= nil or tile ~= nil then
    local p = nearest_free(c, g, GOAL_MAX, false)
    if p then
      why = why .. "; nearest free ground: (" .. round(p.x) .. ", " .. round(p.y) .. ")"
    end
  end
  if slot.lead_in then why = why .. "; your own position is blocked too" end
  return why
end

---------------------------------------------------------------------------- enemies

-- True when the chunk of p or one around it is ungenerated or uncharted (chunk_problem's rules).
local function near_edge(c, p)
  for dy = -1, 1 do
    for dx = -1, 1 do
      if chunk_problem(c, {x = p.x + dx * CHUNK, y = p.y + dy * CHUNK}) then return true end
    end
  end
  return false
end

-- The route's points every PROBE_STEP tiles reach the charted edge.
local function route_near_edge(c, legs)
  local prev = c.position
  for _, q in ipairs(legs) do
    local d = geom.distance(prev, q)
    local n = math.max(1, math.ceil(d / PROBE_STEP))
    for i = 1, n do
      local t = i / n
      if near_edge(c, {x = prev.x + (q.x - prev.x) * t, y = prev.y + (q.y - prev.y) * t}) then
        return true
      end
    end
    prev = q
  end
  return false
end

-- The route to `goal` against the known enemy bases (danger.plan). Returns a blocked result, or
-- nil and {legs (waypoints, the goal last), detour?, warning?}. opts.through: no refusal, no
-- detour (the warning only).
function walk.enemy_plan(ctx, goal, opts)
  local c = ctx.character
  local plan = danger.plan(c.force, c.surface, c.position, goal,
                           function(p) return chunk_problem(c, p) == nil end)
  local info = {legs = {goal}}
  local here = {position = pos_of(c.position), distance_walked = 0}
  if not opts.through then
    if plan.blocked == "goal_in_enemy_zone" then
      here.base = plan.base
      here.detail = "the goal lies within a known enemy base's reach (through_enemies: true " ..
                    "walks anyway, when armed and armoured)"
      return {status = "blocked", reason = plan.blocked, report = here}
    elseif plan.blocked then
      here.bases = plan.bases
      here.waypoints = plan.waypoints
      here.detail = plan.waypoints and
        ("the way around the enemy bases is " .. plan.length .. " tiles, the straight line " ..
         plan.direct .. ": walk_to the waypoints in turn, or through_enemies: true")
        or "no way around the enemy bases found: through_enemies: true walks anyway"
      return {status = "blocked", reason = plan.blocked, report = here}
    end
    info.legs = plan.legs
    info.detour = plan.detour
  end
  if danger.unarmed(c) then
    if plan.near or plan.blocked or plan.detour then
      info.warning = WARNING .. "enemy bases: biters outrun you"
    elseif route_near_edge(c, info.legs) then
      info.warning = WARNING .. "uncharted land, where enemies may be: biters outrun you"
    end
  end
  return nil, info
end

local function request(ctx, start)
  local c, slot = ctx.character, ctx.slot
  local proto = c.prototype
  slot.path_id = c.surface.request_path{
    bounding_box = proto.collision_box,
    collision_mask = path_mask(proto, slot.avoid_belts),
    start = start or c.position,
    goal = slot.goal,
    force = c.force,
    radius = slot.tolerance,
    entity_to_ignore = c,
    can_open_gates = false,
    pathfind_flags = {cache = false},
  }
end

function walk.start(ctx, args, opts)
  local x, y, tol = args.x, args.y, args.tolerance
  if not (finite(x) and finite(y)) then
    return {error = "bad_args", detail = "x and y must be finite numbers"}
  end
  if tol == nil then tol = 1 end
  if not finite(tol) or tol < MIN_TOLERANCE or tol > MAX_TOLERANCE then
    return {error = "bad_args",
            detail = "tolerance must be a number from " .. MIN_TOLERANCE .. " to " .. MAX_TOLERANCE}
  end
  local slot, pos = ctx.slot, ctx.character.position
  slot.goal = {x = x, y = y}
  slot.tolerance = tol
  slot.last_pos = {x = pos.x, y = pos.y}
  slot.walked = 0
  if geom.within(pos, slot.goal, tol) then
    return {status = "finished"}
  end
  local why = chunk_problem(ctx.character, slot.goal)
  if why then
    local near = nearest_charted(ctx.character, slot.goal)
    local detail = "the goal lies in an " .. why .. " chunk"
    if near then
      detail = detail .. "; nearest charted point toward it: (" .. near.x .. ", " .. near.y .. ")"
    end
    local pos = ctx.character.position
    return {status = "blocked", reason = "goal_uncharted",
            report = {position = {x = round(pos.x), y = round(pos.y)}, distance_walked = 0,
                      detail = detail, nearest_charted = near}}
  end
  slot.avoid_belts = false
  slot.belt_check = belt_layer_known() and not belt_immune(ctx.character)
  adjust_occupied_goal(ctx)
  if slot.belt_check and on_belt(ctx.character.surface, slot.goal) then
    -- never end standing on a belt (it carries the character off): the nearest free ground,
    -- within the tolerance if there is any, else up to MAX_SHIFT tiles
    local p, r = stand_off_belt(ctx.character, slot.goal, math.max(tol, MAX_SHIFT))
    if p then
      ctx.note("goal_off_belt", {x = round(p.x), y = round(p.y)})
      slot.goal = {x = p.x, y = p.y}
      slot.tolerance = math.max(MIN_TOLERANCE, math.min(tol - r, 0.5))
    end
  end
  slot.dest, slot.dest_tol = slot.goal, slot.tolerance
  slot.belt_check0 = slot.belt_check
  if opts and opts.enemies then
    local refused, info = walk.enemy_plan(ctx, slot.goal, opts)
    if refused then return refused end
    slot.enemies = not opts.through
    slot.warning = info.warning
    if info.detour then
      slot.detour = info.detour
      ctx.note("enemy_detour", {bases = #info.detour.bases, extra = info.detour.extra})
    end
    if #info.legs > 1 then
      slot.legs = {}
      for i = 1, #info.legs - 1 do slot.legs[i] = info.legs[i] end
      slot.goal, slot.tolerance = slot.legs[1], LEG_TOLERANCE
    end
  end
  request(ctx)
end

-- The next leg: the next waypoint, or the goal.
local function aim_at(ctx, goal, tol)
  local slot = ctx.slot
  slot.goal, slot.tolerance = goal, tol
  slot.path, slot.path_id, slot.best, slot.lead_in = nil, nil, nil, nil
  slot.belt_check, slot.avoid_belts, slot.direct = slot.belt_check0, false, nil
end

local function next_leg(ctx)
  local slot = ctx.slot
  table.remove(slot.legs, 1)
  if #slot.legs > 0 then
    aim_at(ctx, slot.legs[1], LEG_TOLERANCE)
  else
    aim_at(ctx, slot.dest, slot.dest_tol)
  end
  request(ctx)
end

local function target_of(slot, pos)
  local path = slot.path
  while slot.wp <= #path and geom.within(pos, path[slot.wp], ADVANCE) do
    slot.wp = slot.wp + 1
    slot.best = nil
  end
  return path[slot.wp] or slot.goal
end

function walk.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local pos = c.position
  slot.walked = slot.walked + geom.distance(slot.last_pos, pos)
  slot.last_pos = {x = pos.x, y = pos.y}
  if geom.within(pos, slot.goal, slot.tolerance) then
    if slot.legs and #slot.legs > 0 then
      next_leg(ctx)
      return nil
    end
    return {status = "finished"}
  end
  if slot.path == nil then return nil end -- waiting for the pathfinder

  local target = target_of(slot, pos)
  local d = geom.distance(pos, target)
  if slot.best == nil or d < slot.best - STUCK_PROGRESS or combat.fighting() then
    -- (biters in the way while the gun answers them: not stuck, the walk goes on once they die)
    slot.best, slot.best_tick = d, game.tick
  elseif game.tick - slot.best_tick >= STUCK_TICKS then
    return {status = "blocked", reason = "stuck"}
  end
  local dir = geom.direction_to(pos, target) or slot.dir or defines.direction.north
  slot.dir = dir
  c.walking_state = {walking = true, direction = dir}  -- audit: 1
  return nil
end

-- The path found for this leg: walked, unless it enters an enemy zone (walk_to): then a
-- waypoint pushed out of the zone becomes the next leg (blocked after MAX_SPLITS).
local function accept(ctx, pts)
  local slot = ctx.slot
  if slot.enemies then
    local c = ctx.character
    local z, deep = danger.first_hit(danger.zones_for(c.force, c.surface, slot.goal), c.position,
                                     pts)
    if z then
      slot.splits = (slot.splits or 0) + 1
      if slot.splits > MAX_SPLITS then
        slot.bases = {danger.row(z, c.position, deep)}
        slot.detail = "the paths the game finds go through a known enemy base " ..
                      "(through_enemies: true walks anyway)"
        return {status = "blocked", reason = "enemy_on_route"}
      end
      local w = danger.push_out(z, deep)
      slot.legs = slot.legs or {}
      table.insert(slot.legs, 1, w)
      slot.detour = slot.detour or {bases = {}, extra = 0}
      if #slot.detour.bases < danger.MAX_LISTED then
        slot.detour.bases[#slot.detour.bases + 1] = danger.row(z)
      end
      ctx.note("enemy_detour", {waypoint = w})
      aim_at(ctx, w, LEG_TOLERANCE)
      request(ctx)
      return nil
    end
  end
  slot.path, slot.wp, slot.best = pts, 1, nil
  ctx.note("path_found", {waypoints = #pts})
  return nil
end

function walk.on_event(ctx, name, ev)
  local slot = ctx.slot
  if name ~= "path" or ev.id ~= slot.path_id then return nil end
  slot.path_id = nil
  if ev.try_again_later then
    request(ctx)
    return nil
  end
  if ev.path == nil and slot.avoid_belts and slot.direct then
    -- No way off the belts: walk the first path, moved off them where it can be.
    local pts = walk_belts(ctx, slot.direct.pts, slot.direct.on_belt)
    slot.direct, slot.avoid_belts = nil, false
    return accept(ctx, pts)
  end
  if ev.path == nil then
    -- The pathfinder refuses a start the character's box overlaps (a cliff edge, a building
    -- placed against it). Only when the box really collides here, and once per walk: path from
    -- the nearest free spot within 2 tiles; the character walks to that spot first (real
    -- walking; `stuck` if it cannot).
    if not slot.lead_in and start_collides(ctx.character) then
      local c = ctx.character
      local free = c.surface.find_non_colliding_position(c.name, c.position, 2, 0.1)
      if free and not geom.within(free, c.position, 0.05) then
        slot.lead_in = {x = free.x, y = free.y}
        ctx.note("start_blocked", {free = slot.lead_in})
        request(ctx, slot.lead_in)
        return nil
      end
    end
    slot.detail = no_path_detail(ctx)
    return {status = "blocked", reason = "no_path"}
  end
  local pts = {}
  if slot.lead_in then pts[1] = {x = slot.lead_in.x, y = slot.lead_in.y} end
  for _, wp in ipairs(ev.path) do
    pts[#pts + 1] = {x = wp.position.x, y = wp.position.y}
  end
  if slot.belt_check then
    local c = ctx.character
    local len, on = measure(c.surface, c.position, pts)
    if not slot.avoid_belts then
      if on > MAX_ON_BELT then
        slot.direct = {pts = pts, len = len, on_belt = on}
        slot.avoid_belts = true
        request(ctx, slot.lead_in)
        return nil
      end
    else
      local direct = slot.direct
      slot.direct, slot.avoid_belts = nil, false
      if len <= direct.len * DETOUR_FACTOR + DETOUR_EXTRA then
        ctx.note("belts_avoided", {on_belt = round(direct.on_belt), extra = round(len - direct.len)})
      else
        pts = walk_belts(ctx, direct.pts, direct.on_belt)
      end
    end
    slot.belt_check = false
  end
  return accept(ctx, pts)
end

function walk.report(ctx)
  local slot, c = ctx.slot, ctx.character
  local pos = (c and c.valid) and c.position or slot.last_pos
  return {position = {x = round(pos.x), y = round(pos.y)},
          distance_walked = round(slot.walked or 0), detour = slot.detour,
          warning = slot.warning, bases = slot.bases, detail = slot.detail,
          goal_adjusted = slot.goal_adjusted}
end

function walk.stop(ctx)
  local c = ctx.character
  if c and c.valid then
    local dir = ctx.slot.dir or defines.direction.north
    c.walking_state = {walking = false, direction = dir}  -- audit: 1
  end
end

return walk
