-- ap_trace: an item's supply chain followed backwards from a place, in one read (reads only;
-- writes mod storage: storage.trace_seen, and belt_flow.lua's probes). No advice: facts and a
-- verdict naming which of a few plain cases the facts are.
--
-- Within `radius` of the place (the force's own machines: assembling machines, furnaces, mining
-- drills, labs), for the item:
--   made_by   the machines making it, by state (working, waiting {input = machines}, output_full,
--             unpowered (no / low power), no_fuel, depleted (drills on no ore: not counted as
--             machines), other); rate_per_s_max: what they make at full speed (product amount x
--             productivity x crafting speed / recipe energy; a drill: mining speed / mining time x
--             (1 + mining productivity)); per_machine_per_s; rate_per_s: measured, what those
--             machines finished per second since the previous trace that saw them (LuaEntity
--             products_finished, the count the machine's window shows; told from 2 s to 10 min
--             apart, measured_s the span); elsewhere {machines, nearest} when none is within radius
--             but some are on the surface
--   surface_per_s  {made, used}: the surface's production statistics (the P window, last minute;
--             every machine and hand of the force on the surface)
--   used_by   the machines whose recipe takes it (and labs for a pack the research needs):
--             machines, demand_per_s at full speed, waiting (those short of it)
--   delivered_by  how it reaches the consumers short of it (else any consumers), the nearest few:
--             {kind = belt, at, inserters, items? (top on the line), carries_item = false (when the
--             line holds other items only), state (belt_line's lane state
--             of the lanes carrying it: starved / backed_up / saturated / flowing / empty;
--             measuring at first), flow_per_s (it, both lanes), capacity_per_s (both lanes)} |
--             {kind = chest, at, name, count} | {kind = machine, at, name, recipe, state} |
--             {kind = hand, machines}: no inserter puts anything into those machines
--   case      this item's own case (the verdict's names below)
--   short_of  the inputs its producers wait for (the most waited-for first, MAX_INPUTS), each the
--             same shape one level deeper, down to `depth`
-- and a verdict, from the item's node and the chain under it:
--   no_producer           nothing of the force on the surface makes it (drills on no ore are
--                         not counted)
--   producers_idle_inputs producers mostly wait for inputs; stops_at: the deepest input along
--                         the most waited-for chain and its own case there
--   too_few_producers     producers work >= WORKING_SHARE of them yet demand > rate_per_s_max:
--                         machines_needed = demand / per-machine rate
--   delivery              producers are fine (or blocked on output) while consumers are short,
--                         or it is made only beyond the radius
--   power / fuel          most idle producers have no (or low) power / no fuel
--   ok                    none of these
--   {verdict, item, why, detail?, stops_at?}

local observe = require("scripts.observe")
local belts = require("scripts.belts")
local belt_flow = require("scripts.belt_flow")
local belt_line = require("scripts.belt_line")
local honesty = require("scripts.honesty")
local H = observe._h
local get, json_size = H.get, H.json_size

local trace = {}

trace.DEFAULT_RADIUS, trace.MAX_RADIUS = 64, 256
trace.DEFAULT_DEPTH, trace.MAX_DEPTH = 3, 5
trace.MAX_BYTES = 4000
trace.MAX_INPUTS = 2        -- short_of entries per node
trace.MAX_DELIVERY = 3      -- delivered_by entries per node
trace.MAX_CONSUMERS = 6     -- consumers whose inserters are looked at, per node
trace.WALK = 600            -- belts walked per delivering line
trace.WORKING_SHARE = 0.9
trace.MIN_SPAN_TICKS, trace.MAX_SPAN_TICKS = 120, 36000
trace.MAX_SEEN = 5000

local TYPES = {"assembling-machine", "furnace", "mining-drill", "lab"}
local STATE = {
  working = "working", normal = "working",
  no_ingredients = "waiting", item_ingredient_shortage = "waiting",
  fluid_ingredient_shortage = "waiting", waiting_for_source_items = "waiting",
  missing_science_packs = "waiting",
  full_output = "output_full", waiting_for_space_in_destination = "output_full",
  no_power = "unpowered", low_power = "unpowered",
  no_fuel = "no_fuel", no_minable_resources = "depleted",
}
local CHEST = {container = true, ["logistic-container"] = true, ["infinity-container"] = true,
               car = true, ["cargo-wagon"] = true, ["spider-vehicle"] = true}
local WORST = {starved = 1, backed_up = 2, empty = 3, saturated = 4, flowing = 5}

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function pos(p) return {x = math.floor(p.x * 10 + 0.5) / 10, y = math.floor(p.y * 10 + 0.5) / 10} end
local function dist(a, b) return math.sqrt((a.x - b.x) ^ 2 + (a.y - b.y) ^ 2) end
local function add(t, k, v) t[k] = (t[k] or 0) + v end

-- {energy, ing = {{name, amount, fluid}}, prod = {{name, amount}}} of a recipe (fluids too)
local function recipe_info(cache, name)
  local c = cache[name]
  if c ~= nil then return c or nil end
  local r = get(function() return prototypes.recipe[name] end)
  if r == nil then cache[name] = false; return nil end
  local info = {energy = r.energy or 0.5, ing = {}, prod = {}}
  if info.energy <= 0 then info.energy = 0.5 end
  for _, i in pairs(r.ingredients or {}) do
    info.ing[#info.ing + 1] = {name = i.name, n = i.amount or 0, fluid = i.type == "fluid"}
  end
  for _, p in pairs(r.products or {}) do
    local a = p.amount or (((p.amount_min or 0) + (p.amount_max or 0)) / 2)
    info.prod[#info.prod + 1] = {name = p.name, n = a * (p.probability or 1)}
  end
  cache[name] = info
  return info
end

-- One machine as the trace needs it: state, what it makes and takes per second at full speed,
-- what it lacks (waiting; not read when `light`).
local function machine_info(ctx, e, light)
  local st = observe.status_name(get(function() return e.status end))
  local m = {e = e, unit = e.unit_number, at = e.position, state = STATE[st] or "other",
             makes = {}, takes = {}, lacks = {}, crafts = 0}
  local t = e.type
  if t == "mining-drill" then
    local target = get(function() return e.mining_target end)
    local mp = target and get(function() return target.prototype.mineable_properties end)
    if target == nil then m.state = "depleted" end
    if mp and mp.products and mp.mining_time and mp.mining_time > 0 then
      local sp = get(function() return e.prototype.get_mining_speed() end) or
                 get(function() return e.prototype.mining_speed end) or 0.5
      local per = sp / mp.mining_time * (1 + ctx.mining_bonus)
      for _, p in pairs(mp.products) do
        if p.name then m.makes[p.name] = (m.makes[p.name] or 0) + per * (p.amount or 1) end
      end
    end
  elseif light and t == "lab" then
    return m
  elseif t == "lab" then
    local cur = ctx.research
    if cur then
      local sp = (get(function() return e.prototype.get_researching_speed() end) or
                  get(function() return e.prototype.researching_speed end) or 1) * (1 + ctx.lab_bonus)
      local input = get(function() return observe.contents(e).input end) or {}
      for _, ing in pairs(cur.packs) do
        add(m.takes, ing.name, ing.amount * sp * 60 / cur.energy)
        if m.state == "waiting" and (input[ing.name] or 0) <= 0 then m.lacks[ing.name] = true end
      end
    end
  else
    local rname = H.recipe_name_of(e)
    local info = rname and recipe_info(ctx.cache, rname)
    if info then
      m.recipe = rname
      local sp = get(function() return e.crafting_speed end) or 1
      m.crafts = sp / info.energy
      local pb = 1 + (get(function() return e.productivity_bonus end) or 0)
      for _, p in ipairs(info.prod) do add(m.makes, p.name, p.n * pb * m.crafts) end
      for _, i in ipairs(info.ing) do add(m.takes, i.name, i.n * m.crafts) end
      m.per_craft = info.prod
      if m.state == "waiting" and not light then
        local lacks = H.lacks_of(e, rname, get(function() return observe.contents(e).input end))
        for n in pairs(lacks or {}) do m.lacks[n] = true end
        if st == "fluid_ingredient_shortage" then
          for _, i in ipairs(info.ing) do if i.fluid then m.lacks[i.name] = true end end
        end
      end
    end
  end
  return m
end

local function read_machines(ctx, list)
  local out = {}
  for _, e in ipairs(list) do
    if e.valid and e.unit_number and dist(e.position, ctx.origin) <= ctx.radius then
      out[#out + 1] = machine_info(ctx, e)
    end
  end
  table.sort(out, function(a, b)
    local da, db = dist(a.at, ctx.origin), dist(b.at, ctx.origin)
    if da ~= db then return da < db end
    return a.unit < b.unit
  end)
  return out
end

local function stats(ctx, item)
  local function flow(stats_of, cat)
    return get(function()
      return stats_of.get_flow_count{name = item, category = cat,
                                     precision_index = defines.flow_precision_index.one_minute}
    end)
  end
  local s = ctx.item_stats
  local made, used = flow(s, "input"), flow(s, "output")
  if made == nil and used == nil and ctx.fluid_stats then
    made, used = flow(ctx.fluid_stats, "input"), flow(ctx.fluid_stats, "output")
  end
  return {made = r2((made or 0) / 60), used = r2((used or 0) / 60)}
end

-- rate_per_s from products_finished since the previous trace that saw the same machines
local function measured(ctx, producers, item)
  local seen = storage.trace_seen
  if seen == nil then seen = {n = 0, units = {}}; storage.trace_seen = seen end
  local now = game.tick
  local made, span, k = 0, nil, 0
  for _, m in ipairs(producers) do
    local fin = m.per_craft and get(function() return m.e.products_finished end)
    if type(fin) == "number" then
      local prev = seen.units[m.unit]
      if prev and now - prev.t >= trace.MIN_SPAN_TICKS and now - prev.t <= trace.MAX_SPAN_TICKS
         and fin >= prev.n then
        local per = 0
        for _, p in ipairs(m.per_craft) do if p.name == item then per = per + p.n end end
        made = made + (fin - prev.n) * per / ((now - prev.t) / 60)
        span = math.min(span or math.huge, now - prev.t)
        k = k + 1
      end
      if prev == nil then seen.n = seen.n + 1 end
      if prev == nil or now - prev.t >= trace.MIN_SPAN_TICKS then
        seen.units[m.unit] = {n = fin, t = now}
      end
    end
  end
  if seen.n > trace.MAX_SEEN then  -- forget the old ones
    local keep, n = {}, 0
    for u, v in pairs(seen.units) do
      if now - v.t <= trace.MAX_SPAN_TICKS then keep[u] = v; n = n + 1 end
    end
    seen.units, seen.n = keep, n
  end
  if k == 0 then return nil end
  return r2(made), r2(span / 60), k
end

-- Producers of `item` on the whole surface (only asked when none is within the radius).
local function elsewhere(ctx, item)
  local n, nearest, nd = 0, nil, nil
  local list = ctx.surface.find_entities_filtered{force = ctx.force, type = TYPES}
  for _, e in ipairs(list) do
    if e.valid and e.type ~= "lab" and dist(e.position, ctx.origin) > ctx.radius then
      local m = machine_info(ctx, e, true)
      if (m.makes[item] or 0) > 0 and m.state ~= "depleted" then
        n = n + 1
        local d = dist(e.position, ctx.origin)
        if nd == nil or d < nd then nearest, nd = e.position, d end
      end
    end
  end
  if n == 0 then return nil end
  return {machines = n, nearest = pos(nearest), distance = math.floor(nd + 0.5)}
end

---------------------------------------------------------------------------- delivery

-- The belt line through `belt` and its state for `item` (belt_line's lane logic).
local function belt_entry(ctx, belt, item, waiting, line_of)
  local w = belts.walk(belt, trace.WALK, ctx.sight)
  local lanes = belt_line._lane_stats(w.list)
  local probe = belt.type == "transport-belt" and belt or nil
  if probe == nil then
    for _, n in ipairs(w.list) do if n.e.type == "transport-belt" then probe = n.e break end end
  end
  local cap = belt_line.lane_capacity((probe or belt).name)
  local m, ready = nil, nil
  if probe then m, ready = belt_flow.measure(probe) end
  local out = {kind = "belt", at = pos(belt.position), capacity_per_s = r2(cap * 2)}
  local items = {}
  for _, lane in ipairs({"left", "right"}) do
    for k, v in pairs(lanes[lane].items) do add(items, k, v) end
  end
  local top = {}
  for k, v in pairs(items) do top[#top + 1] = {k, v} end
  table.sort(top, function(a, b) if a[2] ~= b[2] then return a[2] > b[2] end return a[1] < b[1] end)
  if #top > 0 then out.items = {} end
  for i = 1, math.min(3, #top) do out.items[top[i][1]] = top[i][2] end
  if #top > 3 then out.more_items = #top - 3 end
  local flow, any, states = 0, false, {}
  for _, lane in ipairs({"left", "right"}) do
    local L = lanes[lane]
    local ml = m and m.lanes[lane]
    local has = L.items[item] ~= nil or (ml and (ml.items_per_s[item] or 0) > 0) or false
    if has then any = true end
    if ml then flow = flow + (ml.items_per_s[item] or 0) end
    states[#states + 1] = {belt_line.lane_state(ml, L.fill, next(L.items) ~= nil, cap, waiting), has}
  end
  local state = nil  -- the worst of the lanes carrying it (of both when none does)
  for _, st in ipairs(states) do
    local s = st[1]
    if s and (st[2] or not any) and (state == nil or WORST[s] < WORST[state]) then state = s end
  end
  if not any and #top > 0 then out.carries_item = false end
  if state then out.state = state end
  if m then out.flow_per_s = r2(flow)
  elseif ready then out.measuring = true; out.ready_in_s = ready end
  for id in pairs(w.nodes) do line_of[id] = out end
  return out
end

-- How `item` reaches `consumers` (machine infos): the inserters dropping into them, grouped by
-- where they pick from.
local function delivery(ctx, item, consumers)
  local out, by, line_of, hand = {}, {}, {}, 0
  for i = 1, math.min(#consumers, trace.MAX_CONSUMERS) do
    local c = consumers[i]
    local e = c.e
    local box = get(function() return e.bounding_box end) or
                {left_top = {x = e.position.x - 2, y = e.position.y - 2},
                 right_bottom = {x = e.position.x + 2, y = e.position.y + 2}}
    local lt, rb = box.left_top or box[1], box.right_bottom or box[2]
    local found = ctx.surface.find_entities_filtered{
      force = ctx.force, type = "inserter",
      area = {{(lt.x or lt[1]) - 3, (lt.y or lt[2]) - 3}, {(rb.x or rb[1]) + 3, (rb.y or rb[2]) + 3}}}
    local feeders, waiting = {}, 0
    for _, ins in ipairs(found) do
      local d = ins.valid and get(function() return ins.drop_target end)
      if d and d.valid and d.unit_number == c.unit then
        feeders[#feeders + 1] = ins
        if observe.status_name(get(function() return ins.status end)) == "waiting_for_source_items" then
          waiting = waiting + 1
        end
      end
    end
    if #feeders == 0 then hand = hand + 1 end
    for _, ins in ipairs(feeders) do
      local p = get(function() return ins.pickup_target end)
      if p and p.valid then
        local is_belt = belts.TYPES[p.type] ~= nil
        local entry = p.unit_number and (is_belt and line_of[p.unit_number] or by[p.unit_number])
        if entry == nil and #out < trace.MAX_DELIVERY then
          if is_belt then
            entry = belt_entry(ctx, p, item, waiting, line_of)
          elseif CHEST[p.type] then
            local n = 0
            for _, inv in ipairs(honesty.entity_inventories(p)) do
              n = n + (get(function() return inv.inventory.get_item_count(item) end) or 0)
            end
            entry = {kind = "chest", at = pos(p.position), name = p.name, count = n}
          else
            local st = observe.status_name(get(function() return p.status end))
            entry = {kind = "machine", at = pos(p.position), name = p.name,
                     recipe = H.recipe_name_of(p), state = STATE[st] or st}
          end
          out[#out + 1] = entry
          if p.unit_number and not is_belt then by[p.unit_number] = entry end
        end
        if entry then entry.inserters = (entry.inserters or 0) + 1 end
      end
    end
  end
  if hand > 0 then table.insert(out, 1, {kind = "hand", machines = hand}) end
  while #out > trace.MAX_DELIVERY do out[#out] = nil end
  return out
end

---------------------------------------------------------------------------- the chain

local RAW = setmetatable({}, {__mode = "k"})  -- node -> its unrounded rate_per_s_max

local function case_of(node)
  local mb, ub = node.made_by, node.used_by
  if mb.machines == 0 then
    if mb.elsewhere then return "delivery" end
    return "no_producer"
  end
  local demand = ub and ub.demand_per_s or 0
  if (mb.working or 0) >= trace.WORKING_SHARE * mb.machines then
    if demand > mb.rate_per_s_max + 0.005 then return "too_few_producers" end
    if ub and (ub.waiting or 0) > 0 then return "delivery" end
    return "ok"
  end
  local waiting = 0
  for _, n in pairs(mb.waiting or {}) do waiting = math.max(waiting, n) end
  local idle = {producers_idle_inputs = waiting, output_full = mb.output_full or 0,
                power = mb.unpowered or 0, fuel = mb.no_fuel or 0}
  local best, bn = nil, 0
  for _, k in ipairs({"producers_idle_inputs", "power", "fuel", "output_full"}) do
    if idle[k] > bn then best, bn = k, idle[k] end
  end
  if best == "output_full" then
    if ub and (ub.waiting or 0) > 0 then return "delivery" end
    return "ok"
  end
  if best then return best end
  if demand > mb.rate_per_s_max + 0.005 then return "too_few_producers" end
  return "ok"
end

local function node_of(ctx, item, depth, chain)
  chain[item] = true
  local producers, consumers, short = {}, {}, {}
  local mb = {machines = 0, working = 0, rate_per_s_max = 0}
  local waiting = {}
  for _, m in ipairs(ctx.machines) do
    local rate = m.makes[item]
    if rate and rate > 0 then
      if m.state == "depleted" then
        mb.depleted = (mb.depleted or 0) + 1
      else
        producers[#producers + 1] = m
        mb.machines = mb.machines + 1
        mb.rate_per_s_max = mb.rate_per_s_max + rate
        if m.state == "working" then mb.working = mb.working + 1
        elseif m.state == "waiting" then
          for n in pairs(m.lacks) do add(waiting, n, 1) end
          if next(m.lacks) == nil then add(waiting, "unknown", 1) end
        else
          mb[m.state] = (mb[m.state] or 0) + 1
        end
      end
    end
    if (m.takes[item] or 0) > 0 then consumers[#consumers + 1] = m end
  end
  if next(waiting) then mb.waiting = waiting end
  if mb.machines > 0 then
    mb.per_machine_per_s = r2(mb.rate_per_s_max / mb.machines)
    local rate, span, k = measured(ctx, producers, item)
    if rate then
      mb.rate_per_s, mb.measured_s = rate, span
      if k < mb.machines then mb.measured_machines = k end
    end
  else
    mb.elsewhere = elsewhere(ctx, item)
  end
  local raw = mb.rate_per_s_max
  mb.rate_per_s_max = r2(raw)
  local node = {item = item, made_by = mb, surface_per_s = stats(ctx, item)}
  RAW[node] = raw
  if #consumers > 0 then
    local demand, short_of_it = 0, {}
    for _, c in ipairs(consumers) do
      demand = demand + c.takes[item]
      if c.lacks[item] then short_of_it[#short_of_it + 1] = c end
    end
    node.used_by = {machines = #consumers, demand_per_s = r2(demand)}
    if #short_of_it > 0 then node.used_by.waiting = #short_of_it end
    local d = delivery(ctx, item, #short_of_it > 0 and short_of_it or consumers)
    if #d > 0 then node.delivered_by = d end
  end
  node.case = case_of(node)
  -- the inputs the producers wait for, the most waited-for first
  if depth > 1 and mb.waiting then
    local ins = {}
    for n, c in pairs(mb.waiting) do
      if n ~= "unknown" and not chain[n] then ins[#ins + 1] = {n, c} end
    end
    table.sort(ins, function(a, b) if a[2] ~= b[2] then return a[2] > b[2] end return a[1] < b[1] end)
    for i = 1, math.min(#ins, trace.MAX_INPUTS) do
      short[#short + 1] = node_of(ctx, ins[i][1], depth - 1, chain)
    end
    if #short > 0 then node.short_of = short end
  end
  chain[item] = nil
  return node
end

local function brief(node)
  local mb = node.made_by
  local s = node.item .. ": " .. mb.machines .. " making it"
  if mb.machines > 0 then
    s = s .. " (" .. (mb.working or 0) .. " working), " .. mb.rate_per_s_max .. "/s at full speed"
  end
  if node.used_by then s = s .. ", " .. node.used_by.demand_per_s .. "/s wanted" end
  return s
end

local function detail_of(node)
  local mb, ub = node.made_by, node.used_by or {}
  local c = node.case
  if c == "too_few_producers" then
    local per = mb.per_machine_per_s
    local raw = RAW[node] or mb.rate_per_s_max
    local need = raw > 0 and math.ceil((ub.demand_per_s or 0) * mb.machines / raw - 1e-9) or nil
    return {demand_per_s = ub.demand_per_s, rate_per_s_max = mb.rate_per_s_max,
            machines = mb.machines, per_machine_per_s = per, machines_needed = need,
            short_per_s = r2((ub.demand_per_s or 0) - mb.rate_per_s_max)}
  elseif c == "no_producer" then
    local d = {used_by = ub.machines or 0, demand_per_s = ub.demand_per_s}
    if mb.depleted then d.depleted_drills = mb.depleted end
    return d
  elseif c == "delivery" and mb.elsewhere then
    return {made_beyond_radius = mb.elsewhere}
  end
  return nil
end

local function verdict_of(root)
  local v = {verdict = root.case, item = root.item}
  if root.case == "producers_idle_inputs" then
    local n = root
    while n.short_of and n.short_of[1] do
      n = n.short_of[1]
      if n.case ~= "producers_idle_inputs" then break end
    end
    if n ~= root then
      v.missing = n.item
      v.stops_at = {item = n.item, case = n.case, detail = detail_of(n)}
      v.why = brief(root) .. "; they wait for inputs; the chain stops at " .. brief(n) ..
              " (" .. n.case .. ")"
    else
      local first = nil
      for k in pairs(root.made_by.waiting or {}) do first = first or k end
      v.missing = first
      v.why = brief(root) .. "; they wait for inputs (" .. tostring(first) .. ")"
    end
  else
    v.detail = detail_of(root)
    v.why = brief(root)
    if root.case == "too_few_producers" and v.detail.machines_needed then
      v.why = v.why .. ": " .. v.detail.machines_needed .. " machines like these needed"
    elseif root.case == "delivery" and root.made_by.elsewhere then
      v.why = v.why .. "; made only farther away (" .. root.made_by.elsewhere.machines ..
              " machines, the nearest " .. root.made_by.elsewhere.distance .. " tiles away)"
    end
  end
  return v
end

-- Drops the deepest short_of entries, then delivery entries, until the reply fits MAX_BYTES.
local function fit(out)
  local function deepest(node, d, best)
    if node.short_of and #node.short_of > 0 then
      if best.d == nil or d > best.d then best.d, best.node = d, node end
      for _, c in ipairs(node.short_of) do deepest(c, d + 1, best) end
    end
    return best
  end
  local function deliveries(node, list)
    if node.delivered_by and #node.delivered_by > 1 then list[#list + 1] = node end
    for _, c in ipairs(node.short_of or {}) do deliveries(c, list) end
    return list
  end
  while json_size(out) > trace.MAX_BYTES do
    out.truncated = true
    local dl = deliveries(out.tree, {})
    if #dl > 0 then
      local n = dl[#dl]
      n.delivered_by[#n.delivered_by] = nil
    else
      local b = deepest(out.tree, 0, {})
      if b.node == nil then return end
      b.node.short_of[#b.node.short_of] = nil
      if #b.node.short_of == 0 then b.node.short_of = nil end
    end
  end
end

function trace.read(force, surface, origin, item, radius, depth, sight)
  local cur = get(function() return force.current_research end)
  local research = nil
  if cur then
    local packs = {}
    for _, ing in pairs(get(function() return cur.research_unit_ingredients end) or {}) do
      packs[#packs + 1] = {name = ing.name, amount = ing.amount or 1}
    end
    local energy = get(function() return cur.research_unit_energy end) or 0
    if energy > 0 then research = {packs = packs, energy = energy} end
  end
  local ctx = {force = force, surface = surface, origin = origin, radius = radius, cache = {},
               research = research, sight = sight,
               mining_bonus = get(function() return force.mining_drill_productivity_bonus end) or 0,
               lab_bonus = get(function() return force.laboratory_speed_modifier end) or 0,
               item_stats = get(function() return force.get_item_production_statistics(surface) end),
               fluid_stats = get(function() return force.get_fluid_production_statistics(surface) end)}
  local list = surface.find_entities_filtered{
    force = force, type = TYPES,
    area = {{origin.x - radius, origin.y - radius}, {origin.x + radius, origin.y + radius}}}
  ctx.machines = read_machines(ctx, list)
  local tree = node_of(ctx, item, depth, {})
  local v = verdict_of(tree)
  local out = {at = pos(origin), radius = radius, depth = depth, verdict = v, tree = tree,
               tick = game.tick}
  fit(out)
  return out
end

return trace
