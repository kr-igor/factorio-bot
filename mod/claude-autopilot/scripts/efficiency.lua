-- How much of the time each machine group in an area is working, and the full-speed item flows of
-- those groups (ap_efficiency). Reads only; nothing here suggests an action.
--
-- An area asked about is watched: every SAMPLE_TICKS the mod reads the status icon of each machine
-- in it (what the alt-mode icons show a player) and, on the belt tiles where a belt crosses the
-- area's edge, the items on the two lanes. The samples are summed into BIN_TICKS bins (mod storage,
-- plain numbers), MAX_BINS of them. A watched area nobody asked about for EXPIRE_TICKS is dropped,
-- at most MAX_AREAS are watched, at most MAX_MACHINES machines and MAX_BORDER belt tiles are read
-- per area: the cost per tick stays small (perf bucket tick_efficiency).
--
-- Per group (entity name + recipe, or drill + resource): count, average crafting speed, the share
-- of samples in each state, and what the group takes and makes per second at full speed (amount x
-- crafting speed / recipe energy, productivity counted on the output; a drill: mining speed /
-- mining time). Every figure is one a player reads from a tooltip, a status icon or Factoriopedia.
-- Belt flow at the edge = items on a tile x belt speed (tiles per second); a lane that is full
-- may be backed up, so `fill` >= 0.9 means the flow is an upper bound.

local observe = require("scripts.observe")
local H = observe._h
local get, r2 = H.get, H.r2

local efficiency = {}

efficiency.SAMPLE_TICKS = 30
efficiency.BIN_TICKS = 300
efficiency.MAX_BINS = 120          -- 10 minutes
efficiency.MAX_AREAS = 4
efficiency.MAX_MACHINES = 600
efficiency.MAX_BORDER = 40
efficiency.EXPIRE_TICKS = 36000
efficiency.REFRESH_TICKS = 900
efficiency.MAX_GROUPS = 40
efficiency.MAX_SECONDS = 600
efficiency.DEFAULT_SECONDS = 60

local STATE = {
  working = "working", normal = "working",
  no_ingredients = "no_ingredients", item_ingredient_shortage = "no_ingredients",
  waiting_for_source_items = "no_ingredients", missing_science_packs = "no_ingredients",
  full_output = "output_full", waiting_for_space_in_destination = "output_full",
  no_power = "no_power", low_power = "no_power", no_fuel = "no_power",
  no_minable_resources = "no_resource",
}
local BELT_FALLBACK = {["transport-belt"] = 15, ["fast-transport-belt"] = 30,
                       ["express-transport-belt"] = 45, ["turbo-transport-belt"] = 60}

local cache = {}   -- area key -> {tick, machines, keys, meta, border}

local function data()
  storage.efficiency = storage.efficiency or {areas = {}}
  return storage.efficiency
end

local function area_key(a) return (a.surface and (a.surface .. "|") or "") .. a.x1 .. "," .. a.y1 .. "," .. a.x2 .. "," .. a.y2 end

local recipes = {}
local function recipe_info(name)
  local c = recipes[name]
  if c ~= nil then return c or nil end
  local r = get(function() return prototypes.recipe[name] end)
  if r == nil then recipes[name] = false; return nil end
  local info = {energy = r.energy or 0.5, ing = {}, prod = {}}
  for _, i in pairs(r.ingredients or {}) do
    info.ing[#info.ing + 1] = {name = i.name, amount = i.amount or 0}
  end
  for _, p in pairs(r.products or {}) do
    local a = p.amount or (((p.amount_min or 0) + (p.amount_max or 0)) / 2)
    info.prod[#info.prod + 1] = {name = p.name, amount = a * (p.probability or 1)}
  end
  if info.energy <= 0 then info.energy = 0.5 end
  recipes[name] = info
  return info
end

local function belt_items_s(name)
  local p = get(function() return prototypes.entity[name] end)
  local sp = p and get(function() return p.belt_speed end)
  if sp then return sp * 60 * 8 end
  return BELT_FALLBACK[name] or 15
end

local function inside(a, p)
  return p.x >= a.x1 and p.x <= a.x2 and p.y >= a.y1 and p.y <= a.y2
end

local function near_edge(a, p)
  return p.x - a.x1 < 1.5 or a.x2 - p.x < 1.5 or p.y - a.y1 < 1.5 or a.y2 - p.y < 1.5
end

local function add(t, k, v) t[k] = (t[k] or 0) + v end

-- The machines, their groups' static numbers and the border belt tiles of an area.
local function refresh(force, surface, a)
  local box = {{a.x1, a.y1}, {a.x2, a.y2}}
  local c = {tick = game.tick, machines = {}, keys = {}, meta = {}, border = {}, over = 0}
  local bonus = get(function() return force.mining_drill_productivity_bonus end) or 0
  for _, e in pairs(surface.find_entities_filtered{
      area = box, force = force,
      type = {"assembling-machine", "furnace", "mining-drill", "lab"}}) do
    if e.valid then
      if #c.machines >= efficiency.MAX_MACHINES then
        c.over = c.over + 1
      else
        local t = e.type
        local rname = (t == "assembling-machine" or t == "furnace") and H.recipe_name_of(e) or nil
        local label = rname
        local target = nil
        if t == "mining-drill" then
          target = get(function() return e.mining_target end)
          label = target and target.name or "no resource"
        elseif t == "lab" then
          label = "research"
        end
        if label then
          local key = e.name .. "|" .. label
          local m = c.meta[key]
          if m == nil then
            m = {name = e.name, recipe = label, count = 0, speed_sum = 0, full_in = {}, full_out = {},
                 key = key}
            c.meta[key] = m
            c.meta[#c.meta + 1] = m
          end
          m.count = m.count + 1
          c.machines[#c.machines + 1] = e
          c.keys[#c.machines] = key
          if t == "mining-drill" then
            local mp = target and get(function() return target.prototype.mineable_properties end)
            local out = mp and mp.products and mp.products[1] and mp.products[1].name
            local sp = get(function() return e.prototype.get_mining_speed() end) or
                       get(function() return e.prototype.mining_speed end) or 0.5
            m.speed_sum = m.speed_sum + sp
            if out and mp.mining_time then
              add(m.full_out, out, sp / mp.mining_time * (1 + bonus))
            end
          else
            local sp = get(function() return e.crafting_speed end) or 1
            m.speed_sum = m.speed_sum + sp
            local info = rname and recipe_info(rname)
            if info then
              local crafts = sp / info.energy
              local pb = 1 + (get(function() return e.productivity_bonus end) or 0)
              for _, i in ipairs(info.ing) do add(m.full_in, i.name, i.amount * crafts) end
              for _, p in ipairs(info.prod) do add(m.full_out, p.name, p.amount * pb * crafts) end
            end
          end
        end
      end
    end
  end
  for _, e in pairs(surface.find_entities_filtered{area = box, force = force,
                                                   type = "transport-belt"}) do
    if e.valid and #c.border < efficiency.MAX_BORDER and near_edge(a, e.position) then
      local nb = get(function() return e.belt_neighbours end)
      local kind = nil
      for _, side in ipairs({{"inputs", "in"}, {"outputs", "out"}}) do
        for _, n in pairs(nb and nb[side[1]] or {}) do
          if n.valid and not inside(a, n.position) then kind = kind or side[2] end
        end
      end
      if kind then
        local cap = belt_items_s(e.name)
        c.border[#c.border + 1] = {e = e, kind = kind, name = e.name, cap = cap,
                                   speed = cap / 8}
      end
    end
  end
  cache[area_key(a)] = c
  return c
end

local function new_bin(tick) return {t0 = tick, last = tick, n = 0, g = {}, f = {}, bf = {}} end

local function sample(a, c)
  local d = data().areas[area_key(a)]
  local tick = game.tick
  local bin = d.bins[#d.bins]
  if bin == nil or tick - bin.t0 >= efficiency.BIN_TICKS then
    bin = new_bin(tick)
    d.bins[#d.bins + 1] = bin
    if #d.bins > efficiency.MAX_BINS then table.remove(d.bins, 1) end
  end
  bin.n = bin.n + 1
  bin.last = tick
  for i, e in ipairs(c.machines) do
    if e.valid then
      local st = observe.status_name(e.status)
      local s = STATE[st] or "other"
      local key = c.keys[i]
      local g = bin.g[key]
      if g == nil then g = {n = 0}; bin.g[key] = g end
      g.n = g.n + 1
      g[s] = (g[s] or 0) + 1
    end
  end
  local per = {}
  for _, b in ipairs(c.border) do
    if b.e.valid then
      local lanes = {}
      for l = 1, 2 do
        local n = 0
        local line = b.e.get_transport_line(l)
        for _, it in pairs(line.get_contents()) do
          n = n + it.count
          add(per, b.kind .. "|" .. it.name, it.count * b.speed)
        end
        lanes[l] = n
      end
      local k = b.kind .. "|" .. b.name
      local f = bin.bf[k]
      if f == nil then f = {l = 0, r = 0, n = 0, cap = b.cap}; bin.bf[k] = f end
      f.l = f.l + lanes[1]; f.r = f.r + lanes[2]; f.n = f.n + 1
    end
  end
  for k, v in pairs(per) do bin.f[k] = (bin.f[k] or 0) + v end
end

-- One sampling pass over every watched area (called every SAMPLE_TICKS from on_tick).
function efficiency.on_tick(force, surface)
  local d = storage.efficiency
  if d == nil then return end
  local now = game.tick
  for key, a in pairs(d.areas) do
    if now - a.last_query > efficiency.EXPIRE_TICKS then
      d.areas[key] = nil
      cache[key] = nil
    else
      local c = cache[key]
      local on = a.surface and game.surfaces[a.surface] or surface
      if on ~= nil and on.valid ~= false and (c == nil or now - c.tick >= efficiency.REFRESH_TICKS) then
        c = refresh(force, on, a)
      end
      if c ~= nil then sample(a, c) end
    end
  end
end

local STATES = {"working", "no_ingredients", "output_full", "no_power", "no_resource", "other"}

-- {x1, y1, x2, y2, seconds?}: the area is watched from now on; the reply covers the samples of the
-- last `seconds` (window_s says how many seconds were actually sampled).
function efficiency.read(force, surface, area, seconds)
  seconds = math.min(math.max(seconds or efficiency.DEFAULT_SECONDS, 1), efficiency.MAX_SECONDS)
  local d = data()
  area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2, surface = surface.name}
  local key = area_key(area)
  local a = d.areas[key]
  local fresh = a == nil
  if fresh then
    local n, oldest = 0, nil
    for k, v in pairs(d.areas) do
      n = n + 1
      if oldest == nil or v.last_query < d.areas[oldest].last_query then oldest = k end
    end
    if n >= efficiency.MAX_AREAS then d.areas[oldest] = nil; cache[oldest] = nil end
    a = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2, surface = area.surface,
         last_query = game.tick,
         since = game.tick, bins = {}}
    d.areas[key] = a
  end
  a.last_query = game.tick
  local c = refresh(force, surface, a)
  if fresh then sample(a, c) end

  local from = game.tick - seconds * 60
  local sums, f, bf, nsamples = {}, {}, {}, 0
  for _, bin in ipairs(a.bins) do
    if bin.last >= from then
      nsamples = nsamples + bin.n
      for k, g in pairs(bin.g) do
        local s = sums[k]
        if s == nil then s = {n = 0}; sums[k] = s end
        for sk, v in pairs(g) do s[sk] = (s[sk] or 0) + v end
      end
      for k, v in pairs(bin.f) do add(f, k, v) end
      for k, v in pairs(bin.bf) do
        local s = bf[k]
        if s == nil then s = {l = 0, r = 0, n = 0, cap = v.cap}; bf[k] = s end
        s.l = s.l + v.l; s.r = s.r + v.r; s.n = s.n + v.n
      end
    end
  end
  local window_s = nsamples * efficiency.SAMPLE_TICKS / 60
  local out = {area = area, window_s = r2(window_s), samples = nsamples,
               watched_s = r2((game.tick - a.since) / 60), groups = {}, belts = {},
               imports = {}, exports = {}}
  if c.over > 0 then out.machines_unsampled = c.over end
  local total_n, total_w = 0, 0
  for _, m in ipairs(c.meta) do
    local s = sums[m.key]
    if s and s.n > 0 then
      local en = {name = m.name, recipe = m.recipe, count = m.count,
                  speed = r2(m.speed_sum / m.count), states = {}}
      for _, st in ipairs(STATES) do
        if (s[st] or 0) > 0 then en.states[st] = r2(s[st] / s.n) end
      end
      en.utilisation = r2((s.working or 0) / s.n)
      en.full_in, en.full_out = {}, {}
      for k, v in pairs(m.full_in) do en.full_in[k] = r2(v) end
      for k, v in pairs(m.full_out) do en.full_out[k] = r2(v) end
      if m.recipe ~= "research" then
        total_n = total_n + s.n; total_w = total_w + (s.working or 0)
      end
      out.groups[#out.groups + 1] = en
    end
  end
  table.sort(out.groups, function(x, y)
    if x.count ~= y.count then return x.count > y.count end
    return (x.name .. x.recipe) < (y.name .. y.recipe)
  end)
  while #out.groups > efficiency.MAX_GROUPS do out.groups[#out.groups] = nil end
  out.utilisation = total_n > 0 and r2(total_w / total_n) or nil
  if nsamples > 0 then
    for k, v in pairs(f) do
      local kind, item = k:match("^(%a+)|(.+)$")
      local into = kind == "in" and out.imports or out.exports
      into[item] = r2(v / nsamples)
    end
    for k, v in pairs(bf) do
      local kind, name = k:match("^(%a+)|(.+)$")
      local per_lane = v.n * 4
      out.belts[#out.belts + 1] = {kind = kind, belt = name, capacity_s = v.cap,
                                   lane_fill = {left = r2(v.l / per_lane),
                                                right = r2(v.r / per_lane)},
                                   fill = r2((v.l + v.r) / (per_lane * 2))}
    end
    table.sort(out.belts, function(x, y) return (x.kind .. x.belt) < (y.kind .. y.belt) end)
  end
  return out
end

return efficiency
