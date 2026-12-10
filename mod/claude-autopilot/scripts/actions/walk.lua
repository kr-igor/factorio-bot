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
-- character walks into something with walking still set, item 2b).
-- Report: {position, distance_walked, ticks}.
--
-- Honesty: walking needs no reach or inventory check; the speed and collisions are the game's own.
-- The walking_state it writes is item 1 of the audit list in scripts/honesty.lua.

local geom = require("scripts.geom")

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

local function request(ctx, start)
  local c, slot = ctx.character, ctx.slot
  local proto = c.prototype
  slot.path_id = c.surface.request_path{
    bounding_box = proto.collision_box,
    collision_mask = proto.collision_mask,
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
    -- The pathfinder refuses a start the character's box overlaps (a cliff edge, a building
    -- placed against it). Once per walk: path from the nearest free spot within 2 tiles; the
    -- character walks to that spot first (real walking; `stuck` if it cannot).
    if not slot.lead_in then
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
