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
-- character walks into something with walking still set, item 2b); blocked goal_uncharted (the
-- goal lies in a chunk that is not generated or, while a player is connected, not charted by the
-- force: no path is requested; the report's `detail` and `nearest_charted` name the last charted point toward
-- the goal, probed every 32 tiles along the straight line, at most 200 probes).
-- A no_path first retries once from the nearest free spot, but only when the character's box
-- really collides at its position (a box query that leaves the character itself out), not on a
-- rounding difference.
-- Belts: the path first avoids transport belts, splitters and undergrounds (walking on a belt
-- carries the character along it and slows it); with no such path it asks again with belts
-- walkable and notes `belts_crossed`. A character wearing belt-immunity equipment walks over them.
-- Report: {position, distance_walked, ticks}.
--
-- Honesty: walking needs no reach or inventory check; the speed and collisions are the game's own.
-- The walking_state it writes is item 1 of the audit list in scripts/honesty.lua.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")

local walk = {interrupt_on = {"damaged"}}

local ADVANCE = 0.5       -- tiles: a waypoint is reached
local STUCK_TICKS = 60
local STUCK_PROGRESS = 0.1
local MIN_TOLERANCE, MAX_TOLERANCE = 0.25, 32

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

local BELT_LAYER = "transport_belt"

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

function walk.start(ctx, args)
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
  slot.avoid_belts = belt_layer_known() and not belt_immune(ctx.character)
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
    return {status = "finished"}
  end
  if slot.path == nil then return nil end -- waiting for the pathfinder

  local target = target_of(slot, pos)
  local d = geom.distance(pos, target)
  if slot.best == nil or d < slot.best - STUCK_PROGRESS then
    slot.best, slot.best_tick = d, game.tick
  elseif game.tick - slot.best_tick >= STUCK_TICKS then
    return {status = "blocked", reason = "stuck"}
  end
  local dir = geom.direction_to(pos, target) or slot.dir or defines.direction.north
  slot.dir = dir
  c.walking_state = {walking = true, direction = dir}  -- audit: 1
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
  if ev.path == nil then
    -- No path around the belts: cross them.
    if slot.avoid_belts then
      slot.avoid_belts = false
      ctx.note("belts_crossed", {})
      request(ctx, slot.lead_in)
      return nil
    end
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
    return {status = "blocked", reason = "no_path"}
  end
  local pts = {}
  if slot.lead_in then pts[1] = {x = slot.lead_in.x, y = slot.lead_in.y} end
  for _, wp in ipairs(ev.path) do
    pts[#pts + 1] = {x = wp.position.x, y = wp.position.y}
  end
  slot.path, slot.wp, slot.best = pts, 1, nil
  ctx.note("path_found", {waypoints = #pts})
  return nil
end

function walk.report(ctx)
  local slot, c = ctx.slot, ctx.character
  local pos = (c and c.valid) and c.position or slot.last_pos
  return {position = {x = round(pos.x), y = round(pos.y)},
          distance_walked = round(slot.walked or 0)}
end

function walk.stop(ctx)
  local c = ctx.character
  if c and c.valid then
    local dir = ctx.slot.dir or defines.direction.north
    c.walking_state = {walking = false, direction = dir}  -- audit: 1
  end
end

return walk
