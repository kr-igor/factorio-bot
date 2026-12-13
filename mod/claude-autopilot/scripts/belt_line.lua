-- ap_belt_line: the belt line through one belt, as facts (reads only; honesty.lua's audit list,
-- item 12). Followed both ways (belts.lua: belt_neighbours, undergrounds, splitters; not across a
-- side-load), bounded by MAX_BELTS and the force's sight. No advice.
--
-- Flow: a read takes no game time, so the flow is measured by belt_flow.lua's probe on one plain
-- belt of the line (the belt asked about, else the nearest transport belt along the line): the
-- first read starts it and says measuring / ready_in_s, a read from 2 s on gives the items that
-- left that belt per second on each lane over the last 10 s at most.
-- Per lane: capacity_per_s (the probe belt's tier: belt_speed x 60 x 4 items a lane; yellow 7.5,
-- red 15, blue 22.5, turbo 30) and a state:
--   saturated   occupancy at the probe >= FULL and flow >= SATURATED x capacity
--   backed_up   occupancy >= FULL and a lower flow (the belt is full and held back)
--   starved     occupancy < LOW while an inserter taking from the line waits for items
--   empty       nothing on the lane, nothing moved, no inserter waiting
--   flowing     anything else
-- Before the flow is measured only starved (from the line's fill) is told. demand_per_s: what the
-- machines that the line's inserters feed use at full speed (recipe ingredients x crafting speed
-- / recipe time; they may get some of it from elsewhere); consumers_waiting: those inserters
-- waiting for items (their status).
--
-- Reply: {line = {start, end, belts, length, tiers}, starts? / ends? (several), branches?, loop?,
-- truncated?, lanes = {left = {items, belts_with_items, fill, capacity_per_s, flow_per_s?,
-- flow_items?, occupancy?, state?}, right = ...}, flow = {at, unit_number, measured_s |
-- measuring, ready_in_s}, demand_per_s?, consumers_waiting?, head = {left, right}, tail = {left,
-- right} (the items on the first / last HEAD_TAIL belts of the main thread), entries =
-- [inserter | side_load | splitter], exits = [inserter | side_load_into | splitter | end],
-- junction_risks? = [{kind, at, joins_lane, from, items, unwanted?, mixes_with?, why}] (below)}.

local belts = require("scripts.belts")
local belt_flow = require("scripts.belt_flow")
local contamination = require("scripts.contamination")

local belt_line = {}

belt_line.MAX_BELTS = 3000
belt_line.HEAD_TAIL = 6
belt_line.MAX_LISTED = 40
local CELL = 16
local LANE_SLOTS = 4   -- items one belt tile holds on one lane
belt_line.FULL = 0.85        -- occupancy a full lane reaches (items keep a small gap in motion)
belt_line.SATURATED = 0.9    -- share of the capacity a saturated lane moves
belt_line.LOW = 0.5          -- occupancy under which a lane with waiting consumers is starved
local BELT_FALLBACK = {["transport-belt"] = 0.03125, ["fast-transport-belt"] = 0.0625,
                       ["express-transport-belt"] = 0.09375, ["turbo-transport-belt"] = 0.125}

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local pos_of = belts.pos_of

local function recipe_of(e)
  local r = try(function() return e.get_recipe() end)
  if r == nil and e.type == "furnace" then r = try(function() return e.previous_recipe end) end
  if r == nil then return nil end
  return r.name or r
end

local function desc(e)
  if e == nil or not e.valid then return nil end
  local d = {name = e.name, unit_number = e.unit_number, at = pos_of(e.position)}
  local r = recipe_of(e)
  if r ~= nil then d.recipe = r end
  return d
end

local function merge(into, from)
  for k, v in pairs(from) do into[k] = (into[k] or 0) + v end
end

local function lanes_of(nodes_list)
  local out = {left = {}, right = {}}
  for _, n in ipairs(nodes_list) do
    local li = belts.lane_items(n.e)
    merge(out.left, li.left)
    merge(out.right, li.right)
  end
  return out
end

local function lane_stats(list)
  local out = {left = {items = {}, belts_with_items = 0, fill = 0},
               right = {items = {}, belts_with_items = 0, fill = 0}}
  local total = {left = 0, right = 0}
  for _, n in ipairs(list) do
    local li = belts.lane_items(n.e)
    for _, lane in ipairs({"left", "right"}) do
      local c = 0
      for k, v in pairs(li[lane]) do
        out[lane].items[k] = (out[lane].items[k] or 0) + v
        c = c + v
      end
      if c > 0 then out[lane].belts_with_items = out[lane].belts_with_items + 1 end
      total[lane] = total[lane] + c
    end
  end
  for _, lane in ipairs({"left", "right"}) do
    out[lane].fill = r2(total[lane] / math.max(1, #list * LANE_SLOTS))
  end
  return out
end

belt_line._lane_stats = lane_stats  -- for trace.lua

-- The inserters beside the line: {e, drop = belt node it drops on, pick = node it picks from}.
local function inserters_near(nodes, list, surface, force)
  local cells, found, out = {}, {}, {}
  for _, n in ipairs(list) do
    local cx, cy = math.floor(n.e.position.x / CELL), math.floor(n.e.position.y / CELL)
    cells[cx .. "," .. cy] = {cx, cy}
  end
  for _, c in pairs(cells) do
    local area = {{c[1] * CELL - 1, c[2] * CELL - 1}, {(c[1] + 1) * CELL + 1, (c[2] + 1) * CELL + 1}}
    for _, ins in pairs(surface.find_entities_filtered{type = "inserter", area = area}) do
      if ins.valid and ins.unit_number and not found[ins.unit_number] and ins.force == force then
        found[ins.unit_number] = true
        local drop = try(function() return ins.drop_target end)
        local pick = try(function() return ins.pickup_target end)
        local dn = drop and drop.valid and drop.unit_number and nodes[drop.unit_number]
        local pn = pick and pick.valid and pick.unit_number and nodes[pick.unit_number]
        if dn or pn then out[#out + 1] = {e = ins, drop = dn, pick = pn, drop_e = drop, pick_e = pick} end
      end
    end
  end
  table.sort(out, function(a, b) return a.e.unit_number < b.e.unit_number end)
  return out
end

-- Items a lane of belt `name` carries per second at most: belt_speed (tiles a tick) x 60 x 4.
function belt_line.lane_capacity(name)
  local sp = try(function() return prototypes.entity[name].belt_speed end)
  if type(sp) ~= "number" or sp <= 0 then sp = BELT_FALLBACK[name] or BELT_FALLBACK["transport-belt"] end
  return r2(sp * 60 * LANE_SLOTS)
end

-- What the machines fed by the line's inserters use at full speed, per item, and how many of
-- those inserters wait for items.
local function demand_of(pickers)
  local demand, seen, waiting = {}, {}, 0
  local W = defines.entity_status and defines.entity_status.waiting_for_source_items
  for _, i in ipairs(pickers) do
    local st = try(function() return i.e.status end)
    if W ~= nil and st == W then waiting = waiting + 1 end
    local m = i.drop_e
    if m and m.valid and m.unit_number and not seen[m.unit_number] and not belts.TYPES[m.type] then
      seen[m.unit_number] = true
      local rname = recipe_of(m)
      local r = rname and try(function() return prototypes.recipe[rname] end)
      if r then
        local energy = try(function() return r.energy end) or 0.5
        if energy <= 0 then energy = 0.5 end
        local speed = try(function() return m.crafting_speed end) or 1
        for _, ing in pairs(try(function() return r.ingredients end) or {}) do
          if ing.type ~= "fluid" then
            demand[ing.name] = (demand[ing.name] or 0) + (ing.amount or 1) * speed / energy
          end
        end
      end
    end
  end
  for k, v in pairs(demand) do demand[k] = r2(v) end
  return demand, waiting
end

-- The lane's state from its measured flow (nil: not measured yet; only starved is told).
function belt_line.lane_state(m, fill, has_items, cap, waiting)
  if m == nil then
    if waiting > 0 and fill < belt_line.LOW then return "starved" end
    return nil
  end
  if m.occupancy >= belt_line.FULL then
    if m.flow_per_s >= belt_line.SATURATED * cap then return "saturated" end
    return "backed_up"
  end
  if waiting > 0 and m.occupancy < belt_line.LOW then return "starved" end
  if not has_items and m.flow_per_s == 0 then return "empty" end
  return "flowing"
end

-- Junction risks: where something joins the line (a side-load, an inserter's drop), what happens
-- once the lane it joins has a gap (facts, no advice; belt_line's reply junction_risks):
--   unwanted    items the source can carry that no consumer downstream of the junction takes
--               (contamination.accepts: a machine's recipe ingredients and fuel, a lab's
--               inputs); not told when something downstream takes anything (a chest, a loader,
--               a belt beyond the line or the walk's cap, a side-load into another line) or
--               nothing downstream takes items at all
--   mixes_with  (side-loads) the items the joined lane carries upstream, when the side-load
--               brings an item it does not
-- What a side-load can carry: the items now on the joining belt's line (JOIN_WALK belts of it);
-- an inserter's: the item it holds or its machine makes.
belt_line.JOIN_WALK = 200
belt_line.MAX_RISKS = 8

local function compass(from, to)
  local dx, dy = from.x - to.x, from.y - to.y
  if math.abs(dx) >= math.abs(dy) then return dx > 0 and "east" or "west" end
  return dy > 0 and "south" or "north"
end

local function sorted_keys(t)
  local out = {}
  for k in pairs(t) do out[#out + 1] = k end
  table.sort(out)
  return out
end

local function junction_risks(w, near, inserter_entries, visible)
  local nodes = w.nodes
  local pick_at = {}
  for _, i in ipairs(near) do
    if i.pick then
      local l = pick_at[i.pick.id]
      if l == nil then l = {}; pick_at[i.pick.id] = l end
      l[#l + 1] = i.drop_e
    end
  end
  local dmemo = {}
  local function down(n)
    local m = dmemo[n.id]
    if m == "busy" then return {set = {}, wild = false} end
    if m then return m end
    dmemo[n.id] = "busy"
    local res = {set = {}, wild = n.open or #n.side_out > 0}
    for _, t in ipairs(pick_at[n.id] or {}) do
      local acc = contamination.accepts(t)
      if acc.wild then res.wild = true
      else for k in pairs(acc.set) do res.set[k] = true end end
    end
    for _, o in ipairs(n.outs) do
      local on = nodes[o.unit_number]
      if on == nil then res.wild = true
      else
        local d = down(on)
        res.wild = res.wild or d.wild
        for k in pairs(d.set) do res.set[k] = true end
      end
    end
    dmemo[n.id] = res
    return res
  end
  -- the items on a lane upstream of a node (not on the node itself)
  local umemo = {}
  local function up(n, lane)
    local key = n.id .. lane
    local m = umemo[key]
    if m == "busy" then return {} end
    if m then return m end
    umemo[key] = "busy"
    local res = {}
    for _, i in ipairs(n.ins) do
      local inode = nodes[i.unit_number]
      if inode then
        for k in pairs(belts.lane_items(inode.e)[lane]) do res[k] = true end
        for k in pairs(up(inode, lane)) do res[k] = true end
      end
    end
    umemo[key] = res
    return res
  end
  local out = {}
  local function judge(n, lane, items, rec, how, side)
    local d = down(n)
    local whys = {}
    if not d.wild and next(d.set) ~= nil then
      local bad = {}
      for k in pairs(items) do if not d.set[k] then bad[k] = true end end
      if next(bad) ~= nil then
        rec.unwanted = sorted_keys(bad)
        whys[#whys + 1] = "consumers downstream take only " ..
          table.concat(sorted_keys(d.set), ", ") .. ", not " .. table.concat(rec.unwanted, ", ") ..
          ": it stays on the lane and blocks it"
      end
    end
    if side then
      local main = up(n, lane)
      local new = {}
      for k in pairs(items) do if not main[k] then new[k] = true end end
      if next(main) ~= nil and next(new) ~= nil then
        rec.mixes_with = sorted_keys(main)
        whys[#whys + 1] = "the lane already carries " .. table.concat(rec.mixes_with, ", ") ..
          " from upstream: " .. table.concat(sorted_keys(new), ", ") .. " mixes in"
      end
    end
    if #whys > 0 and #out < belt_line.MAX_RISKS then
      rec.why = how .. "; " .. table.concat(whys, "; ")
      out[#out + 1] = rec
    end
  end
  for _, n in ipairs(w.list) do
    for _, s in ipairs(n.side_in) do
      local items = {}
      local jw = belts.walk(s.from, belt_line.JOIN_WALK, visible)
      for _, jn in ipairs(jw.list) do
        local li = belts.lane_items(jn.e)
        for _, l in ipairs({"left", "right"}) do
          for k, c in pairs(li[l]) do if c > 0 then items[k] = true end end
        end
      end
      if next(items) ~= nil then
        judge(n, s.lane, items,
              {kind = "side_load", at = pos_of(n.e.position), joins_lane = s.lane,
               from = pos_of(s.from.position), items = sorted_keys(items)},
              "a side-load from the " .. compass(s.from.position, n.e.position) .. " fills the " ..
              s.lane .. " lane whenever it has a gap", true)
      end
    end
  end
  for _, ent in ipairs(inserter_entries) do
    local n = ent.node
    if ent.item and n then
      judge(n, ent.lane, {[ent.item] = true},
            {kind = "inserter", at = ent.drops_on, joins_lane = ent.lane, from = ent.at,
             items = {ent.item}},
            "the inserter drops onto the " .. ent.lane .. " lane whenever it has a gap", false)
    end
  end
  return out
end

-- What the line's end touches: the tile in front of a belt that outputs nowhere.
local function end_of(n, surface, nodes)
  local f = belts.front(n.e)
  local at = {x = math.floor(f.x) + 0.5, y = math.floor(f.y) + 0.5}
  local what = "open ground"
  local found = try(function()
    return surface.find_entities_filtered{
      area = {{at.x - 0.4, at.y - 0.4}, {at.x + 0.4, at.y + 0.4}}}
  end)
  for _, o in pairs(found or {}) do
    if o.valid and not (o.unit_number and nodes[o.unit_number]) and o.type ~= "character" and o.type ~= "item-entity"
       and o.type ~= "corpse" and o.type ~= "resource" then
      what = o.name
      local r = recipe_of(o)
      return {kind = "end", at = pos_of(n.e.position), faces = pos_of(at), what = what,
              type = o.type, recipe = r}
    end
  end
  if n.open then what = "a loader or linked belt" end
  return {kind = "end", at = pos_of(n.e.position), faces = pos_of(at), what = what}
end

function belt_line.read(character, start, max, visible, measure)
  local surface = start.surface
  local force = character.force
  max = math.min(max or belt_line.MAX_BELTS, belt_line.MAX_BELTS)
  local w = belts.walk(start, max, visible)
  local list = w.list
  local out = {}
  local tiers, length = {}, 0
  for _, n in ipairs(list) do
    tiers[n.e.name] = (tiers[n.e.name] or 0) + 1
    length = length + 1
    if n.e.type == "underground-belt" and n.e.belt_to_ground_type == "input" then
      local pair = try(function() return n.e.underground_belt_neighbour end)
      if pair and pair.valid then
        length = length + math.max(0, math.floor(math.abs(pair.position.x - n.e.position.x) +
                                                  math.abs(pair.position.y - n.e.position.y)) - 1)
      end
    end
  end
  local first, last = w.order[1], w.order[#w.order]
  out.line = {start = first and pos_of(first.e.position), ["end"] = last and pos_of(last.e.position),
              belts = #list, length = length, tiers = tiers}
  if #w.sources > 1 then
    out.starts = {}
    for i, n in ipairs(w.sources) do
      if i > 6 then break end
      out.starts[i] = pos_of(n.e.position)
    end
  end
  if #w.ends > 1 then
    out.ends = {}
    for i, n in ipairs(w.ends) do
      if i > 6 then break end
      out.ends[i] = pos_of(n.e.position)
    end
  end
  local branches = 0
  for _, n in ipairs(list) do if #n.outs > 1 or #n.ins > 1 then branches = branches + 1 end end
  if branches > 0 then out.branches = branches end
  if w.loop then out.loop = true end
  if w.truncated then out.truncated = true; out.truncated_at = #list end
  if w.hidden then out.hidden_beyond_sight = true end
  out.lanes = lane_stats(list)
  local k = belt_line.HEAD_TAIL
  local head, tail = {}, {}
  for i = 1, math.min(k, #w.order) do head[#head + 1] = w.order[i] end
  for i = math.max(1, #w.order - k + 1), #w.order do tail[#tail + 1] = w.order[i] end
  local hl, tl = lanes_of(head), lanes_of(tail)
  out.head = {belts = #head, left = hl.left, right = hl.right}
  out.tail = {belts = #tail, left = tl.left, right = tl.right}

  local entries, exits = {}, {}
  -- side-loads, splitters and line ends
  for _, n in ipairs(list) do
    for _, s in ipairs(n.side_in) do
      local li = belts.lane_items(s.from)
      local items = {}
      merge(items, li.left)
      merge(items, li.right)
      entries[#entries + 1] = {kind = "side_load", at = pos_of(n.e.position), lane = s.lane,
                               from = pos_of(s.from.position), from_unit = s.from.unit_number,
                               carries = items}
    end
    for _, s in ipairs(n.side_out) do
      exits[#exits + 1] = {kind = "side_load_into", at = pos_of(n.e.position),
                           joins = pos_of(s.to.position), joins_unit = s.to.unit_number,
                           lane = s.lane}
    end
    if n.e.type == "splitter" or n.e.type == "lane-splitter" then
      local sp = {kind = "splitter", at = pos_of(n.e.position), unit_number = n.e.unit_number,
                  name = n.e.name, outputs = #n.outs, inputs = #n.ins}
      local f = try(function() return n.e.splitter_filter end)
      if f ~= nil then sp.filter = f.name or f end
      local ip = try(function() return n.e.splitter_input_priority end)
      local op = try(function() return n.e.splitter_output_priority end)
      if ip ~= nil and ip ~= "none" then sp.input_priority = ip end
      if op ~= nil and op ~= "none" then sp.output_priority = op end
      if f ~= nil and op ~= nil then sp.filter_side = op end
      entries[#entries + 1] = sp
    end
    if n.nout == 0 and #n.outs == 0 and #n.side_out == 0 then
      exits[#exits + 1] = end_of(n, surface, w.nodes)
    elseif #n.outs > 0 and n.nout == 0 then
      exits[#exits + 1] = {kind = "continues", at = pos_of(n.e.position)}
    end
  end
  -- inserters
  local near = inserters_near(w.nodes, list, surface, force)
  local pickers = {}
  for _, i in ipairs(near) do if i.pick then pickers[#pickers + 1] = i end end
  local demand, waiting = demand_of(pickers)
  if next(demand) ~= nil then out.demand_per_s = demand end
  if waiting > 0 then out.consumers_waiting = waiting end
  -- the measured flow at the probe belt (belt_flow.lua)
  local probe = nil
  for _, n in ipairs(list) do
    if n.e.type == "transport-belt" then probe = n.e break end
  end
  local m, ready, why = nil, nil, nil
  if probe and measure ~= false then m, ready, why = belt_flow.measure(probe) end
  local cap = belt_line.lane_capacity((probe or start).name)
  if probe then
    out.flow = {at = pos_of(probe.position), unit_number = probe.unit_number}
    if m then out.flow.measured_s = r2(m.ticks / 60)
    elseif why then out.flow.unknown = why
    elseif ready then out.flow.measuring = true; out.flow.ready_in_s = ready end
  end
  for _, lane in ipairs({"left", "right"}) do
    local L = out.lanes[lane]
    L.capacity_per_s = cap
    local ml = m and m.lanes[lane]
    if ml then
      L.flow_per_s, L.occupancy = ml.flow_per_s, ml.occupancy
      if next(ml.items_per_s) ~= nil then L.flow_items = ml.items_per_s end
    end
    L.state = belt_line.lane_state(ml, L.fill, next(L.items) ~= nil, cap, waiting)
  end
  local ins_entries = {}
  for _, i in ipairs(near) do
    if i.drop then
      local dp = try(function() return i.e.drop_position end)
        or {x = 2 * i.drop.e.position.x - i.e.position.x, y = 2 * i.drop.e.position.y - i.e.position.y}
      local item = try(function()
        local hs = i.e.held_stack
        return hs.valid_for_read and hs.name or nil
      end)
      local src = i.pick_e
      local ent = {kind = "inserter", at = pos_of(i.e.position), unit_number = i.e.unit_number,
                   drops_on = pos_of(i.drop.e.position), lane = belts.lane_at(i.drop.e, dp),
                   item = item, from = desc(src)}
      if item == nil and src and src.valid and not belts.TYPES[src.type] then
        local r = try(function() return src.get_recipe() end)
        local prods = {}
        for _, p in pairs(r and try(function() return r.products end) or {}) do
          if p.type ~= "fluid" then prods[#prods + 1] = p.name end
        end
        if #prods > 0 then ent.item = prods[1] end
      end
      entries[#entries + 1] = ent
      ins_entries[#ins_entries + 1] = {node = i.drop, item = ent.item, lane = ent.lane,
                                       at = ent.at, drops_on = ent.drops_on}
    end
    if i.pick then
      exits[#exits + 1] = {kind = "inserter", at = pos_of(i.e.position), unit_number = i.e.unit_number,
                           picks_from = pos_of(i.pick.e.position), to = desc(i.drop_e)}
    end
  end
  local function trim(list2)
    local cut = #list2 > belt_line.MAX_LISTED
    while #list2 > belt_line.MAX_LISTED do list2[#list2] = nil end
    return cut
  end
  local risks = junction_risks(w, near, ins_entries, visible)
  if #risks > 0 then out.junction_risks = risks end
  if trim(entries) then out.entries_truncated = true end
  if trim(exits) then out.exits_truncated = true end
  out.entries, out.exits = entries, exits
  return out
end

return belt_line
