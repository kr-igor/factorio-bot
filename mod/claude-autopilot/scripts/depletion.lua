-- The resources_low alert: drills whose ore runs out soon, with the nearest charted patches of the
-- same ore no drill works yet (machines.lua's sweep calls visit for each mining drill and report
-- at the end of a sweep). Reads only; it changes nothing.
--
-- Ore left: a drill's mining area is read (the resource entities of its ore in mining_area) at
-- most every REFRESH_TICKS, and at most REFRESH_PER_TICK drills per game tick; a tile under k
-- drills' areas counts 1/k to each, so a group's sum is the ore under it, each tile once.
-- Rate: measured, not computed: the drop of that sum between two reads over the ticks between
-- them (mining productivity, modules, quality and the big drill's drain all included; a drill
-- that waits on a full belt mines nothing). Two reads with a different neighbour count are not
-- compared (a drill placed or removed next to it changes the split). Smoothed: the mean of the
-- last rate and the new one. Infinite resources (crude oil and the like) never run dry: skipped.
--
-- Groups: the drills of one ore chained within overview.LINK tiles (overview's modules). At the
-- end of a sweep a group with a measured rate gets minutes = ore left / rate; under each of
-- WARN_MINUTES (30, then 10) it raises once:
--   {event = "resources_low", resource, drills, position (centre), bbox = {x1, y1, x2, y2},
--    ore_left, minutes_left, per_min, patches? = [{position, amount, tiles, distance}] (<= 3,
--    nearest first: charted patches of the ore no drill of the force stands on; none: a note
--    says why), sweep_s}
-- Dry drills: a drill with no ore left (no_minable_resources) counts as dry, also one that was
-- dry when first seen (it joins the nearest group within DRY_LINK tiles). A group with at least
-- DRY_SHARE of its drills dry (and DRY_MIN of them) is raised at stage 1 (2 from twice that
-- share) whatever its minutes: the drills still mining may last long, but output has already
-- fallen. The event then carries dry_drills; minutes_left is left out while no rate is known.
-- The stage is kept per drill, so a group that splits or grows is not raised again for the
-- same stage; it is forgotten when the group's minutes rise above REARM_MINUTES (new drills on
-- a fresh part, a patch read again). Patches come from watch.lua's chart scan (honesty: what
-- the force has charted, amounts as of the last time a chunk was charted), which covers the
-- home surface and the planets the character landed on; elsewhere the note says to read the map.

local sweep = require("scripts.sweep")
local overview = require("scripts.overview")

local depletion = {}

depletion.REFRESH_TICKS = 7200      -- two game minutes between two reads of a drill's ore
depletion.REFRESH_PER_TICK = 2
depletion.WARN_MINUTES = {30, 10}
depletion.REARM_MINUTES = 45
depletion.SHOW_MINUTES = 60         -- overview's mining modules show the minutes under this
depletion.REACH = 7                 -- the widest drill radius (big mining drill 6.49), rounded up
depletion.MAX_EVENTS = 4            -- events per sweep
depletion.PATCHES = 3
depletion.CHUNK = 32
depletion.DRY_SHARE = 0.25
depletion.DRY_MIN = 2
depletion.DRY_LINK = 12

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

function depletion.new_state() return {units = {}} end

local function corners(a)
  local lt, rb = a.left_top or a[1], a.right_bottom or a[2]
  return lt.x or lt[1], lt.y or lt[2], rb.x or rb[1], rb.y or rb[2]
end

-- The ore of `name` under drill `e`, each tile split among the drills whose areas cover it; the
-- count of those neighbours; the position of one tile (for the patch it is on).
local function read_ore(e, name, surface)
  local area = e.mining_area
  local x1, y1, x2, y2 = corners(area)
  local res = surface.find_entities_filtered{area = {{x1, y1}, {x2, y2}}, type = "resource",
                                             name = name}
  local R = depletion.REACH
  local near = surface.find_entities_filtered{area = {{x1 - R, y1 - R}, {x2 + R, y2 + R}},
                                              type = "mining-drill", force = e.force}
  local others = {}
  for _, o in ipairs(near) do
    if o.valid and o.unit_number ~= e.unit_number then
      local a = try(function() return o.mining_area end)
      if a ~= nil then
        local a1, b1, a2, b2 = corners(a)
        if a1 < x2 and a2 > x1 and b1 < y2 and b2 > y1 then others[#others + 1] = {a1, b1, a2, b2} end
      end
    end
  end
  local sum, tile = 0, nil
  for _, r in ipairs(res) do
    if r.valid then
      local p = r.position
      local k = 1
      for _, a in ipairs(others) do
        if p.x >= a[1] and p.x <= a[3] and p.y >= a[2] and p.y <= a[4] then k = k + 1 end
      end
      sum = sum + (r.amount or 0) / k
      tile = tile or {x = p.x, y = p.y}
    end
  end
  return sum, #others, tile
end

-- One sweep visit of mining drill `e` (status name `reason`); `no` the sweep's stamp.
function depletion.visit(st, e, reason, tick, no, sidx, surface)
  local n = e.unit_number
  if n == nil then return end
  local u = st.units[n]
  local target = try(function() return e.mining_target end)
  if target == nil then
    if u ~= nil then
      u.sw = no
      if reason == "no_minable_resources" then u.amt, u.rate, u.dry = 0, 0, true end
    elseif reason == "no_minable_resources" then  -- dry when first seen: its ore is unknown
      st.units[n] = {s = sidx, pos = {x = e.position.x, y = e.position.y}, amt = 0, rate = 0,
                     dry = true, sw = no}
    end
    return
  end
  if try(function() return target.prototype.infinite_resource end) then
    st.units[n] = nil
    return
  end
  local name = target.name
  if u == nil or u.res ~= name then
    u = {s = sidx, res = name, pos = {x = e.position.x, y = e.position.y}}
    st.units[n] = u
  end
  u.sw = no
  u.dry = nil
  if u.at ~= nil and tick - u.at < depletion.REFRESH_TICKS then return end
  if st.budget_tick ~= tick then st.budget_tick, st.budget_n = tick, 0 end
  if st.budget_n >= depletion.REFRESH_PER_TICK then return end  -- the next sweep reads it
  st.budget_n = st.budget_n + 1
  local ok, amt, nb, tile = pcall(read_ore, e, name, surface)
  if not ok then return end
  if u.at ~= nil and u.nb == nb and tick > u.at then
    local r = math.max(0, (u.amt - amt) / (tick - u.at))
    u.rate = u.rate and (u.rate + r) / 2 or r
  end
  u.amt, u.at, u.nb = amt, tick, nb
  if tile ~= nil then u.tile = tile end
end

-- {ore, rate (per tick), minutes?} of a list of units (minutes nil while no rate is measured).
function depletion.estimate(units)
  local amt, rate, known = 0, 0, 0
  for _, u in ipairs(units) do
    amt = amt + (u.amt or 0)
    if u.rate ~= nil then rate, known = rate + u.rate, known + 1 end
  end
  local minutes = nil
  if known > 0 and rate > 0 then minutes = amt / rate / 3600 end
  return amt, rate, minutes
end

local function stage_of(minutes)
  local s = 0
  for i, m in ipairs(depletion.WARN_MINUTES) do
    if minutes < m then s = i end
  end
  return s
end

local function chunk_key(name, p)
  local C = depletion.CHUNK
  return name .. "|" .. math.floor(p.x / C) .. "," .. math.floor(p.y / C)
end

-- The nearest charted patches of `name` from `centre` no drill stands on (watch.lua's chart
-- scan of the home surface), or nil when this surface has none tracked.
-- The chart scan's state of `surface` (watch.lua: the home's, or a landed planet's), or nil.
local function scan_of(surface)
  local w = storage.watch
  if w == nil then return nil end
  if w.home == surface.name then return w end
  return w.scans and w.scans[surface.name] or nil
end

local function untouched(name, centre, surface, mined)
  local w = scan_of(surface)
  if w == nil or w.patches == nil then return nil end
  local list = {}
  for id, p in pairs(w.patches) do
    if p.name == name and (p.count or 0) > 0 and (p.amount or 0) > 0 and not mined[id] then
      local x, y = p.sx / p.count, p.sy / p.count
      local dx, dy = x - centre.x, y - centre.y
      list[#list + 1] = {position = {x = r1(x), y = r1(y)}, amount = math.floor(p.amount),
                         tiles = p.count, distance = math.floor(math.sqrt(dx * dx + dy * dy) + 0.5)}
    end
  end
  table.sort(list, function(a, b)
    if a.distance ~= b.distance then return a.distance < b.distance end
    return a.amount > b.amount
  end)
  for i = #list, depletion.PATCHES + 1, -1 do list[i] = nil end
  return list
end

-- End of a sweep of surface `sidx`: drop the drills it did not visit, then raise the alert.
function depletion.report(st, tick, push, no, sidx, surface, sweep_ticks)
  sweep.prune(st.units, no, sidx)
  local by, names = {}, {}
  local mined = {}
  local w = scan_of(surface)
  local cp = w and w.chunk_patch or nil
  local orphans = {}
  for _, u in pairs(st.units) do
    if (u.s == nil or u.s == sidx) and u.res == nil then orphans[#orphans + 1] = u end
  end
  for _, o in ipairs(orphans) do  -- a drill dry when first seen takes its nearest neighbour's ore
    local best, bd = nil, depletion.DRY_LINK * depletion.DRY_LINK
    for _, u in pairs(st.units) do
      if u.res ~= nil and (u.s == nil or u.s == sidx) then
        local dx, dy = u.pos.x - o.pos.x, u.pos.y - o.pos.y
        if dx * dx + dy * dy <= bd then best, bd = u, dx * dx + dy * dy end
      end
    end
    if best ~= nil then o.res = best.res end
  end
  for _, u in pairs(st.units) do
    if (u.s == nil or u.s == sidx) and u.res ~= nil then
      if by[u.res] == nil then by[u.res] = {}; names[#names + 1] = u.res end
      table.insert(by[u.res], u)
      if cp ~= nil then
        for _, p in ipairs({u.tile or u.pos, u.pos}) do
          local id = cp[chunk_key(u.res, p)]
          if id ~= nil then mined[id] = true end
        end
      end
    end
  end
  table.sort(names)
  local raised = 0
  for _, name in ipairs(names) do
    local list = by[name]
    table.sort(list, function(a, b)
      if a.pos.x ~= b.pos.x then return a.pos.x < b.pos.x end
      return a.pos.y < b.pos.y
    end)
    for _, units in ipairs(overview.cluster(list)) do
      local amt, rate, minutes = depletion.estimate(units)
      local dry, unread = 0, 0
      for _, u in ipairs(units) do
        if u.dry then dry = dry + 1 elseif u.amt == nil then unread = unread + 1 end
      end
      local share = dry / #units
      local dry_stage = 0
      if dry >= depletion.DRY_MIN and share >= depletion.DRY_SHARE then
        dry_stage = share >= 2 * depletion.DRY_SHARE and 2 or 1
      end
      if unread == 0 and (minutes ~= nil or dry_stage > 0) then  -- judged once every drill is read
        local stage, warned = math.max(minutes and stage_of(minutes) or 0, dry_stage), 0
        for _, u in ipairs(units) do warned = math.max(warned, u.warned or 0) end
        if (minutes == nil or minutes > depletion.REARM_MINUTES) and dry_stage == 0 then
          for _, u in ipairs(units) do u.warned = nil end
        elseif stage > warned and raised < depletion.MAX_EVENTS then
          raised = raised + 1
          for _, u in ipairs(units) do u.warned = stage end
          local x1, y1, x2, y2
          for _, u in ipairs(units) do
            x1 = x1 and math.min(x1, u.pos.x) or u.pos.x
            y1 = y1 and math.min(y1, u.pos.y) or u.pos.y
            x2 = x2 and math.max(x2, u.pos.x) or u.pos.x
            y2 = y2 and math.max(y2, u.pos.y) or u.pos.y
          end
          local centre = {x = r1((x1 + x2) / 2), y = r1((y1 + y2) / 2)}
          local ev = {event = "resources_low", resource = name, drills = #units, position = centre,
                      bbox = {x1 = math.floor(x1), y1 = math.floor(y1), x2 = math.floor(x2 + 0.5),
                              y2 = math.floor(y2 + 0.5)},
                      ore_left = math.floor(amt), minutes_left = minutes and math.floor(minutes),
                      per_min = math.floor(rate * 3600 + 0.5), sweep_s = sweep.seconds(sweep_ticks)}
          if dry > 0 then ev.dry_drills = dry end
          local patches = untouched(name, centre, surface, mined)
          if patches == nil then
            ev.note = "patches of this surface are not tracked: read map's resources"
          elseif #patches == 0 then
            ev.note = "no untouched charted patch of this ore: chart more land"
          else
            ev.patches = patches
          end
          push(ev)
        end
      end
    end
  end
end

return depletion
