-- The machines_down and power_short alerts (watch.lua calls tick). Reads only; it changes
-- nothing (honesty.lua's audit list, item 12).
--
-- machines_down: the force's crafting machines, furnaces, drills, labs, inserters, pumps,
-- boilers and generators (turrets are defences.lua's) that have been in one of REASONS
-- (no_fuel, no_power, low_power, no_minable_resources, low_input_fluid) for STALL_TICKS (2 game
-- minutes) or more, grouped by reason and entity name:
--   {count, oldest_minutes, groups = [{reason, name, count, oldest_minutes, places = [{x, y,
--   count}] (<= 3, 32-tile cells), example = {x, y}}], more_groups?}
-- Raised when a group is new, or its count at least doubled since it was reported; again every
-- REMIND_TICKS while any machine stays down. When none is down any more the state is cleared.
--
-- power_short: an electric network of the force (one pole stands for it) whose consumers got
-- less than they asked for (flow_last_tick.consumption_satisfaction < 1) at every scan for
-- POWER_TICKS (1 minute): {network, satisfaction, demand_w, production_max_w, minutes, position}.
-- Once per network, again every REMIND_TICKS while it lasts; recovery clears it.
--
-- Cost: one find_entities_filtered per CHECK_TICKS (capped at SCAN_CAP entities), then PER_TICK
-- entities read per game tick, whatever the size of the factory (like construction.lua's scan).

local observe = require("scripts.observe")

local machines = {}

machines.TYPES = {"assembling-machine", "furnace", "mining-drill", "lab", "inserter", "pump",
                  "offshore-pump", "boiler", "generator", "electric-pole"}
machines.REASONS = {no_fuel = true, no_power = true, low_power = true,
                    no_minable_resources = true, low_input_fluid = true}
machines.CHECK_TICKS = 600
machines.PER_TICK = 60
machines.SCAN_CAP = 6000
machines.STALL_TICKS = 7200      -- two game minutes
machines.POWER_TICKS = 3600      -- one game minute
machines.REMIND_TICKS = 18000    -- five game minutes
machines.MAX_GROUPS = 6
machines.MAX_NETS = 20
machines.CELL = 32

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

local function key_of(g) return g.reason .. "|" .. g.name end

local function report_machines(st, tick, push)
  local groups, order, total, oldest = {}, {}, 0, 0
  for _, u in pairs(st.units) do
    local age = tick - u.since
    if age >= machines.STALL_TICKS then
      local k = u.reason .. "|" .. u.name
      local g = groups[k]
      if g == nil then
        g = {reason = u.reason, name = u.name, count = 0, oldest = 0, cells = {}, example = u.pos}
        groups[k] = g
        order[#order + 1] = g
      end
      g.count = g.count + 1
      total = total + 1
      g.oldest = math.max(g.oldest, age)
      oldest = math.max(oldest, age)
      if u.pos.x < g.example.x or (u.pos.x == g.example.x and u.pos.y < g.example.y) then
        g.example = u.pos
      end
      local cx = math.floor(u.pos.x / machines.CELL)
      local cy = math.floor(u.pos.y / machines.CELL)
      local ck = cx .. "," .. cy
      local c = g.cells[ck]
      if c == nil then
        c = {x = cx * machines.CELL + machines.CELL / 2, y = cy * machines.CELL + machines.CELL / 2,
             count = 0}
        g.cells[ck] = c
      end
      c.count = c.count + 1
    end
  end
  if total == 0 then st.reported, st.reported_tick = {}, nil; return end
  table.sort(order, function(a, b)
    if a.count ~= b.count then return a.count > b.count end
    return key_of(a) < key_of(b)
  end)
  local fresh, now = false, {}
  for _, g in ipairs(order) do
    local k = key_of(g)
    now[k] = true
    local prev = st.reported[k]
    if prev == nil or g.count >= 2 * prev then fresh = true end
  end
  for k in pairs(st.reported) do
    if not now[k] then st.reported[k] = nil end
  end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= machines.REMIND_TICKS
  if not (fresh or remind) then return end
  st.reported_tick = tick
  local out = {}
  for i = 1, math.min(#order, machines.MAX_GROUPS) do
    local g = order[i]
    st.reported[key_of(g)] = g.count
    local places = {}
    for _, c in pairs(g.cells) do places[#places + 1] = c end
    table.sort(places, function(a, b)
      if a.count ~= b.count then return a.count > b.count end
      if a.x ~= b.x then return a.x < b.x end
      return a.y < b.y
    end)
    while #places > 3 do places[#places] = nil end
    out[i] = {reason = g.reason, name = g.name, count = g.count,
              oldest_minutes = math.floor(g.oldest / 3600), places = places,
              example = {x = r1(g.example.x), y = r1(g.example.y)}}
  end
  local ev = {event = "machines_down", count = total,
              oldest_minutes = math.floor(oldest / 3600), groups = out}
  if #order > #out then ev.more_groups = #order - #out end
  push(ev)
end

local function report_power(st, tick, push, nets)
  local seen = {}
  local n = 0
  for id, pole in pairs(nets) do
    n = n + 1
    if n > machines.MAX_NETS then break end
    local flow = pole.valid and try(function() return pole.electric_network.parent_network.flow_last_tick end)
    if flow and (flow.maximum_consumption or 0) > 0 then
      seen[id] = true
      local s = flow.consumption_satisfaction or 0
      local p = st.power[id]
      if s < 0.999 then
        if p == nil then p = {since = tick}; st.power[id] = p end
        local due = tick - p.since >= machines.POWER_TICKS and
                    (p.reported == nil or tick - p.reported >= machines.REMIND_TICKS)
        if due then
          p.reported = tick
          push({event = "power_short", network = id,
                satisfaction = math.floor(s * 100 + 0.5) / 100,
                demand_w = math.floor(flow.maximum_consumption * 60 + 0.5),
                production_max_w = math.floor((flow.maximum_production or 0) * 60 + 0.5),
                minutes = math.floor((tick - p.since) / 3600),
                position = {x = r1(pole.position.x), y = r1(pole.position.y)}})
        end
      else
        st.power[id] = nil
      end
    end
  end
  for id in pairs(st.power) do
    if not seen[id] then st.power[id] = nil end
  end
end

-- Called every game tick by watch.lua with its storage table `d` (d.machines is ours).
function machines.tick(d, force, surface, push)
  local tick = game.tick
  local st = d.machines
  if st == nil then
    st = {units = {}, last = tick - machines.CHECK_TICKS, reported = {}, power = {}}
    d.machines = st
  end
  if st.scan == nil then
    if tick - st.last < machines.CHECK_TICKS then return end
    st.last = tick
    local list = surface.find_entities_filtered{force = force, type = machines.TYPES}
    local scan = {list = {}, i = 1, seen = {}, nets = {}}
    for _, e in ipairs(list) do
      if #scan.list >= machines.SCAN_CAP then break end
      if e.valid and e.unit_number then scan.list[#scan.list + 1] = e end
    end
    st.scan = scan
  end
  local scan = st.scan
  local last = math.min(scan.i + machines.PER_TICK - 1, #scan.list)
  for i = scan.i, last do
    local e = scan.list[i]
    if e.valid then
      local n = e.unit_number
      if e.type == "electric-pole" then
        local id = try(function() return e.electric_network_id end)
        if id ~= nil and scan.nets[id] == nil then scan.nets[id] = e end
      else
        scan.seen[n] = true
        local reason = observe.status_name(try(function() return e.status end))
        local u = st.units[n]
        if reason == nil or not machines.REASONS[reason] then
          st.units[n] = nil
        elseif u == nil or u.reason ~= reason then
          st.units[n] = {since = tick, reason = reason, name = e.name,
                         pos = {x = e.position.x, y = e.position.y}}
        end
      end
    end
  end
  scan.i = last + 1
  if scan.i <= #scan.list then return end
  for n in pairs(st.units) do
    if not scan.seen[n] then st.units[n] = nil end
  end
  st.scan = nil
  report_machines(st, tick, push)
  report_power(st, tick, push, scan.nets)
end

return machines
