-- Where a factory is limited, as measured numbers (ap_supply, ap_bottlenecks) and the supply_short
-- game event's tracker. Reads only; nothing here suggests an action: it counts what the machines
-- consume and could make at full speed, sets that against the force's production statistics, and
-- says what each unlocked next tier would change numerically.
--
-- Every number is one a player can see: the production window's rates (get_flow_count, items per
-- minute / 60), a recipe's energy and amounts and a machine's crafting speed (its tooltip), a
-- drill's mining speed and its resource's mining time, a belt's items per second (Factoriopedia),
-- an inserter's rotation speed, the status icons, the inventories of a machine, which entity an
-- inserter picks from and drops to. Demand at full speed = sum over the consumer machines present
-- of ingredient amount * crafting speed / recipe energy (speed modules count through the
-- machine's own crafting speed; productivity is ignored on the demand side).

local observe = require("scripts.observe")
local H = observe._h
local get, r2, json_size = H.get, H.r2, H.json_size

local supply = {}

supply.MAX_BYTES = 3000          -- ap_supply reply
supply.MAX_ITEMS = 10            -- items listed
supply.MAX_ENTRIES = 12          -- ap_bottlenecks entries
supply.MAX_TRACE = 5             -- upstream steps
supply.NEAR_FULL = 0.9           -- a belt lane at >= 90% of capacity

-- 2.1.25 names an assembler short of items item_ingredient_shortage (measured; no_ingredients is
-- the same number's older name)
local STARVED = {no_ingredients = true, item_ingredient_shortage = true,
                 waiting_for_source_items = true, missing_science_packs = true}
local BLOCKED = {full_output = true, waiting_for_space_in_destination = true}
local WORKING = {working = true, normal = true}

-- Tier chains: the next entry is the next tier. Fallback numbers for when the prototype does not
-- answer (the prototypes' own values in 2.1.25).
local CHAINS = {
  {"assembling-machine-1", "assembling-machine-2", "assembling-machine-3"},
  {"stone-furnace", "steel-furnace", "electric-furnace"},
  {"burner-inserter", "inserter", "fast-inserter", "bulk-inserter"},
}
local SPEED_FALLBACK = {["assembling-machine-1"] = 0.5, ["assembling-machine-2"] = 0.75,
                        ["assembling-machine-3"] = 1.25, ["stone-furnace"] = 1,
                        ["steel-furnace"] = 2, ["electric-furnace"] = 2}
-- inserter swings per second chest to chest (rotation speed * 60), items per swing before bonuses
local SWINGS = {["burner-inserter"] = 0.6, inserter = 0.83, ["long-handed-inserter"] = 1.15,
                ["fast-inserter"] = 2.31, ["bulk-inserter"] = 2.31}
local BELT_PREFIX = {"", "fast-", "express-", "turbo-"}
local BELT_FALLBACK = {[""] = 15, ["fast-"] = 30, ["express-"] = 45, ["turbo-"] = 60}

local function next_in_chain(name)
  for _, chain in ipairs(CHAINS) do
    for i, n in ipairs(chain) do
      if n == name then return chain[i + 1] end
    end
  end
  return nil
end

local function belt_split(name)
  for i = #BELT_PREFIX, 2, -1 do
    local p = BELT_PREFIX[i]
    if name:sub(1, #p) == p then return i, name:sub(#p + 1) end
  end
  return 1, name
end

local function unlocked(force, name)
  if name == nil then return false end
  return get(function() return force.recipes[name].enabled end) == true
end

local function proto(name) return get(function() return prototypes.entity[name] end) end

local function crafting_speed_of(name)
  local p = proto(name)
  local v = p and (get(function() return p.get_crafting_speed() end) or
                   get(function() return p.crafting_speed end))
  return v or SPEED_FALLBACK[name]
end

-- items per second of a belt tier, both lanes: belt_speed (tiles per tick) * 60 * 8 items a tile
local function belt_items_s(name)
  local p = proto(name)
  local sp = p and get(function() return p.belt_speed end)
  if sp then return sp * 60 * 8 end
  local i, _ = belt_split(name)
  return BELT_FALLBACK[BELT_PREFIX[i]]
end

local function inserter_items_s(force, name)
  local p = proto(name)
  local rot = p and (get(function() return p.get_inserter_rotation_speed() end) or
                     get(function() return p.inserter_rotation_speed end))
  local swings = rot and rot * 60 or SWINGS[name]
  if swings == nil then return nil end
  local stack = 1
  if name == "bulk-inserter" then
    stack = 2 + (get(function() return force.stack_inserter_capacity_bonus end) or 0)
  else
    stack = 1 + (get(function() return force.inserter_stack_size_bonus end) or 0)
  end
  return swings * stack
end

---------------------------------------------------------------------------- recipes

local function recipe_info(cache, name)
  local c = cache[name]
  if c ~= nil then return c or nil end
  local r = get(function() return prototypes.recipe[name] end)
  if r == nil then cache[name] = false; return nil end
  local info = {energy = r.energy or 0.5, ing = {}, prod = {}}
  for _, i in pairs(r.ingredients or {}) do
    if i.type ~= "fluid" then info.ing[#info.ing + 1] = {name = i.name, amount = i.amount or 0} end
  end
  for _, p in pairs(r.products or {}) do
    if p.type ~= "fluid" then
      local a = p.amount or (((p.amount_min or 0) + (p.amount_max or 0)) / 2)
      info.prod[#info.prod + 1] = {name = p.name, amount = a * (p.probability or 1)}
    end
  end
  if info.energy <= 0 then info.energy = 0.5 end
  cache[name] = info
  return info
end

local function add(t, k, v) t[k] = (t[k] or 0) + v end

local function sorted_pairs(t, by)
  local out = {}
  for k, v in pairs(t) do out[#out + 1] = {k = k, v = v} end
  table.sort(out, function(a, b)
    if a.v ~= b.v then return a.v > b.v end
    return a.k < b.k
  end)
  return out
end

-- {item = n} of the largest `limit` entries
local function top(t, limit)
  local out, n = {}, 0
  for _, kv in ipairs(sorted_pairs(t)) do
    if n >= limit then break end
    out[kv.k] = kv.v
    n = n + 1
  end
  return next(out) and out or nil
end

---------------------------------------------------------------------------- production statistics

local function rates(force, surface, items)
  local out = {}
  local ok, stats = pcall(function() return force.get_item_production_statistics(surface) end)
  local idx = defines.flow_precision_index.one_minute
  for _, n in ipairs(items) do
    local function flow(cat)
      if not ok then return 0 end
      return (get(function()
        return stats.get_flow_count{name = n, category = cat, precision_index = idx}
      end) or 0) / 60
    end
    out[n] = {produced = flow("input"), consumed = flow("output")}
  end
  return out
end

---------------------------------------------------------------------------- the machines

local MACHINE_FIND = {"assembling-machine", "furnace", "mining-drill"}

local function find_machines(force, surface, area, types)
  local f = {force = force, type = types}
  if area then f.area = {{area.x1, area.y1}, {area.x2, area.y2}} end
  return surface.find_entities_filtered(f)
end

-- What the machines of `list` make and take at full speed.
--   cons[item] = {demand (per s), consumers, starved (machines lacking it)}
--   prod[item] = {possible (per s), producers, working, starved, blocked, lacking {item = n},
--                 names {machine name = n}, statuses {status = n}}
--   ore[item]  = {drills, rate, working, blocked, depleted, statuses {status = n}}
--   depleted_drills = drills with no resource under them
local function scan(force, list, cache)
  local cons, prod, ore = {}, {}, {}
  local depleted_total = 0
  local bonus = get(function() return force.mining_drill_productivity_bonus end) or 0
  local function slot(t, k, init)
    local s = t[k]
    if s == nil then s = init; t[k] = s end
    return s
  end
  for _, e in pairs(list) do
    if e.valid then
      local t = e.type
      local st = observe.status_name(get(function() return e.status end))
      if t == "mining-drill" then
        local target = get(function() return e.mining_target end)
        local mp = target and get(function() return target.prototype.mineable_properties end)
        local out_name = mp and mp.products and mp.products[1] and mp.products[1].name
        if target == nil or st == "no_minable_resources" then
          depleted_total = depleted_total + 1
        elseif out_name and mp.mining_time then
          local speed = get(function() return e.prototype.get_mining_speed() end) or
                        get(function() return e.prototype.mining_speed end) or 0.5
          local o = slot(ore, out_name, {drills = 0, rate = 0, working = 0, blocked = 0,
                                         depleted = 0, statuses = {}})
          add(o.statuses, st or "unknown", 1)
          o.drills = o.drills + 1
          o.rate = o.rate + speed / mp.mining_time * (1 + bonus)
          if WORKING[st] then o.working = o.working + 1 end
          if BLOCKED[st] then o.blocked = o.blocked + 1 end
        end
      else
        local rname = H.recipe_name_of(e)
        local info = rname and recipe_info(cache, rname)
        if info then
          local speed = get(function() return e.crafting_speed end) or crafting_speed_of(e.name) or 1
          local crafts = speed / info.energy
          local lacks = nil
          if STARVED[st] then
            lacks = H.lacks_of(e, rname, observe.contents(e).input)
          end
          for _, ing in ipairs(info.ing) do
            local c = slot(cons, ing.name, {demand = 0, consumers = 0, starved = 0})
            c.demand = c.demand + ing.amount * crafts
            c.consumers = c.consumers + 1
            if lacks and lacks[ing.name] then c.starved = c.starved + 1 end
          end
          local pb = 1 + (get(function() return e.productivity_bonus end) or 0)
          for _, p in ipairs(info.prod) do
            local o = slot(prod, p.name, {possible = 0, producers = 0, working = 0, starved = 0,
                                          blocked = 0, lacking = {}, names = {}, statuses = {}})
            add(o.statuses, st or "unknown", 1)
            o.possible = o.possible + p.amount * pb * crafts
            o.producers = o.producers + 1
            add(o.names, e.name, 1)
            if WORKING[st] then o.working = o.working + 1 end
            if STARVED[st] then
              o.starved = o.starved + 1
              for ing in pairs(lacks or {}) do add(o.lacking, ing, 1) end
            end
            if BLOCKED[st] then o.blocked = o.blocked + 1 end
          end
        end
      end
    end
  end
  return cons, prod, ore, depleted_total
end

local function fit(out, lists, limit)
  local size = json_size(out)
  if size <= limit then return end
  out.truncated = true
  while size > limit do
    local longest
    for _, l in ipairs(lists) do
      if #l > 0 and (longest == nil or #l > #longest) then longest = l end
    end
    if longest == nil then return end
    longest[#longest] = nil
    size = json_size(out)
  end
end

---------------------------------------------------------------------------- ap_supply

-- ap_supply {items?, area?}: per item, produced and consumed per second (the force's production
-- statistics, last minute: the whole force, every surface machine and hand included), demand at
-- full speed of the consumer machines in the area (default: every machine of the force on the
-- surface), ratio produced / demand, starved (consumer machines in the area short of it); then
-- the shortest-supplied item traced upstream.
function supply.supply(force, surface, area, wanted)
  local cache = {}
  local list = find_machines(force, surface, area, MACHINE_FIND)
  local cons, prod, ore, depleted = scan(force, list, cache)
  local names, explicit = {}, wanted and #wanted > 0
  if explicit then
    for _, n in ipairs(wanted) do names[#names + 1] = n end
  else
    for n in pairs(cons) do names[#names + 1] = n end
  end
  local rate = rates(force, surface, names)
  local items = {}
  for _, n in ipairs(names) do
    local c = cons[n] or {demand = 0, consumers = 0, starved = 0}
    local r = rate[n]
    local e = {item = n, produced_s = r2(r.produced), consumed_s = r2(r.consumed),
               demand_s = r2(c.demand), starved = c.starved, consumers = c.consumers}
    if c.demand > 0 then e.ratio = r2(r.produced / c.demand) end
    items[#items + 1] = e
  end
  table.sort(items, function(a, b)
    local ra, rb = a.ratio or 1e9, b.ratio or 1e9
    if (a.starved > 0) ~= (b.starved > 0) then return a.starved > 0 end
    if ra ~= rb then return ra < rb end
    return a.item < b.item
  end)
  local total = #items
  for i = #items, supply.MAX_ITEMS + 1, -1 do items[i] = nil end
  local out = {items = items, tick = game.tick}
  if total > #items then out.items_total = total end
  if area then out.area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2} end
  -- the shortest-supplied: starved consumers first, else the lowest ratio under 1
  local pick = nil
  for _, e in ipairs(items) do
    if e.starved > 0 or (e.ratio and e.ratio < 1) then pick = e; break end
  end
  if pick then out.trace = supply.trace(force, surface, pick.item, prod, ore, depleted, rate, cons) end
  fit(out, {items, out.trace and out.trace.steps or {}}, supply.MAX_BYTES)
  return out
end

-- The producers of `item` in the scan, then of what they lack the most, down to ore and drills.
function supply.trace(force, surface, item, prod, ore, depleted, rate0, cons)
  local steps, seen = {}, {}
  local cur = item
  while cur and #steps < supply.MAX_TRACE and not seen[cur] do
    seen[cur] = true
    local r = rate0[cur] or rates(force, surface, {cur})[cur]
    local p, o = prod[cur], ore[cur]
    local step = {item = cur, actual_s = r2(r.produced)}
    if p then
      step.producers = p.producers
      step.machines = p.names
      step.possible_s = r2(p.possible)
      step.working, step.starved, step.full_output = p.working, p.starved, p.blocked
      local lack = top(p.lacking, 3)
      step.lacking = lack
      step.statuses = top(p.statuses, 6)
      steps[#steps + 1] = step
      -- continue with what the most producers lack
      local best, bn = nil, 0
      for _, kv in ipairs(sorted_pairs(p.lacking)) do
        if kv.v > bn then best, bn = kv.k, kv.v end
      end
      cur = best
      if cur and rate0[cur] == nil then rate0[cur] = rates(force, surface, {cur})[cur] end
    elseif o then
      step.drills = o.drills
      step.ore_s = r2(o.rate)
      step.working, step.full_output = o.working, o.blocked
      step.statuses = top(o.statuses, 6)
      if depleted > 0 then step.depleted_drills = depleted end
      steps[#steps + 1] = step
      cur = nil
    else
      step.note = "no machine of the area makes it"
      if depleted > 0 then step.depleted_drills = depleted end
      steps[#steps + 1] = step
      cur = nil
    end
  end
  return {item = item, steps = steps}
end

---------------------------------------------------------------------------- ap_bottlenecks

local function group_label(e, rname)
  if rname then return rname end
  local target = get(function() return e.mining_target end)
  if target then return target.name end
  if e.type == "mining-drill" then return "no resource under it" end
  return nil
end

-- What upgrading `name` to its next unlocked tier would do to a group: returns next name and its
-- crafting speed, or nil.
local function next_machine(force, name)
  local n = next_in_chain(name)
  if n and unlocked(force, n) then return n, crafting_speed_of(n) end
  return nil
end

-- The ingredients a faster group would need that the force's production does not cover (per s).
local function input_short(info, delta_crafts, rate, area_cons)
  local out = {}
  for _, ing in ipairs(info.ing) do
    local after = (area_cons[ing.name] and area_cons[ing.name].demand or 0) +
                  ing.amount * delta_crafts
    local r = rate[ing.name]
    if r and r.produced < after then
      out[#out + 1] = {item = ing.name, produced_s = r2(r.produced), demand_after_s = r2(after)}
    end
  end
  return #out > 0 and out or nil
end

function supply.bottlenecks(force, surface, area)
  local box = {{area.x1, area.y1}, {area.x2, area.y2}}
  local found = surface.find_entities_filtered{area = box, force = force}
  local cache = {}
  local machines, inserters, belts, groups = {}, {}, {}, {}
  local mlist = {}
  for _, e in pairs(found) do
    if e.valid then
      local t = e.type
      if t == "inserter" then inserters[#inserters + 1] = e
      elseif t == "transport-belt" or t == "underground-belt" then belts[#belts + 1] = e
      elseif t == "assembling-machine" or t == "furnace" or t == "mining-drill" or t == "lab" then
        mlist[#mlist + 1] = e
      end
    end
  end
  local cons, prod, ore = scan(force, mlist, cache)
  -- the items the stats are asked about: everything consumed in the area
  local names = {}
  for n in pairs(cons) do names[#names + 1] = n end
  local rate = rates(force, surface, names)
  local starved_item = {}   -- item -> machines of the area short of it
  for n, c in pairs(cons) do starved_item[n] = c.starved end

  -- machine groups
  local per_machine = {}    -- unit_number -> {need_in, need_out, in_cap, out_cap, group}
  for _, e in ipairs(mlist) do
    local t = e.type
    local st = observe.status_name(get(function() return e.status end)) or "unknown"
    local rname = (t == "assembling-machine" or t == "furnace") and H.recipe_name_of(e) or nil
    local label = group_label(e, rname)
    if t == "lab" or label then
      local key = e.name .. "|" .. (label or "")
      local g = groups[key]
      if g == nil then
        g = {name = e.name, recipe = rname, label = label, type = t, count = 0, sum_cs = 0,
             c = {speed = 0, input = 0, output = 0, depleted = 0, other = 0, ok = 0},
             lacks = {}, speed_units = 0, order = #groups + 1}
        groups[key] = g
        groups[#groups + 1] = g
      end
      g.count = g.count + 1
      g.sum_cs = g.sum_cs + (get(function() return e.crafting_speed end) or 0)
      local cat
      local lacks = nil
      if WORKING[st] then
        if rname then
          local inv = observe.contents(e)
          lacks = H.lacks_of(e, rname, inv.input)
          cat = lacks == nil and "speed" or "ok"
        else
          cat = "ok"
        end
      elseif STARVED[st] then
        cat = "input"
        if rname then lacks = H.lacks_of(e, rname, observe.contents(e).input) end
        for it in pairs(lacks or {}) do add(g.lacks, it, 1) end
      elseif BLOCKED[st] then cat = "output"
      elseif st == "no_minable_resources" then cat = "depleted"
      else cat = "other" end
      g.c[cat] = g.c[cat] + 1
      if cat == "speed" then g.speed_units = g.speed_units + 1 end
      if rname then
        local info = recipe_info(cache, rname)
        if info then
          local sp = get(function() return e.crafting_speed end) or 1
          local need_in = 0
          for _, ing in ipairs(info.ing) do need_in = need_in + ing.amount * sp / info.energy end
          local need_out = 0
          for _, p in ipairs(info.prod) do need_out = need_out + p.amount * sp / info.energy end
          per_machine[e.unit_number] = {need_in = need_in, need_out = need_out, in_cap = 0,
                                        out_cap = 0, in_n = 0, out_n = 0, group = g,
                                        ins = {}, outs = {}, info = info, speed = sp}
        end
      end
    end
  end
  local entries = {}
  for _, g in ipairs(groups) do
    local worst, wn = nil, 0
    for _, cat in ipairs({"input", "output", "speed", "depleted", "other"}) do
      if g.c[cat] > wn then worst, wn = cat, g.c[cat] end
    end
    if worst then
      local en = {kind = "machine", name = g.name, recipe = g.recipe or g.label, count = g.count,
                  limit = worst, affected = wn, counts = {}}
      for cat, n in pairs(g.c) do if n > 0 and cat ~= "ok" then en.counts[cat] = n end end
      if worst == "input" then en.lacks = top(g.lacks, 3) end
      local info = g.recipe and recipe_info(cache, g.recipe)
      local avg = g.count > 0 and g.sum_cs / g.count or 0
      -- items per second the affected machines would make at full speed (output of the recipe)
      local per = info and info.prod[1] and info.prod[1].amount * avg / info.energy or 0
      en.gap_s = r2(wn * per)
      if worst == "speed" and info then
        local nname, nspeed = next_machine(force, g.name)
        local cur = crafting_speed_of(g.name)
        if nname and nspeed and cur and cur > 0 and avg > 0 then
          local factor = nspeed / cur
          local after = avg * factor
          local delta_crafts = wn * (after - avg) / info.energy
          en.next = {name = nname, crafting_speed = r2(nspeed), from_speed = r2(cur),
                     item = info.prod[1] and info.prod[1].name,
                     now_s = r2(wn * info.prod[1].amount * avg / info.energy),
                     after_s = r2(wn * info.prod[1].amount * after / info.energy)}
          en.next.input_short = input_short(info, delta_crafts, rate, cons)
          en.gap_s = r2(en.next.after_s - en.next.now_s)
        end
      end
      entries[#entries + 1] = en
    end
  end

  -- inserters: which machines they feed and take from, at their estimated items per second
  local ins_est = {}
  for _, e in ipairs(inserters) do
    local rate_each = ins_est[e.name]
    if rate_each == nil then
      rate_each = inserter_items_s(force, e.name) or false
      ins_est[e.name] = rate_each
    end
    if rate_each then
      local drop = get(function() return e.drop_target end)
      local pick = get(function() return e.pickup_target end)
      local d = drop and per_machine[drop.unit_number]
      if d then
        d.in_cap = d.in_cap + rate_each; d.in_n = d.in_n + 1; add(d.ins, e.name, 1)
      end
      local p = pick and per_machine[pick.unit_number]
      if p then
        p.out_cap = p.out_cap + rate_each; p.out_n = p.out_n + 1; add(p.outs, e.name, 1)
      end
    end
  end
  local igroups = {}
  for _, m in pairs(per_machine) do
    for _, side in ipairs({"input", "output"}) do
      local n = side == "input" and m.in_n or m.out_n
      local have = side == "input" and m.in_cap or m.out_cap
      local need = side == "input" and m.need_in or m.need_out
      if n > 0 and have < need * 0.999 then
        local names_t = side == "input" and m.ins or m.outs
        local iname = sorted_pairs(names_t)[1].k
        local key = m.group.name .. "|" .. (m.group.label or "") .. "|" .. side .. "|" .. iname
        local ig = igroups[key]
        if ig == nil then
          ig = {g = m.group, side = side, inserter = iname, machines = 0, have = 0, need = 0,
                n = 0, info = m.info}
          igroups[key] = ig
          igroups[#igroups + 1] = ig
        end
        ig.machines = ig.machines + 1
        ig.have = ig.have + have
        ig.need = ig.need + need
        ig.n = ig.n + n
      end
    end
  end
  for _, ig in ipairs(igroups) do
    local each = ins_est[ig.inserter]
    local en = {kind = "inserter", feeds = ig.g.recipe or ig.g.name, machine = ig.g.name,
                side = ig.side, inserter = ig.inserter, inserters = ig.n,
                machines = ig.machines, have_s = r2(ig.have), need_s = r2(ig.need),
                gap_s = r2(ig.need - ig.have), limit = "inserter",
                estimate = "rotation speed x stack size, chest to chest"}
    local nname = next_in_chain(ig.inserter)
    if nname and unlocked(force, nname) then
      local neach = inserter_items_s(force, nname)
      if neach then
        local after = ig.n * neach
        en.next = {name = nname, each_s = r2(neach), from_each_s = r2(each),
                   have_s = r2(after), resulting_s = r2(math.min(ig.need, after))}
        if ig.side == "input" and ig.info then
          local mult = math.min(ig.need, after) / ig.need
          local ingredient_short = {}
          for _, ing in ipairs(ig.info.ing) do
            local r = rate[ing.name]
            local d = cons[ing.name] and cons[ing.name].demand or 0
            if r and r.produced < d then
              ingredient_short[#ingredient_short + 1] = {item = ing.name,
                produced_s = r2(r.produced), demand_s = r2(d)}
            end
          end
          if #ingredient_short > 0 then en.next.input_short = ingredient_short end
          en.next.share_of_need = r2(mult)
        end
      end
    end
    entries[#entries + 1] = en
  end

  -- belts: lanes dense enough to be at capacity
  local runs = H.belt_runs(belts, true)
  for _, r in ipairs(runs) do
    local fl, fr = r.fill.left, r.fill.right
    if math.max(fl, fr) >= supply.NEAR_FULL then
      local cap = belt_items_s(r.name) or 0
      local main, mn = nil, 0
      for _, lane in ipairs({"left", "right"}) do
        for it, c in pairs(r.items[lane]) do
          if c > mn then main, mn = it, c end
        end
      end
      local lanes_full = (fl >= supply.NEAR_FULL and 1 or 0) + (fr >= supply.NEAR_FULL and 1 or 0)
      local en = {kind = "belt", name = r.name, from = r.from, to = r.to, belts = r.belts,
                  fill = r.fill, state = r.state, capacity_s = r2(cap),
                  at_capacity_s = r2(cap / 2 * lanes_full), item = main,
                  estimate = "lane density x belt speed; a full belt that is not moving carries nothing"}
      local lacking = main and starved_item[main] or 0
      if lacking == 0 then
        -- a dense lane with no machine in the area short of its item: whatever takes the items
        -- takes less than comes, or the belt is stopped; a faster belt would change nothing seen
        en.limit = "full"
      else
        en.limit = "belt_capacity"
        if lacking > 0 then en.starved_downstream = lacking end
        local prefix, base = belt_split(r.name)
        local nname = BELT_PREFIX[prefix + 1] and (BELT_PREFIX[prefix + 1] .. base)
        if nname and unlocked(force, nname) then
          local ncap = belt_items_s(nname) or 0
          en.next = {name = nname, capacity_s = r2(ncap), at_capacity_s = r2(ncap / 2 * lanes_full)}
          en.gap_s = r2((ncap - cap) / 2 * lanes_full)
          if main then
            local sup = rate[main] or rates(force, surface, {main})[main]
            if sup.produced < ncap / 2 * lanes_full then
              en.next.supply_short = {item = main, produced_s = r2(sup.produced)}
            end
          end
        end
      end
      en.gap_s = en.gap_s or 0
      entries[#entries + 1] = en
    end
  end

  table.sort(entries, function(a, b)
    if a.gap_s ~= b.gap_s then return a.gap_s > b.gap_s end
    if a.kind ~= b.kind then return a.kind < b.kind end
    return (a.name or "") < (b.name or "")
  end)
  local total = #entries
  for i = #entries, supply.MAX_ENTRIES + 1, -1 do entries[i] = nil end
  local out = {area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2},
               entries = entries, tick = game.tick}
  if total > #entries then out.entries_total = total end
  fit(out, {entries}, observe.MAX_BYTES)
  return out
end

---------------------------------------------------------------------------- supply_short tracker

-- Incremental: SUPPLY_CHUNKS chunks of the surface are read per tick; a pass over every generated
-- chunk starts every PASS_TICKS. A starved machine (no_ingredients / waiting_for_source_items)
-- is counted against each item it lacks (two crafts' worth, as area_status's `lacks`); how long
-- it has been starved on that item is kept per machine across passes. At the end of a pass an
-- item with >= MIN_MACHINES machines starved on it for >= STARVED_TICKS raises supply_short
-- (at most once per ALERT_GAP_TICKS per item), with the item's produced (production statistics,
-- last minute) and demanded (consumers at full speed, from the same pass) items per second, and
-- `at`: one starved machine's position (where ap_trace starts).
supply.CHUNKS_PER_TICK = 20
supply.PASS_TICKS = 1800
supply.MIN_MACHINES = 5
supply.STARVED_TICKS = 3 * 60 * 60
supply.ALERT_GAP_TICKS = 10 * 60 * 60

function supply.new_state()
  return {since = {}, alerted = {}}
end

local function start_pass(st, surface)
  local chunks = {}
  pcall(function()
    for c in surface.get_chunks() do chunks[#chunks + 1] = {c.x, c.y} end
  end)
  st.pass = {chunks = chunks, i = 1, starved = {}, groups = {}, cache = {}, where = {}}
end

local function finish_pass(st, force, surface, push)
  local pass = st.pass
  st.pass = nil
  st.next_pass = game.tick + supply.PASS_TICKS
  local now = game.tick
  local since = {}
  local count = {}
  for key, items in pairs(pass.starved) do
    local old = st.since[key] or {}
    local fresh = {}
    for item in pairs(items) do
      local s = old[item] or now
      fresh[item] = s
      if now - s >= supply.STARVED_TICKS then add(count, item, 1) end
    end
    since[key] = fresh
  end
  st.since = since
  for item, n in pairs(count) do
    if n >= supply.MIN_MACHINES and
       (st.alerted[item] == nil or now - st.alerted[item] >= supply.ALERT_GAP_TICKS) then
      st.alerted[item] = now
      local demand = 0
      for _, g in pairs(pass.groups) do
        for _, ing in ipairs(g.info.ing) do
          if ing.name == item then demand = demand + ing.amount * g.speed / g.info.energy * g.n end
        end
      end
      local r = rates(force, surface, {item})[item]
      push({event = "supply_short", item = item, machines = n, at = (pass.where or {})[item],
            produced_per_s = r2(r.produced), demand_per_s = r2(demand)})
    end
  end
end

local function read_chunk(st, force, surface, cx, cy)
  local pass = st.pass
  local list = surface.find_entities_filtered{
    area = {{cx * 32, cy * 32}, {cx * 32 + 32, cy * 32 + 32}}, force = force,
    type = {"assembling-machine", "furnace"}}
  for _, e in pairs(list) do
    if e.valid then
      local rname = H.recipe_name_of(e)
      local info = rname and recipe_info(pass.cache, rname)
      if info then
        local speed = get(function() return e.crafting_speed end) or 1
        local gk = rname .. "|" .. speed
        local g = pass.groups[gk]
        if g == nil then g = {info = info, speed = speed, n = 0}; pass.groups[gk] = g end
        g.n = g.n + 1
        local status = get(function() return e.status end)
        local sn = observe.status_name(status)
        if sn ~= nil and STARVED[sn] and sn ~= "missing_science_packs" then
          local lacks = H.lacks_of(e, rname, observe.contents(e).input)
          if lacks then
            local t = {}
            for item in pairs(lacks) do
              t[item] = true
              pass.where = pass.where or {}  -- a pass begun before `where` existed
              if pass.where[item] == nil then
                pass.where[item] = {x = math.floor(e.position.x * 10 + 0.5) / 10,
                                    y = math.floor(e.position.y * 10 + 0.5) / 10}
              end
            end
            pass.starved[e.unit_number] = t
          end
        end
      end
    end
  end
end

-- One tick of the tracker. `push(event)` adds a game event.
function supply.tick(st, force, surface, push)
  if st.pass == nil then
    if game.tick >= (st.next_pass or 0) then start_pass(st, surface) end
    return
  end
  local pass = st.pass
  local last = math.min(pass.i + supply.CHUNKS_PER_TICK - 1, #pass.chunks)
  for i = pass.i, last do
    local c = pass.chunks[i]
    read_chunk(st, force, surface, c[1], c[2])
  end
  pass.i = last + 1
  if pass.i > #pass.chunks then finish_pass(st, force, surface, push) end
end

return supply
