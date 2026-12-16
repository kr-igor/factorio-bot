-- ride {x, y, tolerance? | station, vehicle?}: travel by vehicle, as a player does.
--
--   to (x, y): a car or tank. The vehicle (`vehicle`, a unit_number; else the nearest of the
--     force's cars / tanks within SEARCH tiles with fuel and no driver) is walked to with walk.lua's
--     steps until it is within the character's enter_vehicle_distance (of its box), boarded, and
--     driven: the game's pathfinder finds a path with a box CLEAR tiles wider than the vehicle's
--     on each side (then with the vehicle's own box when that finds none), and the character
--     steers along it with riding_state every tick (accelerate / brake, left / straight / right:
--     the keys a player holds), slowing for turns and to stop. Parked within PARK tiles of the
--     goal (FAR_PARK when no path gets that near, e.g. a goal inside a walled base), the
--     character gets out (the vehicle stays there) and walks the rest (walk.lua).
--     Stuck (no speed while accelerating for STUCK_TICKS): back up for BACKUP_TICKS, then on;
--     after MAX_BACKUPS (or no progress for PROGRESS_TICKS) the character gets out: blocked stuck.
--   station (a train stop's name): a train. The carriage (`vehicle`, else the nearest standing
--     carriage of the force's trains within SEARCH tiles whose locomotives have fuel and whose
--     train has a path to a stop of that name, asked of the game's train pathfinder first) is
--     walked to and boarded; the train gets a temporary stop at that station before its current
--     record, with the wait condition passenger_not_present, and is switched to automatic: the
--     clicks of a player who boards a train and picks a station on the map. The train drives by
--     the game's own rules; at the station the character gets out: an automatic train then goes on
--     with its own schedule (the game removes a temporary stop when the train leaves it), a train
--     that was in manual mode is set back to manual and stays. A train busy with its schedule is
--     taken (as a player can): report.resumes names the stop it goes on to.
--
-- Ends: finished (report: position, vehicle "car 12", driven / travelled tiles, walked, parked
-- {x, y}, station); blocked no_vehicle (none within SEARCH tiles: detail names what is there),
-- no_fuel, occupied (someone else drives it), no_path (none for the vehicle or the train),
-- unknown_station, stuck (the car), stalled (the train stood still for STALL_TICKS on its way:
-- no_path, no fuel, a signal), timeout, cannot_exit, goal_uncharted; and walk.lua's ends while
-- walking. A train left by an interruption gets back its schedule (the temporary stop removed,
-- its record and manual mode as before).
--
-- walk_to's `car` mode (ride.walk_to, registered as walk_to): a walk of at least AUTO_MIN tiles,
-- with a fuelled free car within AUTO_NEAR tiles of the character, rides it instead (note
-- `via_car`); when the car finds no path, or gets stuck, the character gets out and walks
-- (note `car_failed`). walk_to {car = false} always walks. Enemies as walk.lua's walk_to: the
-- route is planned first (walk.enemy_plan: refused, or a detour's waypoints driven as legs, each
-- reached within CAR_LEG tiles without stopping); a car path that enters an enemy zone gets a
-- waypoint pushed out of it, at most MAX_SPLITS times, then the character gets out and walks
-- (car_failed enemy_on_route), and every walk on the way keeps the same rules.
--
-- Honesty: entering and leaving are the enter key's moves (`set_driver(character)` only within
-- enter_vehicle_distance of the vehicle's box; `driving = false` puts the character beside it
-- where the game finds room), the car moves only by the game's physics from riding_state (its
-- fuel, speed, collisions), a train only by its schedule. honesty.lua's audit list, item 28.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")
local danger = require("scripts.danger")

local ride = {interrupt_on = {"damaged"}}

local SEARCH = 32           -- tiles: vehicles looked for around the character
local AUTO_MIN = 100        -- walk_to: tiles from which a car is worth it
local AUTO_NEAR = 24        -- walk_to: the car must be this close
local PARK = 4              -- tiles from the goal the car stops within
local FAR_PARK = 16         -- ... when it cannot get that near
local CLEAR = 0.6           -- tiles of room the car's path keeps on each side
local STUCK_TICKS = 40
local STUCK_SPEED = 0.01    -- tiles per tick
local BACKUP_TICKS = 50
local MAX_BACKUPS = 4
local PROGRESS_TICKS = 900
local DRIVE_TIMEOUT = 36000 -- 10 game minutes
local TRAIN_TIMEOUT = 36000
local STALL_TICKS = 1800
local EXIT_TRIES = 60
local STOPPED = 0.002       -- tiles per tick: a car standing still
local LOOK = 12             -- tiles: the farthest point aimed at
local CHORD = 0.5           -- tiles the line to it may pass from the path
local VMAX = 0.5            -- tiles per tick the steering allows on a straight
local VTURN = 0.12          -- ... in a sharp turn
local DECEL = 0.006         -- tiles per tick per tick assumed for braking
local CAR_LEG = 8           -- tiles: a detour's waypoint is passed
local MAX_SPLITS = 4        -- car paths pushed out of an enemy zone per trip
local TRAIN_TYPES = {"locomotive", "cargo-wagon", "fluid-wagon", "artillery-wagon"}

local not_boarded -- forward

local function round(v) return math.floor(v * 100 + 0.5) / 100 end
local function pos_of(p) return {x = round(p.x), y = round(p.y)} end

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note,
          force = ctx.force}
end

local function label(v) return v.name .. " " .. tostring(v.unit_number) end

-- How far (to the vehicle's box) the character is from `v`, and how far it may be to get in.
local function enter_gap(c, v)
  local d = honesty.box_distance(c.position, v.bounding_box)
  local reach = get(function() return c.prototype.enter_vehicle_distance end) or 3
  return d, reach
end

-- True when the vehicle's burner has fuel (burning now or in its fuel inventory).
local function fuelled(v)
  return get(function()
    local b = v.burner
    if b == nil then return true end  -- not a burner (an electric vehicle of a mod)
    if (b.remaining_burning_fuel or 0) > 0 then return true end
    local inv = b.inventory
    return inv ~= nil and not inv.is_empty()
  end) == true
end

local function train_fuelled(t)
  local any = false
  for _, list in pairs({t.locomotives.front_movers, t.locomotives.back_movers}) do
    for _, l in pairs(list) do
      any = true
      if not fuelled(l) then return false end
    end
  end
  return any
end

---------------------------------------------------------------------------- finding the vehicle

local function find_vehicle(ctx, args, types, radius)
  local c = ctx.character
  if args.vehicle ~= nil then
    local n = args.vehicle
    if not targets.finite(n) or n <= 0 or n ~= math.floor(n) then
      return nil, {error = "bad_args", detail = "vehicle must be a unit_number"}
    end
    local v = targets.by_unit_number(c, n)
    if v == nil then
      return nil, {error = "bad_args", detail = "no vehicle with unit_number " .. n .. " near you"}
    end
    local ok = false
    for _, t in ipairs(types) do if v.type == t then ok = true end end
    if not ok then
      return nil, {error = "bad_args", detail = v.name .. " is not a " .. table.concat(types, " / ")}
    end
    if v.force ~= c.force or v.surface ~= c.surface then
      return nil, {error = "bad_args", detail = v.name .. " is not yours or not on your surface"}
    end
    return {v}
  end
  local found = c.surface.find_entities_filtered{position = c.position, radius = radius,
                                                 type = types, force = c.force}
  table.sort(found, function(a, b)
    return geom.distance(a.position, c.position) < geom.distance(b.position, c.position)
  end)
  return found
end

local function blocked(slot, reason, detail)
  slot.detail = detail
  return {status = "blocked", reason = reason}
end

---------------------------------------------------------------------------- walking (sub-steps)

local function start_walk(ctx, goal, tol, purpose)
  local slot = ctx.slot
  local ws = {}
  slot.walk = {slot = ws, purpose = purpose}
  local res = walk.start(sub(ctx, ws), {x = goal.x, y = goal.y, tolerance = tol}, slot.walk_opts)
  if res and res.error then
    slot.walk = nil
    return blocked(slot, "bad_args", res.detail)
  end
  return res
end

local function close_walk(ctx)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w.slot)
  local rep = get(function() return walk.report(wctx) end)
  pcall(walk.stop, wctx)
  slot.walked = (slot.walked or 0) + ((rep and rep.distance_walked) or 0)
  if rep and rep.detail then slot.detail = rep.detail end
  if rep and rep.nearest_charted then slot.nearest_charted = rep.nearest_charted end
  for _, k in ipairs({"detour", "warning", "bases", "waypoints", "base", "goal_adjusted"}) do
    if rep and rep[k] ~= nil then slot[k] = rep[k] end
  end
  slot.walk = nil
end

---------------------------------------------------------------------------- boarding, leaving

local function board(ctx, v)
  local c, slot = ctx.character, ctx.slot
  local d, reach = enter_gap(c, v)
  if d > reach + 0.01 then
    return blocked(slot, "out_of_reach", string.format("%s is %s tiles away; you get in from %s",
                   label(v), round(d), reach))
  end
  local driver = get(function() return v.get_driver() end)
  if driver ~= nil and driver ~= c then
    return blocked(slot, "occupied", label(v) .. " has a driver")
  end
  v.set_driver(c)  -- audit: 28
  if c.vehicle ~= v then
    return blocked(slot, "cannot_enter", "the game did not let you into " .. label(v))
  end
  slot.boarded = true
  ctx.note("boarded", {vehicle = label(v)})
  return nil
end

-- Get out (the enter key): true when the character is out.
local function leave(ctx)
  local c = ctx.character
  if c == nil or not c.valid or c.vehicle == nil then return true end
  c.driving = false  -- audit: 28
  return c.vehicle == nil
end

---------------------------------------------------------------------------- the car

local function orientation_to(from, to)
  local dx, dy = to.x - from.x, to.y - from.y
  -- 0 = north, 0.25 = east (clockwise), as LuaEntity.orientation
  local a
  if dx == 0 and dy == 0 then return nil end
  if dy == 0 then
    a = dx > 0 and 0.25 or 0.75
  else
    a = math.atan(dx / -dy) / (2 * math.pi)  -- -0.25..0.25 around north (or south)
    if -dy < 0 then a = a + 0.5 end
  end
  return a % 1
end

-- True when every path point from a to b-1 lies within CHORD tiles of the segment p -> path[b].
local function chord_ok(p, path, a, b)
  local q = path[b]
  local dx, dy = q.x - p.x, q.y - p.y
  local len2 = dx * dx + dy * dy
  if len2 < 1e-9 then return true end
  for k = a, b - 1 do
    local r = path[k]
    local t = math.max(0, math.min(1, ((r.x - p.x) * dx + (r.y - p.y) * dy) / len2))
    local ex, ey = p.x + dx * t - r.x, p.y + dy * t - r.y
    if ex * ex + ey * ey > CHORD * CHORD then return false end
  end
  return true
end

local function wrap(d)
  d = d % 1
  if d > 0.5 then d = d - 1 end
  return d
end

local function car_box(v, small)
  local b = v.prototype.collision_box
  local h = math.max(-b.left_top.x, -b.left_top.y, b.right_bottom.x, b.right_bottom.y)
  if not small then h = h + CLEAR end
  return {{-h, -h}, {h, h}}
end

-- The car's path requests, tried in turn until one finds a path: with room on each side, with the
-- car's own box, then (a goal the car cannot get near, e.g. inside a walled base) ending up to
-- FAR_PARK tiles away (the character walks the rest).
local TRIES = {{small = false}, {small = true}, {small = true, far = true}}

local function request_car_path(ctx, try)
  local slot, v = ctx.slot, ctx.slot.vehicle
  slot.try = try
  local t = TRIES[try]
  local leg = slot.legs and slot.legs[1]
  slot.path_id = v.surface.request_path{
    bounding_box = car_box(v, t.small),
    collision_mask = v.prototype.collision_mask,
    start = v.position,
    goal = leg or slot.goal,
    force = v.force,
    radius = leg and CAR_LEG or (t.far and FAR_PARK or slot.park),
    entity_to_ignore = v,
    can_open_gates = false,
    pathfind_flags = {cache = false, prefer_straight_paths = true},
  }
end

local function set_riding(c, acc, dir)
  local A, D = defines.riding.acceleration, defines.riding.direction
  c.riding_state = {acceleration = A[acc], direction = D[dir]}  -- audit: 28
end

-- The car could not get there: out, then (walk_to) walk, or blocked.
local function car_failed(ctx, reason, detail)
  local slot = ctx.slot
  slot.phase = "leave"
  slot.after_leave = {reason = reason, detail = detail}
  return nil
end

-- One tick of steering along slot.path.
local function drive_tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local v = slot.vehicle
  if not (v and v.valid) or c.vehicle ~= v then return car_failed(ctx, "stuck", "out of the car") end
  local pos, speed = v.position, v.speed
  slot.driven = slot.driven + geom.distance(slot.last, pos)
  slot.last = {x = pos.x, y = pos.y}
  local path, goal = slot.path, slot.path[#slot.path]
  local left = geom.distance(pos, goal)
  local t = game.tick
  if slot.best == nil or left < slot.best - 2 then slot.best, slot.best_tick = left, t end
  if t - slot.best_tick > PROGRESS_TICKS or t - slot.drive_start > DRIVE_TIMEOUT then
    return car_failed(ctx, "stuck", "no progress toward the goal")
  end
  if not fuelled(v) then return car_failed(ctx, "no_fuel", label(v) .. " ran out of fuel") end
  -- a detour's waypoint passed: on to the next leg without stopping
  if slot.legs and #slot.legs > 0 and (geom.within(pos, slot.legs[1], CAR_LEG) or left <= 1.5) then
    table.remove(slot.legs, 1)
    set_riding(c, "nothing", "straight")
    slot.phase = "path"
    request_car_path(ctx, 1)
    return nil
  end

  if left <= 1.5 or (geom.within(pos, slot.goal, slot.park) and slot.wp >= #path) then
    if math.abs(speed) < STOPPED then
      slot.phase = "leave"
      return nil
    end
    set_riding(c, "braking", "straight")
    return nil
  end

  -- backing up after being stuck
  if slot.backup_until then
    if t < slot.backup_until then
      set_riding(c, "reversing", slot.backup_dir)
      return nil
    end
    slot.backup_until = nil
  end

  -- where the car is on the path: the nearest point near the last one (after backing up it may
  -- be behind)
  local near, nd = slot.wp, nil
  for k = math.max(1, slot.wp - 8), math.min(#path, slot.wp + 8) do
    local d = geom.distance(pos, path[k])
    if nd == nil or d < nd then near, nd = k, d end
  end
  slot.wp = near
  -- the point to aim at: the farthest one up to LOOK tiles ahead that the straight line to it
  -- passes within CHORD tiles of every path point before it (no corner cut)
  local aim_i = math.min(near + 1, #path)
  for j = aim_i + 1, #path do
    if not geom.within(pos, path[j], LOOK) then break end
    if not chord_ok(pos, path, near + 1, j) then break end
    aim_i = j
  end
  local aim = path[aim_i]
  local want = orientation_to(pos, aim) or v.orientation
  local err = wrap(want - v.orientation)
  local dir = "straight"
  if err > 0.008 then dir = "right" elseif err < -0.008 then dir = "left" end
  -- speed: slow for the turn now, for the corner at the aim point, and to stop at the end
  local e = math.abs(err)
  local vmax = VMAX
  if e > 0.1 then vmax = VTURN elseif e > 0.04 then vmax = (VMAX + VTURN) / 2 end
  local corner = VMAX
  if aim_i < #path then
    local after = path[math.min(#path, aim_i + 4)]
    local turn = math.abs(wrap((orientation_to(aim, after) or want) - want))
    if turn > 0.1 then corner = VTURN elseif turn > 0.04 then corner = (VMAX + VTURN) / 2 end
  end
  local da = geom.distance(pos, aim)
  local stop = math.sqrt(2 * DECEL * math.max(0, left - 1))
  local before = math.sqrt(corner * corner + 2 * DECEL * math.max(0, da - 1))
  local target = math.min(vmax, before, math.max(0.05, stop))
  local acc = "nothing"
  if speed > target + 0.02 then acc = "braking" elseif speed < target then acc = "accelerating" end

  -- stuck: no speed while pushing on
  if acc == "accelerating" and math.abs(speed) < STUCK_SPEED then
    slot.slow_since = slot.slow_since or t
    if t - slot.slow_since >= STUCK_TICKS then
      slot.slow_since = nil
      slot.backups = slot.backups + 1
      if slot.backups > MAX_BACKUPS then
        return car_failed(ctx, "stuck", "the car is stuck (backed up " .. MAX_BACKUPS .. " times)")
      end
      ctx.note("car_backing_up", {position = pos_of(pos)})
      slot.backup_until = t + BACKUP_TICKS
      slot.backup_dir = dir == "left" and "right" or (dir == "right" and "left" or "straight")
      set_riding(c, "reversing", slot.backup_dir)
      return nil
    end
  else
    slot.slow_since = nil
  end
  set_riding(c, acc, dir)
  return nil
end

---------------------------------------------------------------------------- the train

local function stops_named(c, name)
  return game.train_manager.get_train_stops{station_name = name, surface = c.surface,
                                            force = c.force}
end

local function train_path(t, stops)
  local r = get(function() return game.train_manager.request_train_path{train = t, goals = stops} end)
  return r ~= nil and r.found_path == true, r and r.total_length
end

local function find_record(sched, name)
  local recs = sched.get_records()
  for i = #recs, 1, -1 do
    if recs[i].temporary and recs[i].station == name then return i end
  end
  return nil
end

-- Undo the schedule change: the temporary stop out (if still there), manual mode and the
-- record it was heading for as before.
local function restore_train(ctx)
  local slot = ctx.slot
  local tr = slot.train
  if tr == nil or tr.restored then return end
  tr.restored = true
  local v = slot.vehicle
  local t = v and v.valid and v.train
  if t == nil then return end
  local sched = t.get_schedule()
  local i = find_record(sched, slot.station)
  if i then sched.remove_record{schedule_index = i}  -- audit: 28
  end
  if tr.manual then
    t.manual_mode = true  -- audit: 28
  elseif tr.current and tr.current <= #sched.get_records() then
    sched.go_to_station(tr.current)  -- audit: 28
  end
end

local function send_train(ctx)
  local slot = ctx.slot
  local t = slot.vehicle.train
  local sched = t.get_schedule()
  local n = #sched.get_records()
  local manual = t.manual_mode
  local current = n > 0 and sched.current or nil
  local at = (not manual and current) or (n + 1)
  sched.add_record{station = slot.station, temporary = true,  -- audit: 28
                   wait_conditions = {{type = "passenger_not_present", compare_type = "and"}},
                   index = {schedule_index = at}}
  sched.go_to_station(at)  -- audit: 28
  t.manual_mode = false  -- audit: 28
  slot.train = {manual = manual, current = current,
                resumes = (not manual and current) and get(function()
                  return sched.get_records()[current + 1].station end) or nil}
  slot.travel_start = game.tick
  slot.last = {x = slot.vehicle.position.x, y = slot.vehicle.position.y}
  slot.still_since = nil
  ctx.note("train_sent", {station = slot.station})
end

local function train_tick(ctx)
  local slot, c = ctx.slot, ctx.character
  local v = slot.vehicle
  if not (v and v.valid) or c.vehicle ~= v then
    restore_train(ctx)
    return blocked(slot, "stalled", "you are no longer on the train")
  end
  local t = v.train
  local pos = v.position
  slot.travelled = slot.travelled + geom.distance(slot.last, pos)
  slot.last = {x = pos.x, y = pos.y}
  local S = defines.train_state
  local st = t.station
  if t.state == S.wait_station and st and st.backer_name == slot.station then
    if slot.train.manual then
      local sched = t.get_schedule()
      local i = find_record(sched, slot.station)
      if i then sched.remove_record{schedule_index = i}  -- audit: 28
      end
      t.manual_mode = true  -- audit: 28
    end
    slot.train.restored = true
    slot.arrived = true
    slot.phase = "leave"
    return nil
  end
  local tick = game.tick
  if math.abs(t.speed) < 0.001 then
    slot.still_since = slot.still_since or tick
    if tick - slot.still_since >= STALL_TICKS or t.state == S.no_path and
       tick - slot.still_since >= 120 then
      slot.phase = "leave"
      slot.after_leave = {reason = "stalled", detail = "the train stood still (state " ..
                          tostring(t.state) .. ")"}
      restore_train(ctx)
      return nil
    end
  else
    slot.still_since = nil
  end
  if tick - slot.travel_start > TRAIN_TIMEOUT then
    slot.phase = "leave"
    slot.after_leave = {reason = "timeout", detail = "the train did not arrive in time"}
    restore_train(ctx)
  end
  return nil
end

---------------------------------------------------------------------------- start

local function start_common(ctx, args)
  local slot = ctx.slot
  slot.walked, slot.driven, slot.travelled, slot.backups = 0, 0, 0, 0
end

-- The car for walk_to: nearest fuelled free car / tank within AUTO_NEAR; nil when none.
local function auto_car(c)
  local found = c.surface.find_entities_filtered{position = c.position, radius = AUTO_NEAR,
                                                 type = "car", force = c.force}
  table.sort(found, function(a, b)
    return geom.distance(a.position, c.position) < geom.distance(b.position, c.position)
  end)
  for _, v in ipairs(found) do
    if get(function() return v.get_driver() end) == nil and fuelled(v) then return v end
  end
  return nil
end

local function go_to_vehicle(ctx)
  local slot, c = ctx.slot, ctx.character
  local v = slot.vehicle
  local d, reach = enter_gap(c, v)
  if d <= reach then
    slot.phase = "board"
    return nil
  end
  slot.phase = "approach"
  local res = start_walk(ctx, v.position, reach, "vehicle")
  if res and res.status then
    close_walk(ctx)
    if res.status ~= "finished" then
      return not_boarded(ctx, res.reason, slot.detail or ("could not walk to " .. label(v)))
    end
    slot.phase = "board"
  end
  return nil
end

local function start_car(ctx, args, v)
  local slot = ctx.slot
  slot.mode, slot.vehicle = "car", v
  slot.park = math.max(slot.tolerance, PARK)
  return go_to_vehicle(ctx)
end

function ride.start(ctx, args)
  local c, slot = ctx.character, ctx.slot
  start_common(ctx, args)
  if c.vehicle ~= nil and math.abs(get(function() return c.vehicle.speed end) or 0) < STOPPED then
    leave(ctx)  -- left in a vehicle: out first, as a player would
  end
  if c.vehicle ~= nil then
    return {error = "bad_args", detail = "you are in a moving vehicle: wait a moment"}
  end
  if args.station ~= nil then
    if type(args.station) ~= "string" or args.station == "" or #args.station > 200 then
      return {error = "bad_args", detail = "station must be a train stop's name"}
    end
    if args.x ~= nil or args.y ~= nil then
      return {error = "bad_args", detail = "give station or x, y, not both"}
    end
    slot.mode, slot.station = "train", args.station
    local stops = stops_named(c, args.station)
    if #stops == 0 then
      return blocked(slot, "unknown_station", "no train stop of yours is named " .. args.station)
    end
    local list, err = find_vehicle(ctx, args, TRAIN_TYPES, SEARCH)
    if list == nil then return err end
    local why, detail = "no_vehicle", "no standing train within " .. SEARCH .. " tiles"
    for _, v in ipairs(list) do
      local t = v.train
      local driver = get(function() return v.get_driver() end)
      if math.abs(t.speed) > 0.001 then
        why, detail = "no_vehicle", label(v) .. "'s train is moving"
      elseif driver ~= nil then
        why, detail = "occupied", label(v) .. " has a driver"
      elseif not train_fuelled(t) then
        why, detail = "no_fuel", label(v) .. "'s train has a locomotive without fuel (insert coal)"
      else
        local ok, len = train_path(t, stops)
        if ok then
          slot.vehicle, slot.path_length = v, len
          return go_to_vehicle(ctx)
        end
        why, detail = "no_path", label(v) .. "'s train has no path to " .. args.station
      end
      if args.vehicle ~= nil then break end
    end
    return blocked(slot, why, detail)
  end

  if not (targets.finite(args.x) and targets.finite(args.y)) then
    return {error = "bad_args", detail = "give x and y (numbers) or station"}
  end
  local tol = args.tolerance or 1
  if not targets.finite(tol) or tol < 0.25 or tol > 32 then
    return {error = "bad_args", detail = "tolerance must be a number from 0.25 to 32"}
  end
  slot.goal, slot.tolerance = {x = args.x, y = args.y}, tol
  if geom.within(c.position, slot.goal, tol) then return {status = "finished"} end
  local why = walk.chunk_problem(c, slot.goal)
  if why then return blocked(slot, "goal_uncharted", "the goal lies in an " .. why .. " chunk") end
  local list, err = find_vehicle(ctx, args, {"car"}, SEARCH)
  if list == nil then return err end
  local reason, detail = "no_vehicle", "no car or tank of yours within " .. SEARCH .. " tiles"
  for _, v in ipairs(list) do
    if get(function() return v.get_driver() end) ~= nil then
      reason, detail = "occupied", label(v) .. " has a driver"
    elseif not fuelled(v) then
      reason, detail = "no_fuel", label(v) .. " has no fuel (insert coal)"
    else
      return start_car(ctx, args, v)
    end
    if args.vehicle ~= nil then break end
  end
  return blocked(slot, reason, detail)
end

---------------------------------------------------------------------------- tick, events

-- After the car: walk the rest (or, when the car failed and this is walk_to, the whole way).
local function walk_rest(ctx)
  local slot, c = ctx.slot, ctx.character
  if geom.within(c.position, slot.goal, slot.tolerance) then return {status = "finished"} end
  slot.phase = "walk_rest"
  local res = start_walk(ctx, slot.goal, slot.tolerance, "rest")
  if res and res.status then
    close_walk(ctx)
    return res
  end
  return nil
end

local function after_leave(ctx)
  local slot = ctx.slot
  local a = slot.after_leave
  if slot.mode == "train" then
    if a then return blocked(slot, a.reason, a.detail) end
    return {status = "finished"}
  end
  if a then
    if not slot.fallback then return blocked(slot, a.reason, a.detail) end
    ctx.note("car_failed", {reason = a.reason})
    slot.car_failed = a.reason
  end
  return walk_rest(ctx)
end

-- The vehicle could not be used before boarding: walk_to walks instead; ride is blocked.
not_boarded = function(ctx, reason, detail)
  local slot = ctx.slot
  if slot.fallback then
    ctx.note("car_failed", {reason = reason})
    slot.car_failed = reason
    slot.detail = detail
    return walk_rest(ctx)
  end
  return blocked(slot, reason, detail)
end

local function step(ctx)
  local slot, c = ctx.slot, ctx.character
  local phase = slot.phase
  if phase == "board" then
    local res = board(ctx, slot.vehicle)
    if res then return not_boarded(ctx, res.reason, slot.detail) end
    if slot.mode == "train" then
      send_train(ctx)
      slot.phase = "travel"
      return nil
    end
    slot.phase = "path"
    request_car_path(ctx, 1)
    return nil
  elseif phase == "drive" then
    return drive_tick(ctx)
  elseif phase == "travel" then
    return train_tick(ctx)
  elseif phase == "leave" then
    if slot.mode == "car" and slot.vehicle and slot.vehicle.valid and c.vehicle then
      set_riding(c, "braking", "straight")
      if math.abs(slot.vehicle.speed) > STOPPED then return nil end
    end
    if leave(ctx) then
      if slot.boarded then
        slot.boarded = false
        slot.parked = pos_of(slot.vehicle.position)
        ctx.note("left_vehicle", {vehicle = label(slot.vehicle)})
      end
      return after_leave(ctx)
    end
    slot.exit_tries = (slot.exit_tries or 0) + 1
    if slot.exit_tries > EXIT_TRIES then
      return blocked(slot, "cannot_exit", "no room beside " .. label(slot.vehicle) .. " to get out")
    end
    return nil
  end
  return nil  -- approach / path / walk_rest: waiting
end

local function walk_ended(ctx, res)
  local slot = ctx.slot
  local purpose = slot.walk.purpose
  close_walk(ctx)
  if purpose == "rest" then return res end
  if res.status ~= "finished" then
    return not_boarded(ctx, res.reason, slot.detail or ("could not walk to " .. label(slot.vehicle)))
  end
  slot.phase = "board"
  return step(ctx)
end

function ride.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  return step(ctx)
end

function ride.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk then
    local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  if name ~= "path" or ev.id ~= slot.path_id then return nil end
  slot.path_id = nil
  if ev.try_again_later then
    request_car_path(ctx, slot.try)
    return nil
  end
  if ev.path == nil then
    local nxt = slot.try + 1
    if TRIES[nxt] and TRIES[nxt].far and
       geom.within(slot.vehicle.position, slot.goal, 2 * FAR_PARK) then
      nxt = nil  -- near already: walking is as quick
    end
    if TRIES[nxt] then
      request_car_path(ctx, nxt)
      return nil
    end
    return car_failed(ctx, "no_path", "no path for " .. label(slot.vehicle) .. " to the goal")
  end
  local pts = {}
  for _, wp in ipairs(ev.path) do pts[#pts + 1] = {x = wp.position.x, y = wp.position.y} end
  if slot.enemies then
    local v = slot.vehicle
    local z, deep = danger.first_hit(danger.zones(v.force, v.surface), v.position, pts)
    if z then
      slot.splits = (slot.splits or 0) + 1
      if slot.splits > MAX_SPLITS then
        return car_failed(ctx, "enemy_on_route", "the car's paths go through a known enemy base")
      end
      local w = danger.push_out(z, deep)
      slot.legs = slot.legs or {}
      table.insert(slot.legs, 1, w)
      slot.detour = slot.detour or {bases = {}, extra = 0}
      if #slot.detour.bases < danger.MAX_LISTED then slot.detour.bases[#slot.detour.bases + 1] = danger.row(z) end
      ctx.note("enemy_detour", {waypoint = w})
      request_car_path(ctx, 1)
      return nil
    end
  end
  slot.path, slot.wp = pts, 1
  local v = slot.vehicle
  slot.last = {x = v.position.x, y = v.position.y}
  slot.drive_start, slot.best = game.tick, nil
  slot.phase = "drive"
  ctx.note("path_found", {waypoints = #pts})
  return nil
end

function ride.report(ctx)
  local slot, c = ctx.slot, ctx.character
  local walked = slot.walked or 0
  if slot.walk then
    local rep = get(function() return walk.report(sub(ctx, slot.walk.slot)) end)
    walked = walked + ((rep and rep.distance_walked) or 0)
  end
  local r = {walked = round(walked)}
  if c and c.valid then r.position = pos_of(c.position) end
  if slot.vehicle and slot.vehicle.valid then r.vehicle = label(slot.vehicle) end
  if slot.mode == "car" then
    r.driven = round(slot.driven or 0)
    r.parked = slot.parked
    r.car_failed = slot.car_failed
  elseif slot.mode == "train" then
    r.station = slot.station
    r.travelled = round(slot.travelled or 0)
    r.resumes = slot.train and slot.train.resumes or nil
  end
  r.detail = slot.detail
  r.nearest_charted = slot.nearest_charted
  return r
end

function ride.stop(ctx)
  local slot, c = ctx.slot, ctx.character
  if slot.walk then close_walk(ctx) end
  if slot.mode == "train" then restore_train(ctx) end
  if c and c.valid and c.vehicle and slot.boarded then
    if slot.mode == "car" then
      pcall(set_riding, c, "braking", "straight")
      local v = c.vehicle
      if math.abs(v.speed) > STOPPED then
        -- a player brakes before getting out: ride.settle gets out once the car stands
        storage.ride_settle = {vehicle = v}
        return
      end
    end
    pcall(leave, ctx)
  end
end

-- Every tick (runner.every_tick): a car the character stays in after a ride ended while it rolled
-- is braked, and left once it stands still.
function ride.settle(c)
  local p = storage.ride_settle
  if p == nil then return end
  local v = p.vehicle
  if not (v and v.valid) or c.vehicle ~= v then
    storage.ride_settle = nil
    return
  end
  if math.abs(v.speed) > STOPPED then
    set_riding(c, "braking", "straight")
    return
  end
  storage.ride_settle = nil
  c.driving = false  -- audit: 28
end

---------------------------------------------------------------------------- walk_to

-- walk_to: walk.lua, or (a long walk with a fuelled car near) the car, then walk the rest.
local auto = {interrupt_on = {"damaged"}}
ride.walk_to = auto

function auto.start(ctx, args)
  local c, slot = ctx.character, ctx.slot
  if c.vehicle ~= nil and math.abs(get(function() return c.vehicle.speed end) or 0) < STOPPED then
    -- left in a vehicle (the player's doing): out first, as a player would
    leave(ctx)
  end
  if args.through_enemies ~= nil and type(args.through_enemies) ~= "boolean" then
    return {error = "bad_args", detail = "through_enemies must be true or false"}
  end
  local opts = {enemies = true, through = args.through_enemies == true}
  if args.car ~= false and targets.finite(args.x) and targets.finite(args.y) and
     geom.distance(c.position, {x = args.x, y = args.y}) >= AUTO_MIN and c.vehicle == nil then
    local tol = args.tolerance or 1
    local v = auto_car(c)
    if v and targets.finite(tol) and tol >= 0.25 and tol <= 32 and
       walk.chunk_problem(c, {x = args.x, y = args.y}) == nil then
      local goal = {x = args.x, y = args.y}
      local refused, info = walk.enemy_plan(ctx, goal, opts)
      if refused then return refused end
      slot.via = "ride"
      start_common(ctx, args)
      slot.goal, slot.tolerance, slot.fallback = goal, tol, true
      slot.walk_opts, slot.enemies = opts, not opts.through
      slot.detour, slot.warning = info.detour, info.warning
      if info.detour then
        ctx.note("enemy_detour", {bases = #info.detour.bases, extra = info.detour.extra})
      end
      if #info.legs > 1 then
        slot.legs = {}
        for i = 1, #info.legs - 1 do slot.legs[i] = info.legs[i] end
      end
      ctx.note("via_car", {vehicle = label(v)})
      return start_car(ctx, args, v)
    end
  end
  slot.via = "walk"
  return walk.start(ctx, args, opts)
end

function auto.tick(ctx)
  if ctx.slot.via == "ride" then return ride.tick(ctx) end
  return walk.tick(ctx)
end

function auto.on_event(ctx, name, ev)
  if ctx.slot.via == "ride" then return ride.on_event(ctx, name, ev) end
  return walk.on_event(ctx, name, ev)
end

function auto.report(ctx)
  if ctx.slot.via ~= "ride" then return walk.report(ctx) end
  local r = ride.report(ctx)
  local out = {position = r.position, distance_walked = r.walked}
  if r.vehicle then out.via = r.vehicle end
  out.driven, out.car_failed, out.detail = r.driven, r.car_failed, r.detail
  out.nearest_charted = r.nearest_charted
  local slot = ctx.slot
  out.detour, out.warning, out.bases, out.waypoints, out.base =
    slot.detour, slot.warning, slot.bases, slot.waypoints, slot.base
  out.goal_adjusted = slot.goal_adjusted
  return out
end

function auto.stop(ctx)
  if ctx.slot.via == "ride" then return ride.stop(ctx) end
  return walk.stop(ctx)
end

return ride
