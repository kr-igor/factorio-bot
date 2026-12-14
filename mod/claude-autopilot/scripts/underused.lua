-- The machines_underused alert (machines.lua's sweep calls visit for each machine and report at the
-- end of a sweep, so it adds no entity read of its own). Reads only; it changes nothing.
--
-- Every sweep visit of an assembling machine, furnace (so chemical plants, refineries and
-- foundries too), drill or lab is one sample of its status: working, or the state it was in. A
-- machine keeps its samples seen and samples working over a rolling window of 5 to 10 game
-- minutes (two halves of HALF_TICKS, the older one dropped), and no machine is counted before
-- WINDOW_TICKS after its first sight. States machines_down covers (machines.REASONS: no fuel or
-- power, no resources, low fluid) are not samples at all. A group (entity name + recipe, a drill
-- + its resource, labs) is reported when its working share is under SHARE and it has at least
-- MIN_MACHINES machines or MIN_LOST machine-equivalents idle (count x idle share):
--   {groups = [{name, recipe? | resource?, count, working_pct, idle_state, idle_pct,
--     missing_item? (no_ingredients: the ingredient short most often), product? (output_full),
--     places = [{x, y, count}] (<= 3, 32-tile cells), hint}], more_groups?, window_minutes,
--     working_pct (all machines counted), sweep_s}
-- worst first (machines x idle share), at most MAX_GROUPS. Raised when a group is new or its
-- count at least doubled; again every REMIND_TICKS while any persists; recovery clears it.

local observe = require("scripts.observe")
local sweep = require("scripts.sweep")
local module_slots = require("scripts.module_slots")
local H = observe._h
local get = H.get

local underused = {}

underused.HALF_TICKS = 18000      -- five game minutes
underused.WINDOW_TICKS = 36000    -- ten: the youngest a machine's figures are reported at
underused.REMIND_TICKS = 36000
underused.SHARE = 0.6
underused.MIN_MACHINES = 3
underused.MIN_LOST = 2
underused.MIN_SAMPLES = 3
underused.MAX_GROUPS = 8
underused.CELL = 32

-- machines_down's states (machines.REASONS): not samples here.
local COVERED = {no_fuel = true, no_power = true, low_power = true,
                 no_minable_resources = true, low_input_fluid = true}
local NORMAL = {full_output = "output_full", waiting_for_space_in_destination = "output_full",
                no_ingredients = "no_ingredients", item_ingredient_shortage = "no_ingredients",
                fluid_ingredient_shortage = "no_ingredients", waiting_for_source_items = "no_ingredients",
                missing_science_packs = "no_ingredients"}
local HINT = {
  output_full = "output_full: more is made than is taken away",
  no_ingredients = "no_ingredients: inputs arrive slower than they are used",
}

local function add(t, k, v) t[k] = (t[k] or 0) + v end

function underused.new_state() return {units = {}, reported = {}} end

local function label_of(e)
  local t = e.type
  if t == "mining-drill" then
    local target = get(function() return e.mining_target end)
    return target and target.name or "no resource"
  elseif t == "lab" then
    return "research"
  end
  return H.recipe_name_of(e)
end

function underused.new_acc() return {groups = {}, total = 0, working = 0} end

local function missing_item(e, label)
  local input = get(function() return observe.contents(e).input end) or {}
  local lacks = H.lacks_of(e, label, input)
  if not lacks then return nil end
  local best, bn
  for item, short in pairs(lacks) do
    if bn == nil or short > bn or (short == bn and item < best) then best, bn = item, short end
  end
  return best
end

-- One sample of machine `e` (status name `reason`, from machines.tick) at `tick`; `no` is the
-- sweep's stamp. Adds the machine to `acc` once its figures are old enough to report.
function underused.visit(st, acc, e, reason, tick, no, sidx)
  local n = e.unit_number
  if n == nil or reason == nil then return end
  local u = st.units[n]
  local label = label_of(e)
  if label == nil then st.units[n] = nil; return end
  if u == nil or u.label ~= label then
    u = {s = sidx, name = e.name, label = label, born = tick, half = tick, t0 = 0, w0 = 0,
         t1 = 0, w1 = 0, pos = {x = e.position.x, y = e.position.y}}
    st.units[n] = u
  end
  u.sw = no
  -- module slots and how many hold a module (overview's coverage; a read of the module inventory)
  local mi = module_slots.inventory(e)
  if mi ~= nil then
    u.ms = #mi
    u.mf = #mi - (get(function() return mi.count_empty_stacks() end) or 0)
  else
    u.ms, u.mf = nil, nil
  end
  if tick - u.half >= underused.HALF_TICKS then
    u.t1, u.w1, u.i1, u.m1 = u.t0, u.w0, u.i0, u.m0
    u.t0, u.w0, u.i0, u.m0 = 0, 0, nil, nil
    u.half = tick
  end
  if reason == "working" or reason == "normal" then
    u.t0 = u.t0 + 1
    u.w0 = u.w0 + 1
  elseif not COVERED[reason] then
    local state = NORMAL[reason] or reason
    u.t0 = u.t0 + 1
    u.i0 = u.i0 or {}
    add(u.i0, state, 1)
    if state == "no_ingredients" and (e.type == "assembling-machine" or e.type == "furnace") then
      local m = missing_item(e, label)
      if m then u.m0 = u.m0 or {}; add(u.m0, m, 1) end
    end
  end
  local t, w = u.t0 + u.t1, u.w0 + u.w1
  if tick - u.born < underused.WINDOW_TICKS or t < underused.MIN_SAMPLES then return end
  acc.total = acc.total + t
  acc.working = acc.working + w
  local k = u.name .. "|" .. u.label
  local g = acc.groups[k]
  if g == nil then
    g = {name = e.name, label = u.label, type = e.type, count = 0, t = 0, w = 0, idle = {},
         miss = {}, cells = {}}
    acc.groups[k] = g
  end
  g.count = g.count + 1
  g.t, g.w = g.t + t, g.w + w
  for _, tb in ipairs({u.i0 or {}, u.i1 or {}}) do for s, c in pairs(tb) do add(g.idle, s, c) end end
  for _, tb in ipairs({u.m0 or {}, u.m1 or {}}) do for s, c in pairs(tb) do add(g.miss, s, c) end end
  if w / t < underused.SHARE then
    local cx, cy = math.floor(u.pos.x / underused.CELL), math.floor(u.pos.y / underused.CELL)
    local ck = cx * 65536 + cy
    local c = g.cells[ck]
    if c == nil then
      c = {x = cx * underused.CELL + underused.CELL / 2, y = cy * underused.CELL + underused.CELL / 2,
           count = 0}
      g.cells[ck] = c
    end
    c.count = c.count + 1
  end
end

local function top(t)
  local best, bn
  for k, v in pairs(t) do
    if bn == nil or v > bn or (v == bn and k < best) then best, bn = k, v end
  end
  return best, bn
end

local function product_of(label)
  local r = get(function() return prototypes.recipe[label] end)
  local p = r and r.products and r.products[1]
  return p and p.name or nil
end

-- End of a sweep of one surface: raise the alert from `acc` (`sweep_ticks` its duration).
function underused.report(st, tick, push, acc, sweep_ticks)
  local list = {}
  for k, g in pairs(acc.groups) do
    local share = g.w / g.t
    local lost = g.count * (1 - share)
    if share < underused.SHARE and (g.count >= underused.MIN_MACHINES or lost >= underused.MIN_LOST) then
      g.key, g.lost, g.share = k, lost, share
      list[#list + 1] = g
    end
  end
  table.sort(list, function(a, b)
    if a.lost ~= b.lost then return a.lost > b.lost end
    return a.key < b.key
  end)
  local shown = math.min(#list, underused.MAX_GROUPS)
  if shown == 0 then st.reported, st.reported_tick = {}, nil; return end
  local fresh, now = false, {}
  for i = 1, shown do
    local g = list[i]
    now[g.key] = true
    local prev = st.reported[g.key]
    if prev == nil or g.count >= 2 * prev then fresh = true end
  end
  for k in pairs(st.reported) do
    if not now[k] then st.reported[k] = nil end
  end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= underused.REMIND_TICKS
  if not (fresh or remind) then return end
  st.reported_tick = tick
  local out = {}
  for i = 1, shown do
    local g = list[i]
    st.reported[g.key] = g.count
    local state, sn = top(g.idle)
    local places = {}
    for _, c in pairs(g.cells) do places[#places + 1] = c end
    table.sort(places, function(a, b)
      if a.count ~= b.count then return a.count > b.count end
      if a.x ~= b.x then return a.x < b.x end
      return a.y < b.y
    end)
    while #places > 3 do places[#places] = nil end
    local o = {name = g.name, count = g.count, working_pct = math.floor(g.share * 100 + 0.5),
               idle_state = state, idle_pct = state and math.floor(sn / g.t * 100 + 0.5) or 0,
               places = places, hint = HINT[state] or (tostring(state) .. " for most idle samples")}
    if g.type == "mining-drill" then o.resource = g.label
    elseif g.type ~= "lab" then o.recipe = g.label end
    if state == "no_ingredients" then o.missing_item = (top(g.miss)) end
    if state == "output_full" and g.type ~= "mining-drill" and g.type ~= "lab" then
      o.product = product_of(g.label)
    end
    out[i] = o
  end
  local ev = {event = "machines_underused", window_minutes = 10, sweep_s = sweep.seconds(sweep_ticks),
              working_pct = acc.total > 0 and math.floor(acc.working / acc.total * 100 + 0.5) or nil,
              groups = out}
  if #list > shown then ev.more_groups = #list - shown end
  push(ev)
end

return underused
