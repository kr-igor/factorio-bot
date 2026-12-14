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
-- Cost and coverage: scripts/sweep.lua's chunk cursor: a sweep starts every CHECK_TICKS (or right
-- after the last one ended, when it took longer), reading PER_TICK entities per game tick, so
-- every machine of any factory is visited (no entity cap) and a sweep lasts as long as the
-- factory is big. Thresholds use each machine's own first-seen tick (u.since). Each alert carries
-- sweep_s, the duration of the last sweep: the alert is late by at most STALL_TICKS plus that.

local observe = require("scripts.observe")
local sweep = require("scripts.sweep")
local underused = require("scripts.underused")
local outdated = require("scripts.outdated")
local depletion = require("scripts.depletion")

local machines = {}

machines.TYPES = {"assembling-machine", "furnace", "mining-drill", "lab", "inserter", "pump",
                  "offshore-pump", "boiler", "generator", "electric-pole"}
machines.REASONS = {no_fuel = true, no_power = true, low_power = true,
                    no_minable_resources = true, low_input_fluid = true}
machines.CHECK_TICKS = 600
machines.PER_TICK = 15
machines.STALL_TICKS = 7200      -- two game minutes
machines.POWER_TICKS = 3600      -- one game minute
machines.REMIND_TICKS = 18000    -- five game minutes
machines.MAX_GROUPS = 6
machines.MAX_NETS = 20          -- power_short events per sweep (every network is checked)
machines.CELL = 32
local UNDER_TYPES = {["assembling-machine"] = true, furnace = true, ["mining-drill"] = true, lab = true}

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

local function key_of(g) return g.reason .. "|" .. g.name end

-- Adds a unit down for STALL_TICKS or more to the sweep's tally (done as the sweep visits it, so
-- the report at the end of the sweep reads groups, not every down machine of the factory).
local function tally(acc, u, tick)
  local age = tick - u.since
  if age < machines.STALL_TICKS then return end
  local k = u.key
  if k == nil then k = u.reason .. "|" .. u.name; u.key = k end
  local g = acc.groups[k]
  if g == nil then
    g = {reason = u.reason, name = u.name, count = 0, oldest = 0, cells = {}, example = u.pos}
    acc.groups[k] = g
    acc.order[#acc.order + 1] = g
  end
  g.count = g.count + 1
  acc.total = acc.total + 1
  g.oldest = math.max(g.oldest, age)
  acc.oldest = math.max(acc.oldest, age)
  if u.pos.x < g.example.x or (u.pos.x == g.example.x and u.pos.y < g.example.y) then
    g.example = u.pos
  end
  local cx = math.floor(u.pos.x / machines.CELL)
  local cy = math.floor(u.pos.y / machines.CELL)
  local ck = cx * 65536 + cy   -- (a number key: no string made per visit)
  local c = g.cells[ck]
  if c == nil then
    c = {x = cx * machines.CELL + machines.CELL / 2, y = cy * machines.CELL + machines.CELL / 2,
         count = 0}
    g.cells[ck] = c
  end
  c.count = c.count + 1
end

local function report_machines(st, tick, push, acc)
  local order, total, oldest = acc.order, acc.total, acc.oldest
  if total == 0 then st.reported, st.reported_tick, st.last_counts = {}, nil, {}; return end
  table.sort(order, function(a, b)
    if a.count ~= b.count then return a.count > b.count end
    return key_of(a) < key_of(b)
  end)
  -- A group is news once its count is the same as at the previous sweep: machines reach the
  -- threshold at different visits of a long sweep, so a count still growing is not settled yet.
  local fresh, now, counts = false, {}, {}
  local last = st.last_counts or {}
  for _, g in ipairs(order) do
    local k = key_of(g)
    now[k] = true
    counts[k] = g.count
    local prev = st.reported[k]
    if last[k] == g.count and (prev == nil or g.count >= 2 * prev) then fresh = true end
  end
  st.last_counts = counts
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
  local ev = {event = "machines_down", count = total, sweep_s = sweep.seconds(st.sweep_ticks),
              oldest_minutes = math.floor(oldest / 3600), groups = out}
  if #order > #out then ev.more_groups = #order - #out end
  push(ev)
end

local function report_power(st, tick, push, nets)
  local seen = {}
  local n = 0
  for id, pole in pairs(nets) do
    local flow = pole.valid and try(function() return pole.electric_network.parent_network.flow_last_tick end)
    if flow and (flow.maximum_consumption or 0) > 0 then
      seen[id] = true
      local s = flow.consumption_satisfaction or 0
      local p = st.power[id]
      if s < 0.999 then
        if p == nil then p = {since = tick}; st.power[id] = p end
        local due = tick - p.since >= machines.POWER_TICKS and
                    (p.reported == nil or tick - p.reported >= machines.REMIND_TICKS)
        if due and n < machines.MAX_NETS then
          n = n + 1
          p.reported = tick
          push({event = "power_short", network = id,
                satisfaction = math.floor(s * 100 + 0.5) / 100,
                demand_w = math.floor(flow.maximum_consumption * 60 + 0.5),
                production_max_w = math.floor((flow.maximum_production or 0) * 60 + 0.5),
                minutes = math.floor((tick - p.since) / 3600),
                sweep_s = sweep.seconds(st.sweep_ticks),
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
    st = {units = {}, lasts = {}, reported = {}, power = {}}
    d.machines = st
  end
  st.under = st.under or underused.new_state()
  st.ore = st.ore or depletion.new_state()
  local cur
  if not sweep.active(st, surface) then
    local last = st.lasts[sweep.index(surface)]
    if last ~= nil and tick - last < machines.CHECK_TICKS then return end
    st.lasts[sweep.index(surface)] = tick
    cur = sweep.cursor(d, st, surface, tick)
    cur.scratch = {no = sweep.stamp(st), nets = {}, uacc = underused.new_acc(),
                   acc = {groups = {}, order = {}, total = 0, oldest = 0},
                   oacc = outdated.new_acc()}
  else
    cur = st.cursors[sweep.index(surface)]
  end
  local function find(area)
    return surface.find_entities_filtered{force = force, type = machines.TYPES, area = area}
  end
  local batch, done, ticks = sweep.next(st, surface, cur, find, machines.PER_TICK, tick)
  local sc = cur.scratch
  for _, e in ipairs(batch) do
    if e.valid then
      local n = e.unit_number
      if e.type == "electric-pole" then
        local id = try(function() return e.electric_network_id end)
        if id ~= nil and sc.nets[id] == nil then sc.nets[id] = e end
      elseif n ~= nil then
        outdated.visit(sc.oacc, e)
        local reason = observe.status_name(try(function() return e.status end))
        if UNDER_TYPES[e.type] then
          underused.visit(st.under, sc.uacc, e, reason, tick, sc.no, sweep.index(surface))
        end
        if e.type == "mining-drill" then
          depletion.visit(st.ore, e, reason, tick, sc.no, sweep.index(surface), surface)
        end
        local u = st.units[n]
        if reason == nil or not machines.REASONS[reason] then
          st.units[n] = nil
        else
          if u == nil or u.reason ~= reason then
            u = {since = tick, reason = reason, name = e.name, s = sweep.index(surface),
                 pos = {x = e.position.x, y = e.position.y}}
            st.units[n] = u
          end
          u.sw = sc.no
          tally(sc.acc, u, tick)
        end
      end
    end
  end
  if not done then return end
  sweep.prune(st.units, sc.no, sweep.index(surface))
  st.sweep_ticks = ticks
  sweep.prune(st.under.units, sc.no, sweep.index(surface))
  report_machines(st, tick, push, sc.acc)
  underused.report(st.under, tick, push, sc.uacc, ticks)
  outdated.report(st, tick, push, sc.oacc, force)
  depletion.report(st.ore, tick, push, sc.no, sweep.index(surface), surface, ticks)
  report_power(st, tick, push, sc.nets)
end

return machines
