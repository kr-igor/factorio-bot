-- Trains and train stops: what a player sees of them (the train list, a train's window, a stop's
-- name and limit), and the train_stuck alert (watch.lua calls check). Reads only; they change
-- nothing (honesty.lua's audit list, item 12). The actions that set a stop or a schedule are
-- actions/trains.lua (item 23).
--
-- trains.read(force, surface, args) -> {trains = [...], stops = [...], counts, ...}
--   args: {id?} one train (by LuaTrain.id) or {unit_number?} the train that locomotive or wagon is
--   in; {station?} only the trains whose schedule names it and the stops of that name; {limit?}
--   trains listed (default MAX_TRAINS_LISTED, those in trouble first).
--   train = {id, state (on_the_path, wait_station, wait_signal, arrive_signal, arrive_station,
--     no_path, no_schedule, manual_control, manual_control_stop, destination_full), manual,
--     station? (the stop it stands at), destination? (the stop its path ends at), speed (tiles per
--     second, signed), position (front of the train), locomotives = [unit_number], carriages,
--     cargo = {items = {name = n}, fluids = {name = amount}}, fuel = {name = n}, schedule =
--     {current, records = [{station, wait = [{type, seconds?, item?, comparator?, count?,
--     compare}], temporary?}]}, stuck? (see train_stuck)}.
--   stop = {unit_number, name, position, direction, limit? (none = no limit), trains (counting
--     the one stopped and those on their way), stopped? (train id), connected (to a rail)}.
--
-- train_stuck: a train that should be moving and is not, reported by id:
--   no_path             state no_path (it has a schedule and nowhere to go: a stop missing or
--                       unreachable, a rail broken) for CONFIRM_CHECKS checks in a row;
--   not moving          state on_the_path, arrive_signal or wait_signal at speed 0 for STUCK_TICKS
--                       (a train at a station, held by a train limit or in manual control is
--                       waiting, not stuck);
--   out of fuel         a locomotive of the train has an empty fuel inventory and the train is not
--                       moving, whatever the state.
-- Event: {event = "train_stuck", count, trains = [{id, reason, detail, state, minutes, position,
-- destination?, locomotives = [unit_number]}] (<= MAX_STUCK, worst first)}. Fired when a train is
-- newly confirmed stuck, and again after REMIND_TICKS while any still is; a train that moves
-- again (or leaves the state) is cleared. Cost: a sweep over the force's trains every
-- CHECK_TICKS (sweep.lua), PER_TICK trains per game tick, no cap; the event carries sweep_s.

local rails = require("scripts.rails")
local sweep = require("scripts.sweep")

local trains = {}

trains.CHECK_TICKS = 600
trains.CONFIRM_CHECKS = 2
trains.STUCK_TICKS = 10800  -- 3 minutes
trains.REMIND_TICKS = 18000
trains.MAX_STUCK = 5
trains.PER_TICK = 25     -- trains read per game tick
trains.MAX_TRAINS_LISTED = 40
trains.MAX_STOPS_LISTED = 80
trains.MAX_RECORDS = 40
trains.MOVING = 0.01  -- tiles per tick below which a train does not count as moving

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end

local state_names = nil
local function state_name(s)
  if state_names == nil then
    state_names = {}
    for k, v in pairs(defines.train_state) do state_names[v] = k end
  end
  return state_names[s] or tostring(s)
end
trains.state_name = state_name

local COMPARATORS = {["<"] = "<", [">"] = ">", ["="] = "=", ["=="] = "=", [">="] = "≥",
                     ["<="] = "≤", ["!="] = "≠", ["≥"] = "≥", ["≤"] = "≤", ["≠"] = "≠"}
trains.COMPARATORS = COMPARATORS
local ASCII = {["≥"] = ">=", ["≤"] = "<=", ["≠"] = "!="}

local function stock_of(train)
  return try(function() return train.front_stock end) or try(function() return train.carriages[1] end)
end

local function position_of(train)
  local s = stock_of(train)
  if s == nil or not s.valid then return nil end
  return {x = r2(s.position.x), y = r2(s.position.y)}
end

local function locomotives(train)
  local out = {}
  for _, l in pairs(try(function() return train.locomotives end) or {}) do
    for _, e in ipairs(l) do
      if e.valid and e.unit_number then out[#out + 1] = e end
    end
  end
  table.sort(out, function(a, b) return a.unit_number < b.unit_number end)
  return out
end

local function fuel_of(train)
  local fuel, empty = {}, false
  local locos = locomotives(train)
  for _, l in ipairs(locos) do
    local inv = try(function() return l.get_fuel_inventory() end)
    local have = 0
    for _, it in pairs(inv and try(function() return inv.get_contents() end) or {}) do
      fuel[it.name] = (fuel[it.name] or 0) + it.count
      have = have + it.count
    end
    local burning = try(function() return l.burner.remaining_burning_fuel end) or 0
    if have == 0 and burning <= 0 then empty = true end
  end
  return fuel, empty
end

local function cargo_of(train)
  local items = {}
  for _, it in pairs(try(function() return train.get_contents() end) or {}) do
    items[it.name] = (items[it.name] or 0) + it.count
  end
  local fluids = {}
  for name, amount in pairs(try(function() return train.get_fluid_contents() end) or {}) do
    fluids[name] = r2(amount)
  end
  return items, fluids
end

local function signal_name(s)
  if s == nil then return nil end
  return type(s) == "table" and s.name or s
end

local function wait_of(c)
  local out = {type = c.type, compare = c.compare_type or "and"}
  if c.ticks then out.seconds = r2(c.ticks / 60) end
  local cond = c.condition
  if cond then
    out.item = signal_name(cond.first_signal)
    out.comparator = ASCII[cond.comparator] or cond.comparator
    out.count = cond.constant
    local t = cond.first_signal and cond.first_signal.type
    if t == "fluid" then out.fluid, out.item = out.item, nil end
  end
  return out
end

-- {current, records = [{station, wait, temporary?}]} of a train's schedule.
function trains.schedule_of(train)
  local sched = try(function() return train.get_schedule() end)
  if sched == nil then return {records = {}} end
  local recs = {}
  for i, r in ipairs(try(function() return sched.get_records() end) or {}) do
    if i > trains.MAX_RECORDS then break end
    local w = {}
    for _, c in ipairs(r.wait_conditions or {}) do w[#w + 1] = wait_of(c) end
    recs[#recs + 1] = {station = r.station, wait = w, temporary = r.temporary or nil}
  end
  return {current = try(function() return sched.current end), records = recs}
end

local function stop_name(stop)
  if stop == nil or not stop.valid then return nil end
  return stop.backer_name
end

local function describe(train)
  local items, fluids = cargo_of(train)
  local fuel = fuel_of(train)
  local locos, ids = locomotives(train), {}
  for _, l in ipairs(locos) do ids[#ids + 1] = l.unit_number end
  local speed = try(function() return train.speed end) or 0
  return {
    id = train.id, state = state_name(train.state), manual = train.manual_mode or false,
    station = stop_name(try(function() return train.station end)),
    destination = stop_name(try(function() return train.path_end_stop end)),
    speed = r2(speed * 60), position = position_of(train), locomotives = ids,
    carriages = #(try(function() return train.carriages end) or {}),
    cargo = {items = items, fluids = fluids}, fuel = fuel, schedule = trains.schedule_of(train),
  }
end

local function stop_brief(s)
  local limit = try(function() return s.trains_limit end)
  if limit ~= nil and limit >= 4294967295 then limit = nil end
  local stopped = try(function() return s.get_stopped_train() end)
  return {unit_number = s.unit_number, name = s.backer_name,
          position = {x = r2(s.position.x), y = r2(s.position.y)},
          direction = rails.direction_name(s.direction),
          limit = limit, trains = try(function() return s.trains_count end) or 0,
          stopped = stopped and stopped.id or nil,
          connected = try(function() return s.connected_rail ~= nil end) or false}
end

-- trouble first: no_path, destination_full, signals, then the rest by id
local TROUBLE = {no_path = 1, destination_full = 2, wait_signal = 3, arrive_signal = 3}

function trains.read(force, surface, args)
  args = args or {}
  local tm = game.train_manager
  local all = tm.get_trains{surface = surface, force = force}
  local picked = {}
  local want_id, want_unit, station = args.id, args.unit_number, args.station
  for _, t in ipairs(all) do
    local keep = true
    if want_id ~= nil and t.id ~= want_id then keep = false end
    if keep and want_unit ~= nil then
      keep = false
      for _, c in ipairs(try(function() return t.carriages end) or {}) do
        if c.valid and c.unit_number == want_unit then keep = true end
      end
    end
    if keep and station ~= nil then
      keep = false
      for _, r in ipairs(trains.schedule_of(t).records) do
        if r.station == station then keep = true end
      end
    end
    if keep then picked[#picked + 1] = t end
  end
  local rows = {}
  local counts = {}
  for _, t in ipairs(picked) do
    local name = state_name(t.state)
    counts[name] = (counts[name] or 0) + 1
    rows[#rows + 1] = t
  end
  table.sort(rows, function(a, b)
    local ta, tb = TROUBLE[state_name(a.state)] or 9, TROUBLE[state_name(b.state)] or 9
    if ta ~= tb then return ta < tb end
    return a.id < b.id
  end)
  local limit = math.min(args.limit or trains.MAX_TRAINS_LISTED, trains.MAX_TRAINS_LISTED)
  local out_trains = {}
  for i = 1, math.min(#rows, limit) do
    local d = describe(rows[i])
    d.stuck = trains.stuck_reason(rows[i]) or nil
    out_trains[i] = d
  end
  local stops = tm.get_train_stops{surface = surface, force = force}
  if station ~= nil then
    local keep = {}
    for _, s in ipairs(stops) do if s.backer_name == station then keep[#keep + 1] = s end end
    stops = keep
  end
  table.sort(stops, function(a, b)
    if a.backer_name ~= b.backer_name then return a.backer_name < b.backer_name end
    return a.unit_number < b.unit_number
  end)
  local out_stops = {}
  for i = 1, math.min(#stops, trains.MAX_STOPS_LISTED) do out_stops[i] = stop_brief(stops[i]) end
  local out = {trains = out_trains, stops = out_stops, train_count = #rows, stop_count = #stops,
               states = counts}
  if #rows > #out_trains then out.more_trains = #rows - #out_trains end
  if #stops > #out_stops then out.more_stops = #stops - #out_stops end
  return out
end

---------------------------------------------------------------------------- train_stuck

-- Why a train that is not moving now would be stuck (instant reads), or nil.
function trains.stuck_reason(train)
  local name = state_name(train.state)
  local speed = math.abs(try(function() return train.speed end) or 0)
  if name == "no_path" then return "no_path" end
  if speed < trains.MOVING and (name == "on_the_path" or name == "arrive_signal"
                                or name == "wait_signal") then
    return "not_moving"
  end
  return nil
end

local function detail_for(train, reason)
  local dest = stop_name(try(function() return train.path_end_stop end))
  local recs = trains.schedule_of(train)
  local cur = recs.records[recs.current or 1]
  local target = cur and cur.station
  if reason == "no_path" then
    return "no path to " .. tostring(target or dest or "its next stop") ..
           ": the stop is missing, off the rails, or a rail on the way is broken"
  elseif reason == "out_of_fuel" then
    return "a locomotive has no fuel (insert fuel into it)"
  end
  local name = state_name(train.state)
  if name == "wait_signal" or name == "arrive_signal" then
    return "held at a rail signal"
  end
  return "on its way to " .. tostring(target or dest or "its next stop") .. " but not moving"
end

local function report_row(train, u, tick)
  local locos = {}
  for _, l in ipairs(locomotives(train)) do locos[#locos + 1] = l.unit_number end
  return {id = train.id, reason = u.reason, detail = detail_for(train, u.reason),
          state = state_name(train.state), minutes = r2((tick - (u.since or tick)) / 3600),
          position = position_of(train), destination = stop_name(try(function()
            return train.path_end_stop end)), locomotives = locos}
end

-- One step per tick; `d` is watch's storage table (d.trains is ours). A sweep starts every
-- CHECK_TICKS: the train manager's list of the force's trains is taken once (a list of
-- references, no per-train reads) and PER_TICK trains are read per tick (sweep.List), so every
-- train of any railway is visited and the cost per tick is bounded; a train is "stuck" by its own
-- first-seen ticks (u.since_moving), not by counting sweeps.
function trains.check(d, force, surface, push)
  local tick = game.tick
  local st = d.trains
  if st == nil then
    st = {units = {}, lasts = {}, walks = {}}
    d.trains = st
  end
  local walk = st.walks[sweep.index(surface)]
  if walk == nil then
    local last = st.lasts[sweep.index(surface)]
    if last ~= nil and tick - last < trains.CHECK_TICKS then return end
    st.lasts[sweep.index(surface)] = tick
    if game.train_manager == nil then return end  -- (the Lua tests' fake game has none)
    local all = game.train_manager.get_trains{surface = surface, force = force}
    walk = sweep.List.new(all, tick)
    walk.scratch = {no = sweep.stamp(st), rows = {}, fresh = false}
    st.walks[sweep.index(surface)] = walk
  end
  local batch, done, ticks = sweep.List.next(walk, trains.PER_TICK, tick)
  local sc = walk.scratch
  local rows = sc.rows
  for _, t in ipairs(batch) do
    if t.valid then
      local id = t.id
      local u = st.units[id]
      local pos = position_of(t)
      local speed = math.abs(try(function() return t.speed end) or 0)
      if u == nil then
        u = {since_moving = tick, pos = pos, checks = 0, s = sweep.index(surface)}
        st.units[id] = u
      end
      u.sw = sc.no
      if speed >= trains.MOVING or (pos and u.pos and (pos.x ~= u.pos.x or pos.y ~= u.pos.y)) then
        u.since_moving = tick
      end
      u.pos = pos
      local reason = nil
      local name = state_name(t.state)
      if name == "no_path" then
        reason = "no_path"
      elseif tick - u.since_moving >= trains.STUCK_TICKS then
        local _, empty = fuel_of(t)
        if empty and name ~= "manual_control" and name ~= "no_schedule" then
          reason = "out_of_fuel"
        elseif name == "on_the_path" or name == "arrive_signal" or name == "wait_signal" then
          reason = "not_moving"
        end
      end
      if reason == nil or reason ~= u.reason then
        u.reason, u.checks, u.reported, u.since = reason, 0, nil, tick
        if reason == "not_moving" or reason == "out_of_fuel" then u.since = u.since_moving end
      end
      if reason ~= nil then
        u.checks = u.checks + 1
        if u.checks >= trains.CONFIRM_CHECKS then
          rows[#rows + 1] = {t = t, u = u}
          if not u.reported then sc.fresh = true end
        end
      end
    end
  end
  if not done then return end
  st.walks[sweep.index(surface)] = nil
  sweep.prune(st.units, sc.no, sweep.index(surface))
  st.sweep_ticks = ticks
  local fresh = sc.fresh
  do   -- a train seen stuck may be gone by the end of a long sweep
    local live = {}
    for _, r in ipairs(rows) do if r.t.valid then live[#live + 1] = r end end
    rows = live
  end
  if #rows == 0 then st.reported_tick = nil return end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= trains.REMIND_TICKS
  if not (fresh or remind) then return end
  st.reported_tick = tick
  table.sort(rows, function(a, b)
    if (a.u.since or 0) ~= (b.u.since or 0) then return (a.u.since or 0) < (b.u.since or 0) end
    return a.t.id < b.t.id
  end)
  local listed = {}
  for i = 1, math.min(#rows, trains.MAX_STUCK) do
    listed[i] = report_row(rows[i].t, rows[i].u, tick)
  end
  for _, r in ipairs(rows) do r.u.reported = true end
  push({event = "train_stuck", count = #rows, sweep_s = sweep.seconds(ticks), trains = listed,
        more = #rows > #listed and #rows - #listed or nil})
end

return trains
