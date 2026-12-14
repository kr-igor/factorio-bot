-- Rocket silos, space platforms and cargo landing pads: what a player sees of them (the silo's
-- window, the platforms list and a platform's window, the pad's window), and the platform_trouble
-- and rocket_ready alerts (watch.lua calls check). Reads only; they change nothing (honesty.lua's
-- audit list, item 12). The actions that change them are actions/space.lua (item 24).
--
-- space.silos(force, surface) -> {silos = [...], count}
--   silo = {unit_number, position, status (rocket_silo_status: building_rocket, rocket_ready,
--     doors_opening, rocket_flying, ...), rocket_ready, parts, parts_needed, auto_launch,
--     transitional_requests, transitional_target? (platform name), cargo = {item = n},
--     cargo_slots (0 until the rocket stands), entity_status?}.
-- space.platforms(force, args) -> {platforms = [...], count, locations (the space locations the
--   force has unlocked), next_start? (the next page's start)}. With {name?} or {index?} (one
--   platform) or {full = true}: full rows (at most MAX_LISTED from `start`, {limit?}); else one
--   short line per platform (space.platform_line: state, where, thrusters fuelled, trouble),
--   at most LINES from `start` (1-based), {limit?}.
--   platform = {index, name, state (space_platform_state: starter_pack_requested,
--     waiting_for_starter_pack, starter_pack_on_the_way, on_the_path, waiting_at_station,
--     waiting_for_departure, no_path, no_schedule, paused), paused, location? (where it is
--     stopped), route? {connection, from, to, progress (0..1), length?}, destination? (the
--     schedule's current stop), speed, schedule = {current, records = [{station, wait = [...],
--     unload}]}, hub? = {unit_number, items, free_slots, requests = [{item, count}],
--     construction_requests, providing}, thrusters = {count, fuelled, fuel, oxidizer},
--     collectors, turrets, damaged_tiles, ghosts = {count, tiles, needs = {item = n}, missing =
--     {item = n}}, completed_trips}.
-- space.pads(force, surface) -> {pads = [{unit_number, surface, position, items, free_slots,
--   requests}], count}.
--
-- platform_trouble: a platform with a damaged hull, thrusters without fuel, no thrusters, a
-- schedule that is stuck (no_path; not moving on the path; waiting at one stop for
-- WAIT_STUCK_TICKS) or ghosts unbuilt for GHOST_TICKS. Event {event = "platform_trouble", count,
-- platforms = [{index, name, state, location?, trouble = [{reason (hull_damaged, out_of_fuel,
-- no_thrusters, schedule_stuck, ghosts_unbuilt), detail, minutes}]}] (<= MAX_LISTED)}. Fired when a
-- trouble is newly confirmed (CONFIRM_CHECKS checks in a row), and again after REMIND_TICKS while
-- any still is; a trouble that goes away is cleared.
-- rocket_ready: a silo has a finished rocket and auto-launch is off. Event {event =
-- "rocket_ready", count, silos = [{unit_number, position, cargo}]}; once per silo that becomes
-- ready, again after REMIND_TICKS while any still waits.
-- Cost: a pass every CHECK_TICKS: the silos of the run's surface (a chunk sweep), and every
-- platform of the force, PLATFORMS_PER_TICK per game tick (a few fields and two counts on its
-- surface each; no cap on platforms or ghosts); platform_trouble carries sweep_s.

local sweep = require("scripts.sweep")

local space = {}

space.CHECK_TICKS = 600
space.CONFIRM_CHECKS = 2
space.STUCK_TICKS = 10800       -- 3 minutes not moving on the path
space.WAIT_STUCK_TICKS = 36000  -- 10 minutes at the same stop
space.GHOST_TICKS = 18000       -- 5 minutes with ghosts and none built
space.REMIND_TICKS = 18000
space.PLATFORMS_PER_TICK = 2
space.SILOS_PER_TICK = 4
space.MAX_LISTED = 10
space.LINES = 20  -- platforms per page of the short read
space.MAX_RECORDS = 40
space.MAX_ITEMS = 60

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end

local function reverse(tbl)
  local out = {}
  for k, v in pairs(tbl or {}) do out[v] = k end
  return out
end

local names = {}
local function name_of(group, v)
  local m = names[group]
  if m == nil then
    m = reverse(defines[group])
    names[group] = m
  end
  return m[v] or tostring(v)
end

function space.state_name(v) return name_of("space_platform_state", v) end
function space.silo_status_name(v) return name_of("rocket_silo_status", v) end

local function pos_of(e) return {x = r2(e.position.x), y = r2(e.position.y)} end

local function contents(inv)
  local out = {}
  if inv == nil then return out end
  for _, it in pairs(try(function() return inv.get_contents() end) or {}) do
    out[it.name] = (out[it.name] or 0) + it.count
  end
  return out
end

local function inventory(e, which)
  local id = defines.inventory[which]
  if id == nil then return nil end
  return try(function() return e.get_inventory(id) end)
end

local function free_slots(inv)
  if inv == nil then return nil end
  return try(function() return inv.count_empty_stacks() end)
end

-- The requests of the manual logistic sections of a hub or pad: [{item, count}].
function space.requests_of(e)
  local out = {}
  local ls = try(function() return e.get_logistic_sections() end)
  if ls == nil then return out end
  for _, sec in ipairs(try(function() return ls.sections end) or {}) do
    local manual = try(function() return sec.is_manual end)
    if manual ~= false and (try(function() return sec.active end) ~= false) then
      for _, f in pairs(try(function() return sec.filters end) or {}) do
        local v = f.value
        local item = type(v) == "table" and v.name or v
        if item ~= nil and f.min ~= nil and #out < space.MAX_ITEMS then
          out[#out + 1] = {item = item, count = f.min}
        end
      end
    end
  end
  return out
end

---------------------------------------------------------------------------- silos

local function platform_name(p)
  return p ~= nil and try(function() return p.name end) or nil
end

function space.silo_row(e)
  local status = space.silo_status_name(e.rocket_silo_status)
  local inv = inventory(e, "rocket_silo_rocket")
  local needed = try(function() return e.prototype.rocket_parts_required end)
  local es = try(function() return e.status end)
  local target = try(function() return e.transitional_request_target end)
  return {unit_number = e.unit_number, position = pos_of(e), status = status,
          rocket_ready = status == "rocket_ready",
          parts = try(function() return e.rocket_parts end) or 0, parts_needed = needed,
          auto_launch = try(function() return e.send_to_orbit_automatically end) or false,
          transitional_requests = try(function() return e.use_transitional_requests end) or false,
          transitional_target = platform_name(target),
          cargo = contents(inv),
          cargo_slots = (status == "rocket_ready" or (inv and #inv or 0) > 0) and 1 or 0,
          entity_status = es and name_of("entity_status", es) or nil}
end

local function silos_of(force, surface)
  return try(function()
    return surface.find_entities_filtered{type = "rocket-silo", force = force}
  end) or {}
end

function space.silos(force, surface)
  local rows = {}
  for _, e in ipairs(silos_of(force, surface)) do
    if e.valid then rows[#rows + 1] = space.silo_row(e) end
  end
  table.sort(rows, function(a, b) return a.unit_number < b.unit_number end)
  return {silos = rows, count = #rows}
end

---------------------------------------------------------------------------- platforms

local function wait_of(c)
  local out = {type = c.type, compare = c.compare_type or "and"}
  if c.ticks then out.seconds = r2(c.ticks / 60) end
  if c.damage then out.damage = c.damage end
  if c.planet then out.planet = c.planet end
  local cond = c.condition
  if type(cond) == "table" and cond.comparator ~= nil then
    local s = cond.first_signal
    local item = type(s) == "table" and s.name or s
    if type(s) == "table" and s.type == "fluid" then out.fluid = item else out.item = item end
    out.comparator = cond.comparator
    out.count = cond.constant
  end
  return out
end
space.wait_of = wait_of

function space.schedule_of(p)
  local sched = try(function() return p.get_schedule() end)
  if sched == nil then return {records = {}} end
  local recs = {}
  for i, r in ipairs(try(function() return sched.get_records() end) or {}) do
    if i > space.MAX_RECORDS then break end
    local w = {}
    for _, c in ipairs(r.wait_conditions or {}) do w[#w + 1] = wait_of(c) end
    recs[#recs + 1] = {station = r.station, wait = w, unload = r.allows_unloading ~= false,
                       temporary = r.temporary or nil}
  end
  return {current = try(function() return sched.current end), records = recs}
end

local function thruster_summary(surface)
  local list = try(function() return surface.find_entities_filtered{type = "thruster"} end) or {}
  local out = {count = #list, fuelled = 0, fuel = 0, oxidizer = 0}
  for _, t in ipairs(list) do
    local f = try(function() return t.get_fluid_contents() end) or {}
    local fuel, ox = f["thruster-fuel"] or 0, f["thruster-oxidizer"] or 0
    out.fuel, out.oxidizer = out.fuel + fuel, out.oxidizer + ox
    if fuel > 0 and ox > 0 then out.fuelled = out.fuelled + 1 end
  end
  out.fuel, out.oxidizer = r2(out.fuel), r2(out.oxidizer)
  return out
end

local function count_type(surface, type_)
  return try(function() return surface.count_entities_filtered{type = type_} end) or 0
end

-- Ghosts on the platform and what they need that the hub does not hold.
local function ghost_summary(surface, hub_items)
  local list = try(function()
    return surface.find_entities_filtered{type = {"entity-ghost", "tile-ghost"}}
  end) or {}
  local needs, tiles = {}, 0
  for _, g in ipairs(list) do
    if g.valid then
      if g.type == "tile-ghost" then tiles = tiles + 1 end
      local proto = try(function() return g.ghost_prototype end)
      local items = proto and try(function() return proto.items_to_place_this end) or nil
      for _, it in ipairs(items or {}) do
        needs[it.name] = (needs[it.name] or 0) + (it.count or 1)
      end
    end
  end
  local missing = {}
  for name, n in pairs(needs) do
    local have = hub_items[name] or 0
    if n > have then missing[name] = n - have end
  end
  return {count = #list, tiles = tiles, needs = needs, missing = missing}
end

function space.platform_row(p, full)
  local surface = try(function() return p.surface end)
  local hub = try(function() return p.hub end)
  if hub ~= nil and not hub.valid then hub = nil end
  local loc = try(function() return p.space_location end)
  local conn = try(function() return p.space_connection end)
  local sched = space.schedule_of(p)
  local cur = sched.records[sched.current or 1]
  local row = {
    index = p.index, name = p.name, state = space.state_name(p.state),
    surface = surface and try(function() return surface.name end) or nil,
    paused = try(function() return p.paused end) or false,
    location = loc and loc.name or nil,
    speed = r2(try(function() return p.speed end) or 0),
    destination = cur and cur.station or nil, schedule = sched,
    completed_trips = try(function() return p.completed_trips end),
    damaged_tiles = #(try(function() return p.damaged_tiles end) or {}),
  }
  if conn ~= nil then
    row.route = {connection = conn.name, from = try(function() return conn.from.name end),
                 to = try(function() return conn.to.name end),
                 progress = r2(try(function() return p.distance end) or 0),
                 length = try(function() return conn.length end)}
  end
  local items = {}
  if hub ~= nil then
    local main = inventory(hub, "hub_main")
    items = contents(main)
    row.hub = {unit_number = hub.unit_number, items = items, free_slots = free_slots(main),
               requests = space.requests_of(hub),
               construction_requests = try(function()
                 return hub.request_missing_construction_materials end) or false,
               providing = try(function() return hub.providing_to_other_platforms end) or false}
  end
  if surface ~= nil and full ~= false then
    row.thrusters = thruster_summary(surface)
    row.collectors = count_type(surface, "asteroid-collector")
    row.turrets = count_type(surface, "ammo-turret") + count_type(surface, "electric-turret")
    row.ghosts = ghost_summary(surface, items)
  end
  return row
end

local function platform_list(force)
  local out = {}
  for _, p in pairs(try(function() return force.platforms end) or {}) do
    if p.valid then out[#out + 1] = p end
  end
  table.sort(out, function(a, b) return a.index < b.index end)
  return out
end
space.platform_list = platform_list

-- One platform by name (text) or index (number); nil when none.
function space.find_platform(force, which)
  for _, p in ipairs(platform_list(force)) do
    if p.name == which or p.index == which then return p end
  end
  return nil
end

-- One platform as one short line: "#index name: state (paused) at/route; thrusters f/n fuelled;
-- trouble: ..." (the trouble the platform_trouble alert checks, read now, without its timers).
function space.platform_line(p)
  local row = space.platform_row(p)
  local parts = {"#" .. tostring(row.index) .. " " .. tostring(row.name) .. ": " ..
                 tostring(row.state) .. (row.paused and " (paused)" or "")}
  if row.location then
    parts[1] = parts[1] .. " at " .. row.location
  elseif row.route then
    parts[1] = parts[1] .. " " .. tostring(row.route.from) .. "->" .. tostring(row.route.to) ..
               " " .. math.floor((row.route.progress or 0) * 100 + 0.5) .. "%"
  end
  local th = row.thrusters
  if th and th.count > 0 then
    parts[#parts + 1] = "thrusters " .. th.fuelled .. "/" .. th.count .. " fuelled"
  end
  local trouble = {}
  local has_sched = #row.schedule.records > 0
  if row.damaged_tiles > 0 then trouble[#trouble + 1] = "hull_damaged " .. row.damaged_tiles end
  if th and has_sched and not row.paused and th.count > 0 and th.fuelled == 0
     and row.state ~= "waiting_at_station" then
    trouble[#trouble + 1] = "out_of_fuel"
  end
  if th and has_sched and th.count == 0 and row.state == "on_the_path" then
    trouble[#trouble + 1] = "no_thrusters"
  end
  if row.state == "no_path" then trouble[#trouble + 1] = "no_path" end
  local g = row.ghosts
  if g and g.count > 0 then
    local miss = {}
    for item, n in pairs(g.missing or {}) do miss[#miss + 1] = item .. " x" .. n end
    table.sort(miss)
    trouble[#trouble + 1] = "ghosts " .. g.count ..
      (#miss > 0 and (" (hub lacks " .. table.concat(miss, ", ") .. ")") or "")
  end
  if row.hub and row.hub.free_slots == 0 then trouble[#trouble + 1] = "hub_full" end
  if #trouble > 0 then parts[#parts + 1] = "trouble: " .. table.concat(trouble, ", ") end
  return table.concat(parts, "; ")
end

function space.platforms(force, args)
  args = args or {}
  local all = platform_list(force)
  local picked = {}
  for _, p in ipairs(all) do
    local keep = true
    if args.name ~= nil and p.name ~= args.name then keep = false end
    if args.index ~= nil and p.index ~= args.index then keep = false end
    if keep then picked[#picked + 1] = p end
  end
  local full = args.name ~= nil or args.index ~= nil or args.full == true
  local top = full and space.MAX_LISTED or space.LINES
  local page = math.min(args.limit or top, top)
  local start = args.start or 1
  local rows = {}
  for i = start, math.min(#picked, start + page - 1) do
    rows[#rows + 1] = full and space.platform_row(picked[i]) or space.platform_line(picked[i])
  end
  local unlocked = {}
  for name in pairs(try(function() return prototypes.space_location end) or {}) do
    if try(function() return force.is_space_location_unlocked(name) end) then
      unlocked[#unlocked + 1] = name
    end
  end
  table.sort(unlocked)
  local out = {platforms = rows, count = #all, locations = unlocked}
  if start + page - 1 < #picked then out.next_start = start + page end
  return out
end

---------------------------------------------------------------------------- pads

function space.pads(force, surface)
  local list = try(function()
    return surface.find_entities_filtered{type = "cargo-landing-pad", force = force}
  end) or {}
  local rows = {}
  for _, e in ipairs(list) do
    if e.valid then
      local main = inventory(e, "cargo_landing_pad_main")
      rows[#rows + 1] = {unit_number = e.unit_number, surface = surface.name, position = pos_of(e),
                         items = contents(main), free_slots = free_slots(main),
                         requests = space.requests_of(e)}
    end
  end
  table.sort(rows, function(a, b) return a.unit_number < b.unit_number end)
  return {pads = rows, count = #rows}
end

---------------------------------------------------------------------------- alerts

local function detail_for(reason, p, row)
  local name = p.name
  if reason == "hull_damaged" then
    return name .. " has " .. row.damaged_tiles .. " damaged tile(s) (asteroid hits)"
  elseif reason == "out_of_fuel" then
    return name .. "'s thrusters have no fuel and oxidizer (" .. row.thrusters.fuelled .. " of "
           .. row.thrusters.count .. " fuelled)"
  elseif reason == "no_thrusters" then
    return name .. " has a schedule and no thruster"
  elseif reason == "ghosts_unbuilt" then
    local miss = {}
    for item, n in pairs(row.ghosts.missing) do miss[#miss + 1] = item .. " x" .. n end
    table.sort(miss)
    if #miss > 0 then
      return row.ghosts.count .. " ghost(s) wait; the hub lacks " .. table.concat(miss, ", ")
    end
    return row.ghosts.count .. " ghost(s) wait and the hub holds what they need (out of reach of "
           .. "the platform's build range, or blocked)"
  end
  local at = row.location or (row.route and (row.route.from .. " -> " .. row.route.to)) or "space"
  if row.state == "no_path" then return name .. " has no path to " .. tostring(row.destination) end
  if row.state == "on_the_path" then
    return name .. " is on its way (" .. at .. ") but not moving"
  end
  return name .. " has waited at " .. tostring(at) .. " (" .. row.state .. "); its wait "
         .. "conditions have not been met"
end

-- The troubles of one platform now, with the platform's trackers (st) updated: {reason = since}.
local function troubles(st, p, row, tick)
  local out = {}
  local has_sched = #row.schedule.records > 0
  if row.damaged_tiles > 0 then out.hull_damaged = tick end
  if row.thrusters then
    if has_sched and not row.paused and row.thrusters.count > 0 and row.thrusters.fuelled == 0
       and row.state ~= "waiting_at_station" then
      out.out_of_fuel = tick
    end
    if has_sched and row.thrusters.count == 0 and row.state == "on_the_path" then
      out.no_thrusters = tick
    end
  end
  -- schedule: key of where it is; it moves while the route's progress changes
  local key = table.concat({row.state, tostring(row.location), tostring(row.schedule.current),
                            tostring(row.route and row.route.progress)}, "|")
  if st.key ~= key then st.key, st.key_since = key, tick end
  if row.state == "no_path" then
    out.schedule_stuck = st.key_since
  elseif row.state == "on_the_path" and row.speed < 0.01
         and tick - st.key_since >= space.STUCK_TICKS then
    out.schedule_stuck = st.key_since
  elseif (row.state == "waiting_at_station" or row.state == "waiting_for_departure")
         and tick - st.key_since >= space.WAIT_STUCK_TICKS then
    out.schedule_stuck = st.key_since
  end
  local g = row.ghosts
  if g and g.count > 0 then
    if st.ghost_min == nil or g.count < st.ghost_min then st.ghost_min, st.ghost_since = g.count, tick end
    if tick - st.ghost_since >= space.GHOST_TICKS then out.ghosts_unbuilt = st.ghost_since end
  else
    st.ghost_min, st.ghost_since = nil, nil
  end
  return out
end

-- One step of the platform walk (sweep.List): PLATFORMS_PER_TICK platforms per game tick, every
-- platform of the force (no cap); the alert goes out when the walk ends, with sweep_s.
local function check_platforms(d, st, force, tick, push)
  local walk = st.pwalk
  local batch, done, ticks = sweep.List.next(walk, space.PLATFORMS_PER_TICK, tick)
  local sc = walk.scratch
  local seen, rows = sc.seen, sc.rows
  for _, p in ipairs(batch) do
    if not p.valid then goto continue end
    local idx = p.index
    seen[idx] = true
    local ps = st.platforms[idx]
    if ps == nil then ps = {units = {}} st.platforms[idx] = ps end
    local row = space.platform_row(p)
    if row.hub ~= nil or row.state ~= "waiting_for_starter_pack" then
      local now = troubles(ps, p, row, tick)
      local listed = {}
      for reason, since in pairs(now) do
        local u = ps.units[reason]
        if u == nil then u = {checks = 0, since = since} ps.units[reason] = u end
        u.checks = u.checks + 1
        if u.checks >= space.CONFIRM_CHECKS then
          listed[#listed + 1] = {reason = reason, detail = detail_for(reason, p, row),
                                 minutes = r2((tick - u.since) / 3600), unit = u}
          if not u.reported then sc.fresh = true end
        end
      end
      for reason in pairs(ps.units) do
        if now[reason] == nil then ps.units[reason] = nil end
      end
      if #listed > 0 then
        table.sort(listed, function(a, b) return a.reason < b.reason end)
        rows[#rows + 1] = {index = idx, name = p.name, state = row.state, location = row.location,
                           surface = row.surface, trouble = listed}
      end
    end
    ::continue::
  end
  if not done then return end
  st.pwalk = nil
  local fresh = sc.fresh
  for idx in pairs(st.platforms) do
    if not seen[idx] then st.platforms[idx] = nil end
  end
  if #rows == 0 then st.trouble_tick = nil return end
  local remind = st.trouble_tick ~= nil and tick - st.trouble_tick >= space.REMIND_TICKS
  if not (fresh or remind) then return end
  st.trouble_tick = tick
  local listed = {}
  for i = 1, math.min(#rows, space.MAX_LISTED) do listed[i] = rows[i] end
  for _, r in ipairs(rows) do
    for _, t in ipairs(r.trouble) do t.unit.reported = true t.unit = nil end
  end
  push({event = "platform_trouble", surface = listed[1] and listed[1].surface or nil,
        count = #rows, platforms = listed, sweep_s = sweep.seconds(ticks),
        more = #rows > #listed and #rows - #listed or nil})
end

-- One step of the silo sweep (sweep.lua's chunk cursor, type rocket-silo): the silos of the surface
-- are found chunk by chunk, SILOS_PER_TICK a tick, so no tick runs a surface-wide find; the alert
-- goes out when the sweep ends.
local function check_silos(d, st, force, surface, tick, push)
  local cur = st.cursors and st.cursors[sweep.index(surface)]
  if cur == nil then return end
  local function find(area)
    return surface.find_entities_filtered{type = "rocket-silo", force = force, area = area}
  end
  local batch, done, ticks = sweep.next(st, surface, cur, find, space.SILOS_PER_TICK, tick)
  local sc = cur.scratch
  for _, e in ipairs(batch) do
    if e.valid then
      local u = e.unit_number
      local status = e.rocket_silo_status
      local auto = try(function() return e.send_to_orbit_automatically end) or false
      if status == defines.rocket_silo_status.rocket_ready and not auto then
        sc.ready[#sc.ready + 1] = e
        if not st.silos[u] then sc.fresh = true end
      end
    end
  end
  if not done then return end
  local ready, fresh = {}, sc.fresh
  for _, e in ipairs(sc.ready) do
    if e.valid then ready[#ready + 1] = e end
  end
  local next_state = {}
  for _, e in ipairs(ready) do next_state[e.unit_number] = st.silos[e.unit_number] or false end
  st.silos = next_state
  if #ready == 0 then st.ready_tick = nil return end
  local remind = st.ready_tick ~= nil and tick - st.ready_tick >= space.REMIND_TICKS
  if not (fresh or remind) then return end
  st.ready_tick = tick
  local rows = {}
  for i, e in ipairs(ready) do
    if i > space.MAX_LISTED then break end
    local row = space.silo_row(e)
    rows[i] = {unit_number = row.unit_number, position = row.position, cargo = row.cargo}
    st.silos[e.unit_number] = true
  end
  push({event = "rocket_ready", count = #ready, silos = rows, sweep_s = sweep.seconds(ticks)})
end

-- One check; `d` is watch's storage table (d.space is ours).
function space.check(d, force, surface, push)
  local tick = game.tick
  local st = d.space
  if st == nil then
    st = {last = tick - space.CHECK_TICKS, platforms = {}, silos = {}}
    d.space = st
  end
  if st.pwalk == nil and not sweep.active(st, surface) then
    if tick - st.last < space.CHECK_TICKS then return end
    st.last = tick
    local cur = sweep.cursor(d, st, surface, tick)
    cur.scratch = {ready = {}, fresh = false}
    if try(function() return force.platforms end) ~= nil then
      st.pwalk = sweep.List.new(platform_list(force), tick)
      st.pwalk.scratch = {seen = {}, rows = {}, fresh = false}
    end
  end
  check_silos(d, st, force, surface, tick, push)
  if st.pwalk ~= nil then check_platforms(d, st, force, tick, push) end
end

return space
