-- Train stops and train schedules, each a player's clicks in the stop's or the train's window.
-- Instant, as for a player: all at the command's start (honesty.lua's audit list, item 23), no tick
-- runs.
--
--   set_train_stop {unit_number, name?, limit?}: a train stop's name (the one a schedule uses) and
--     its train limit (an integer from 0; -1 = no limit).
--   set_schedule {unit_number (a locomotive), records, mode?, go_to?}: the locomotive's train's
--     whole schedule, replaced: records = [{station, wait? = [{type, ...}]}], as the train's window
--     lists them. A wait condition is {type, compare? = "and" | "or" (joins it to the one before),
--     ...}:
--       time {seconds}, inactivity {seconds}, full, empty, passenger_present,
--       passenger_not_present, robots_inactive, fuel_full,
--       item_count {item, comparator? = ">=", count}, fluid_count {fluid, comparator?, count}
--     (comparator: < > = >= <= !=). A record without wait goes on at once (as the game does).
--     mode: "automatic" (default when there are records) or "manual" (the train's manual / automatic
--     switch); go_to: the record (1-based) the train heads for first. Fuel is put into the
--     locomotive with `insert`.
--
-- Refused with nothing changed:
--   bad_args (error, no command): missing / bad arguments, no such entity, not a train stop (a
--     locomotive), not your building, unknown item or fluid, bad wait condition, more than
--     MAX_RECORDS records.
--   blocked / out_of_reach: farther than reach_distance (honesty.reach_entity).
-- Reports: set_train_stop {entity, stop = {name, limit?, trains}, ticks = 0}; set_schedule
-- {entity, train = {id, state, manual, schedule = {current, records}}, unknown_stations? (names
-- no stop of yours has), ticks = 0}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")
local trains = require("scripts.trains")

local actions = {}

local MAX_RECORDS = 40
local MAX_WAITS = 10
local MAX_NAME = 200
local NO_LIMIT = 4294967295
local MAX_SECONDS = 86400

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function round(v) return math.floor(v * 100 + 0.5) / 100 end

local function bad(detail) return {error = "bad_args", detail = detail} end

local function brief(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}}
end

local function find(ctx, args, type_, what)
  if args.unit_number == nil then return nil, bad("unit_number (from scan or place) is required") end
  local e, why = targets.find(ctx, {unit_number = args.unit_number})
  if e == nil then return nil, bad(why) end
  if e.type ~= type_ then return nil, bad(e.name .. " is not " .. what) end
  if e.force ~= ctx.character.force then return nil, bad(e.name .. " is not your building") end
  return e, nil
end

local function reach(ctx, e)
  local c = ctx.character
  local ok, d = honesty.reach_entity(c, e)
  if ok then return nil end
  return {status = "blocked", reason = "out_of_reach",
          report = {detail = string.format("%s is %s tiles away (to its edge); reach is %s: walk "
                                           .. "closer", e.name, d and round(d) or "?",
                                           c.reach_distance), target = brief(e)}}
end

local function known(kind, name)
  return type(name) == "string" and name ~= ""
         and get(function() return prototypes[kind][name].name end) ~= nil
end

local function stop_report(s)
  local limit = get(function() return s.trains_limit end)
  if limit ~= nil and limit >= NO_LIMIT then limit = nil end
  return {name = s.backer_name, limit = limit, trains = get(function() return s.trains_count end) or 0}
end

---------------------------------------------------------------------------- set_train_stop

actions.set_train_stop = {interrupt_on = {}}
function actions.set_train_stop.start(ctx, args)
  local e, err = find(ctx, args, "train-stop", "a train stop")
  if e == nil then return err end
  if args.name == nil and args.limit == nil then
    return bad("give name and / or limit (an integer from 0; -1 = no limit)")
  end
  if args.name ~= nil and (type(args.name) ~= "string" or args.name == ""
                           or #args.name > MAX_NAME) then
    return bad("name must be a non-empty text of at most " .. MAX_NAME .. " characters")
  end
  local limit = args.limit
  if limit ~= nil then
    if not targets.finite(limit) or limit ~= math.floor(limit) or limit < -1
       or limit >= NO_LIMIT then
      return bad("limit must be an integer from 0 (-1 = no limit)")
    end
  end
  local refused = reach(ctx, e)
  if refused then return refused end
  if args.name ~= nil then
    e.backer_name = args.name  -- audit: 23
  end
  if limit ~= nil then
    e.trains_limit = limit >= 0 and limit or nil  -- audit: 23
  end
  return {status = "finished", report = {entity = brief(e), stop = stop_report(e), ticks = 0}}
end
function actions.set_train_stop.report(ctx) return {} end
function actions.set_train_stop.stop(ctx) end

---------------------------------------------------------------------------- set_schedule

local PLAIN = {full = true, empty = true, passenger_present = true, passenger_not_present = true,
               robots_inactive = true, fuel_full = true}
local TIMED = {time = true, inactivity = true}

-- One wait entry -> the game's wait condition, or nil and why.
local function wait_condition(w, where)
  if type(w) ~= "table" then return nil, where .. " must be {type, ...}" end
  local c = {type = w.type, compare_type = "and"}
  if w.compare ~= nil then
    if w.compare ~= "and" and w.compare ~= "or" then
      return nil, where .. ": compare must be and or or, got " .. tostring(w.compare)
    end
    c.compare_type = w.compare
  end
  if PLAIN[w.type] then return c end
  if TIMED[w.type] then
    if not targets.finite(w.seconds) or w.seconds < 0 or w.seconds > MAX_SECONDS then
      return nil, where .. ": " .. w.type .. " needs seconds (0 to " .. MAX_SECONDS .. ")"
    end
    c.ticks = math.floor(w.seconds * 60 + 0.5)
    return c
  end
  if w.type == "item_count" or w.type == "fluid_count" then
    local kind = w.type == "item_count" and "item" or "fluid"
    local name = w[kind]
    if not known(kind, name) then
      return nil, where .. ": " .. w.type .. " needs " .. kind .. " (a " .. kind .. " name), got "
                  .. tostring(name)
    end
    local cmp = trains.COMPARATORS[w.comparator == nil and ">=" or w.comparator]
    if cmp == nil then
      return nil, where .. ": comparator must be one of < > = >= <= !=, got "
                  .. tostring(w.comparator)
    end
    if not targets.finite(w.count) or w.count ~= math.floor(w.count) or w.count < 0
       or w.count > 2000000000 then
      return nil, where .. ": count must be a whole number from 0"
    end
    c.condition = {comparator = cmp, constant = w.count,
                   first_signal = {type = kind, name = name}}
    return c
  end
  return nil, where .. ": type must be time, inactivity, full, empty, item_count, fluid_count, "
              .. "passenger_present, passenger_not_present, robots_inactive or fuel_full, got "
              .. tostring(w.type)
end

local function parse_records(list)
  if type(list) ~= "table" then return nil, "records must be a list of {station, wait?}" end
  local n = #list
  for k in pairs(list) do
    if type(k) ~= "number" or k < 1 or k > n or k ~= math.floor(k) then
      return nil, "records must be a list of {station, wait?}"
    end
  end
  if n > MAX_RECORDS then return nil, "at most " .. MAX_RECORDS .. " records" end
  local out = {}
  for i, r in ipairs(list) do
    local where = "records[" .. i .. "]"
    if type(r) ~= "table" or type(r.station) ~= "string" or r.station == ""
       or #r.station > MAX_NAME then
      return nil, where .. " must be {station (a stop's name), wait?}"
    end
    local waits = {}
    if r.wait ~= nil then
      if type(r.wait) ~= "table" or #r.wait > MAX_WAITS then
        return nil, where .. ".wait must be a list of at most " .. MAX_WAITS .. " conditions"
      end
      for j, w in ipairs(r.wait) do
        local c, why = wait_condition(w, where .. ".wait[" .. j .. "]")
        if c == nil then return nil, why end
        waits[#waits + 1] = c
      end
    end
    out[i] = {station = r.station, wait_conditions = waits}
  end
  return out
end

actions.set_schedule = {interrupt_on = {}}
function actions.set_schedule.start(ctx, args)
  local e, err = find(ctx, args, "locomotive", "a locomotive")
  if e == nil then return err end
  local records, why = parse_records(args.records)
  if records == nil then return bad(why) end
  if args.mode ~= nil and args.mode ~= "automatic" and args.mode ~= "manual" then
    return bad("mode must be automatic or manual, got " .. tostring(args.mode))
  end
  local go_to = args.go_to
  if go_to ~= nil and (not targets.finite(go_to) or go_to ~= math.floor(go_to) or go_to < 1
                       or go_to > #records) then
    return bad("go_to must be a record number from 1 to " .. #records)
  end
  local refused = reach(ctx, e)
  if refused then return refused end
  local train = e.train
  local sched = train.get_schedule()
  sched.clear_records()  -- audit: 23
  for _, r in ipairs(records) do
    sched.add_record{station = r.station, wait_conditions = r.wait_conditions}  -- audit: 23
  end
  local mode = args.mode or (#records > 0 and "automatic" or nil)
  if mode ~= nil then train.manual_mode = mode == "manual" end  -- audit: 23
  if go_to ~= nil then sched.go_to_station(go_to) end  -- audit: 23
  local unknown = {}
  local have = {}
  for _, s in ipairs(game.train_manager.get_train_stops{surface = ctx.character.surface,
                                                         force = e.force}) do
    have[s.backer_name] = true
  end
  local seen = {}
  for _, r in ipairs(records) do
    if not have[r.station] and not seen[r.station] then
      seen[r.station] = true
      unknown[#unknown + 1] = r.station
    end
  end
  local rep = {entity = brief(e), ticks = 0,
               train = {id = train.id, state = trains.state_name(train.state),
                        manual = train.manual_mode, schedule = trains.schedule_of(train)}}
  if #unknown > 0 then rep.unknown_stations = unknown end
  return {status = "finished", report = rep}
end
function actions.set_schedule.report(ctx) return {} end
function actions.set_schedule.stop(ctx) end

return {actions = actions}
