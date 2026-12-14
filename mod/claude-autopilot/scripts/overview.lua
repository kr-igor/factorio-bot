-- ap_overview: the whole factory's production modules at a glance, from what the machine sweep
-- (machines.lua, underused.lua) already keeps; it reads no entity and changes nothing.
--
-- Every assembling machine, furnace, drill and lab the sweep has visited is a unit with its
-- label (recipe, resource or "research"), position and status samples over the last 5-10 game
-- minutes; machines_down's units say which of them are down now (no fuel, no power, ...). A
-- module is the machines of one label within LINK tiles of each other (chained). Per module:
--   {label, machines = {name = count}, count, x1, y1, x2, y2 (the machines' centres, whole
--    tiles), working_pct? (the mean share of samples working, a down machine counting 0; nil
--    while none was sampled), sampled (machines with samples), idle = {state = pct of the
--    samples} (output_full, no_ingredients, ...), missing = {item = samples short of it} (at
--    most 3), down = {reason = count}, module_fill? = {machines (with module slots), full (every
--    slot holds a module), empty (none does)}: only when the force can make modules (a module
--    recipe is enabled) or one of the group's machines holds any, so early-game groups carry
--    nothing}, ore_minutes? (a mining module: game minutes of ore left at the measured rate,
--    when under ORE_MINUTES: depletion.lua)
-- worst first (machines x idle share, then size), at most MAX_GROUPS (groups_total counts all);
-- with sweep_s (the last sweep's duration) and tick. `swept` is false before any sweep.

local sweep = require("scripts.sweep")

local overview = {}

overview.LINK = 10
overview.MAX_GROUPS = 40
overview.MAX_MISSING = 3
overview.ORE_MINUTES = 60   -- a mining module shows ore_minutes under this (depletion.lua's figures)

local function add(t, k, v) t[k] = (t[k] or 0) + v end

-- Every machines state of the watcher (the home surface's and the other surfaces').
local function states()
  local d = storage.watch
  local out = {}
  if d == nil then return out end
  if d.machines then out[#out + 1] = d.machines end
  for _, x in pairs(d.by_surface or {}) do
    if x.machines then out[#out + 1] = x.machines end
  end
  return out
end

local function find(parent, i)
  while parent[i] ~= i do
    parent[i] = parent[parent[i]]
    i = parent[i]
  end
  return i
end

-- Units of one label chained into modules: lists of units (depletion.lua groups drills by it too).
local function cluster(list)
  local link = overview.LINK
  local parent, cells = {}, {}
  for i, u in ipairs(list) do
    parent[i] = i
    local cx, cy = math.floor(u.pos.x / link), math.floor(u.pos.y / link)
    u._cx, u._cy = cx, cy
    local k = cx .. ":" .. cy
    cells[k] = cells[k] or {}
    table.insert(cells[k], i)
  end
  for i, u in ipairs(list) do
    for dx = -1, 1 do
      for dy = -1, 1 do
        for _, j in ipairs(cells[(u._cx + dx) .. ":" .. (u._cy + dy)] or {}) do
          if j > i then
            local v = list[j]
            if math.abs(u.pos.x - v.pos.x) <= link and math.abs(u.pos.y - v.pos.y) <= link then
              local a, b = find(parent, i), find(parent, j)
              if a ~= b then parent[b] = a end
            end
          end
        end
      end
    end
  end
  local groups, order = {}, {}
  for i, u in ipairs(list) do
    u._cx, u._cy = nil, nil
    local r = find(parent, i)
    if groups[r] == nil then
      groups[r] = {}
      order[#order + 1] = r
    end
    table.insert(groups[r], u)
  end
  local out = {}
  for _, r in ipairs(order) do out[#out + 1] = groups[r] end
  return out
end

overview.cluster = cluster

local function summary(label, units, modules_known)
  local g = {label = label, machines = {}, count = #units, sampled = 0}
  local mf = {machines = 0, full = 0, empty = 0}
  local idle, miss, down = {}, {}, {}
  local share_sum, known, samples = 0, 0, 0
  local x1, y1, x2, y2
  for _, u in ipairs(units) do
    add(g.machines, u.name, 1)
    if (u.ms or 0) > 0 then
      mf.machines = mf.machines + 1
      if (u.mf or 0) >= u.ms then mf.full = mf.full + 1 end
      if (u.mf or 0) == 0 then mf.empty = mf.empty + 1 end
    end
    local x, y = u.pos.x, u.pos.y
    x1 = x1 and math.min(x1, x) or x
    y1 = y1 and math.min(y1, y) or y
    x2 = x2 and math.max(x2, x) or x
    y2 = y2 and math.max(y2, y) or y
    local t, w = (u.t0 or 0) + (u.t1 or 0), (u.w0 or 0) + (u.w1 or 0)
    if u.down then
      add(down, u.down, 1)
      share_sum, known = share_sum, known + 1
    elseif t > 0 then
      share_sum, known = share_sum + w / t, known + 1
    end
    if t > 0 then
      g.sampled = g.sampled + 1
      samples = samples + t
      for _, tb in ipairs({u.i0 or {}, u.i1 or {}}) do for s, c in pairs(tb) do add(idle, s, c) end end
      for _, tb in ipairs({u.m0 or {}, u.m1 or {}}) do for s, c in pairs(tb) do add(miss, s, c) end end
    end
  end
  g.x1, g.y1 = math.floor(x1), math.floor(y1)
  g.x2, g.y2 = math.floor(x2 + 0.5), math.floor(y2 + 0.5)
  if known > 0 then g.working_pct = math.floor(share_sum / known * 100 + 0.5) end
  if samples > 0 then
    g.idle = {}
    for s, c in pairs(idle) do
      local pct = math.floor(c / samples * 100 + 0.5)
      if pct > 0 then g.idle[s] = pct end
    end
  end
  local ranked = {}
  for item, c in pairs(miss) do ranked[#ranked + 1] = {item, c} end
  table.sort(ranked, function(a, b)
    if a[2] ~= b[2] then return a[2] > b[2] end
    return a[1] < b[1]
  end)
  if #ranked > 0 then
    g.missing = {}
    for i = 1, math.min(#ranked, overview.MAX_MISSING) do g.missing[ranked[i][1]] = ranked[i][2] end
  end
  if next(down) ~= nil then g.down = down end
  if mf.machines > 0 and (modules_known or mf.empty < mf.machines) then g.module_fill = mf end
  -- ore left under a mining module at its measured rate (depletion.lua's reads), when it is short
  local ore, rate = 0, 0
  for _, u in ipairs(units) do
    if u.ore ~= nil then
      ore = ore + (u.ore.amt or 0)
      rate = rate + (u.ore.rate or 0)
    end
  end
  if rate > 0 and ore / rate / 3600 < overview.ORE_MINUTES then
    g.ore_minutes = math.floor(ore / rate / 3600)
  end
  g._lost = g.count * (1 - (g.working_pct or 100) / 100)
  return g
end

-- Can `force` make any module yet (a module item's recipe enabled)?
local function modules_known(force)
  if force == nil then return false end
  local ok, list = pcall(function()
    return prototypes.get_item_filtered{{filter = "type", type = "module"}}
  end)
  if not ok or list == nil then return false end
  for name, _ in pairs(list) do
    local r = force.recipes[name]
    if r ~= nil and r.enabled then return true end
  end
  return false
end

-- The modules on `surface` (`force`: the run's, for module_fill).
function overview.read(surface, force)
  local known = modules_known(force)
  local idx = sweep.index(surface)
  local by_label, labels = {}, {}
  local swept, sweep_ticks = false, nil
  for _, st in ipairs(states()) do
    if st.sweep_ticks then
      swept = true
      sweep_ticks = math.max(sweep_ticks or 0, st.sweep_ticks)
    end
    local down_units = st.units or {}
    local ore_units = (st.ore or {}).units or {}
    for n, u in pairs((st.under or {}).units or {}) do
      if (u.s == nil or u.s == idx) and u.label and u.pos then
        local dn = down_units[n]
        local row = {name = u.name, pos = u.pos, t0 = u.t0, t1 = u.t1, w0 = u.w0, w1 = u.w1,
                     i0 = u.i0, i1 = u.i1, m0 = u.m0, m1 = u.m1, ms = u.ms, mf = u.mf,
                     down = dn and (dn.s == nil or dn.s == idx) and dn.reason or nil, n = n,
                     ore = ore_units[n]}
        if by_label[u.label] == nil then
          by_label[u.label] = {}
          labels[#labels + 1] = u.label
        end
        table.insert(by_label[u.label], row)
      end
    end
  end
  table.sort(labels)
  local groups = {}
  for _, label in ipairs(labels) do
    local list = by_label[label]
    table.sort(list, function(a, b) return a.n < b.n end)
    for _, units in ipairs(cluster(list)) do groups[#groups + 1] = summary(label, units, known) end
  end
  table.sort(groups, function(a, b)
    if a._lost ~= b._lost then return a._lost > b._lost end
    if a.count ~= b.count then return a.count > b.count end
    if a.label ~= b.label then return a.label < b.label end
    if a.y1 ~= b.y1 then return a.y1 < b.y1 end
    return a.x1 < b.x1
  end)
  local total = #groups
  for i = #groups, overview.MAX_GROUPS + 1, -1 do groups[i] = nil end
  for _, g in ipairs(groups) do g._lost = nil end
  return {groups = groups, groups_total = total, swept = swept, surface = surface.name,
          sweep_s = sweep_ticks and sweep.seconds(sweep_ticks) or nil, tick = game.tick}
end

return overview
