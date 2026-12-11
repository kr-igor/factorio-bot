-- The defences_low alert (watch.lua calls check): turrets of the run's force whose supply is
-- empty or low. Reads only; it changes nothing (honesty.lua's audit list, item 12).
--
-- Defences are found by entity TYPE, never by a name list: every turret-family type the
-- force can own, whatever the prototype (base, Space Age, modded). Each kind is read the way
-- the game defines its supply:
--   ammo-turret, artillery-turret  the ammo inventory (turret_ammo / artillery_turret_ammo): items
--                       held against FULL, the smaller of the prototype's automated_ammo_count (the
--                       level the game's inserters keep it at) and what its slots hold (slots *
--                       stack size).
--   fluid-turret        the fluidbox: fluid amount against capacity.
--   electric-turret     the energy buffer against the prototype's buffer capacity; a turret on
--                       no electric network at all is empty (nothing refills it).
-- level = held / full (0..1). LOW below LOW_FRAC; once low it counts as low until it is back at
-- OK_FRAC (a refill that barely lifts it is not a recovery). A defence is reported only after
-- CONFIRM_CHECKS checks in a row (CHECK_TICKS apart) found it low, so a passing dip is not news.
--
-- defences_low: {count (all low), empty, groups = [{place (centre of the 32-tile cell), count,
-- empty, kind = {name, type}, worst = [{position, have, full, unit, no_network?}] (<= MAX_WORST,
-- lowest first), needs = {ammo?|fluids? = [item / fluid names the prototype accepts], power?}}],
-- more_groups?}. Fired when a defence newly confirmed low is not yet reported, and again after
-- REMIND_TICKS while any stays low.

local defences = {}

defences.TYPES = {"ammo-turret", "fluid-turret", "electric-turret", "artillery-turret"}
defences.CHECK_TICKS = 600
defences.CONFIRM_CHECKS = 2
defences.LOW_FRAC = 0.25
defences.OK_FRAC = 0.5
defences.REMIND_TICKS = 18000
defences.MAX_GROUPS = 5
defences.MAX_WORST = 3
defences.MAX_NEEDS = 6
defences.CELL = 32

local cache = {}  -- prototype name -> needs (a cache of prototype reads only)

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function ammo_wanted(proto)
  local ap = try(function() return proto.attack_parameters end)
  local cats = ap and try(function() return ap.ammo_categories end)
  if cats == nil and ap then
    local one = try(function() return ap.ammo_category end)
    if one then cats = {one} end
  end
  local want = {}
  for _, c in pairs(cats or {}) do want[type(c) == "table" and c.name or c] = true end
  return want
end

local function ammo_items(proto)
  local want = ammo_wanted(proto)
  local items = {}
  for iname, item in pairs(prototypes.item) do
    local cat = item.type == "ammo" and try(function() return item.ammo_category end)
    if cat and want[cat.name or cat] and not try(function() return item.hidden end) then
      items[#items + 1] = iname
    end
  end
  table.sort(items)
  return items
end

-- What the prototype accepts: {ammo = [...]} | {fluids = [...]} | {power = true}.
local function needs_of(e)
  local hit = cache[e.name]
  if hit ~= nil then return hit end
  local proto = e.prototype
  local out = {}
  if e.type == "ammo-turret" or e.type == "artillery-turret" then
    local items = ammo_items(proto)
    while #items > defences.MAX_NEEDS do items[#items] = nil end
    out.ammo = items
  elseif e.type == "fluid-turret" then
    local ap = try(function() return proto.attack_parameters end)
    local fl = ap and try(function() return ap.fluids end)
    local names = {}
    for _, f in pairs(fl or {}) do names[#names + 1] = f.type or f.name end
    if #names == 0 then
      local fbp = try(function() return proto.fluidbox_prototypes end)
      for _, p in pairs(fbp or {}) do
        local f = try(function() return p.filter end)
        if f then names[#names + 1] = f.name or f end
      end
    end
    table.sort(names)
    out.fluids = names
  else
    out.power = true
  end
  cache[e.name] = out
  return out
end

local function slots_full(e, inv, ammo_name)
  local item = ammo_name and prototypes.item[ammo_name]
  local size = item and item.stack_size or 1
  local holds = (try(function() return #inv end) or 1) * size
  local auto = try(function() return e.prototype.automated_ammo_count end)
  if type(auto) == "number" and auto > 0 then return math.min(auto, holds) end
  return holds
end

-- {have, full, unit, no_network?} for one defence, or nil when it cannot be read.
local function supply_of(e)
  local t = e.type
  if t == "ammo-turret" or t == "artillery-turret" then
    local idx = t == "ammo-turret" and defines.inventory.turret_ammo
                or defines.inventory.artillery_turret_ammo
    local inv = try(function() return e.get_inventory(idx) end)
    if inv == nil then return nil end
    local have, name = 0, nil
    for _, s in pairs(inv.get_contents() or {}) do
      have = have + s.count
      name = name or s.name
    end
    if name == nil then name = ammo_items(e.prototype)[1] end  -- empty: a slot of what it takes
    return {have = have, full = slots_full(e, inv, name), unit = "ammo"}
  elseif t == "fluid-turret" then
    local fb = try(function() return e.fluidbox end)
    if fb == nil then return nil end
    local have, cap = 0, 0
    for i = 1, #fb do
      cap = cap + (try(function() return fb.get_capacity(i) end) or 0)
      local f = fb[i]
      if f then have = have + f.amount end
    end
    if cap <= 0 then return nil end
    return {have = r2(have), full = r2(cap), unit = "fluid"}
  elseif t == "electric-turret" then
    local src = try(function() return e.prototype.electric_energy_source_prototype end)
    local cap = src and try(function() return src.buffer_capacity end)
    if type(cap) ~= "number" or cap <= 0 then return nil end
    local have = try(function() return e.energy end) or 0
    local net = try(function() return e.electric_network_id end)
    if net == nil then return {have = 0, full = cap, unit = "J", no_network = true} end
    return {have = math.floor(have), full = math.floor(cap), unit = "J"}
  end
  return nil
end

local function level_of(s)
  if s.no_network then return 0 end
  return math.min(1, s.have / s.full)
end

local function build(rows)
  local groups, order = {}, {}
  local empty = 0
  for _, r in ipairs(rows) do
    local cx = math.floor(r.e.position.x / defences.CELL)
    local cy = math.floor(r.e.position.y / defences.CELL)
    local key = r.e.name .. "|" .. cx .. "," .. cy
    local g = groups[key]
    if g == nil then
      g = {place = {x = cx * defences.CELL + defences.CELL / 2,
                    y = cy * defences.CELL + defences.CELL / 2},
           count = 0, empty = 0, kind = {name = r.e.name, type = r.e.type}, rows = {}}
      groups[key] = g
      order[#order + 1] = g
    end
    g.count = g.count + 1
    if r.level <= 0 then g.empty = g.empty + 1; empty = empty + 1 end
    g.rows[#g.rows + 1] = r
  end
  table.sort(order, function(a, b)
    if a.empty ~= b.empty then return a.empty > b.empty end
    if a.count ~= b.count then return a.count > b.count end
    return a.kind.name < b.kind.name
  end)
  local out = {}
  for i = 1, math.min(#order, defences.MAX_GROUPS) do
    local g = order[i]
    table.sort(g.rows, function(a, b) return a.level < b.level end)
    local worst = {}
    for j = 1, math.min(#g.rows, defences.MAX_WORST) do
      local r = g.rows[j]
      worst[j] = {position = {x = r2(r.e.position.x), y = r2(r.e.position.y)},
                  have = r.s.have, full = r.s.full, unit = r.s.unit,
                  no_network = r.s.no_network or nil}
    end
    out[i] = {place = g.place, count = g.count, empty = g.empty, kind = g.kind, worst = worst,
              needs = needs_of(g.rows[1].e)}
  end
  local ev = {event = "defences_low", count = #rows, empty = empty, groups = out}
  if #order > #out then ev.more_groups = #order - #out end
  return ev
end

function defences.reset_cache() cache = {} end

-- One check; `d` is watch's storage table (d.defence is ours).
function defences.check(d, force, surface, push)
  local tick = game.tick
  local st = d.defence
  if st == nil then
    st = {units = {}, last = tick - defences.CHECK_TICKS}
    d.defence = st
  end
  if tick - st.last < defences.CHECK_TICKS then return end
  st.last = tick
  local found = surface.find_entities_filtered{force = force, type = defences.TYPES}
  local seen, rows, fresh = {}, {}, false
  for _, e in ipairs(found) do
    if e.valid and e.unit_number then
      seen[e.unit_number] = true
      local s = supply_of(e)
      if s ~= nil then
        local level = level_of(s)
        local u = st.units[e.unit_number]
        if u == nil then u = {checks = 0, low = false}; st.units[e.unit_number] = u end
        if u.low then
          if level >= defences.OK_FRAC then u.low, u.checks, u.reported = false, 0, nil end
        elseif level < defences.LOW_FRAC then
          u.low = true
        end
        if u.low then u.checks = u.checks + 1 end
        if u.low and u.checks >= defences.CONFIRM_CHECKS then
          rows[#rows + 1] = {e = e, s = s, level = level}
          if not u.reported then fresh = true end
        end
      end
    end
  end
  for n in pairs(st.units) do
    if not seen[n] then st.units[n] = nil end
  end
  if #rows == 0 then st.reported_tick = nil return end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= defences.REMIND_TICKS
  if not (fresh or remind) then return end
  st.reported_tick = tick
  for _, r in ipairs(rows) do st.units[r.e.unit_number].reported = true end
  push(build(rows))
end

return defences
