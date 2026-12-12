-- ap_belt_line: the belt line through one belt, as facts (reads only; honesty.lua's audit list,
-- item 12). Followed both ways (belts.lua: belt_neighbours, undergrounds, splitters; not across a
-- side-load), bounded by MAX_BELTS and the force's sight. No advice, and no flow measured: a read
-- takes no game time, so it gives the items per lane at the head and the tail of the line.
--
-- Reply: {line = {start, end, belts, length, tiers}, starts? / ends? (several), branches?, loop?,
-- truncated?, lanes = {left = {items, belts_with_items, fill}, right = ...}, head = {left, right},
-- tail = {left, right} (the items on the first / last HEAD_TAIL belts of the main thread),
-- entries = [inserter | side_load | splitter], exits = [inserter | side_load_into | splitter
-- | end]}.

local belts = require("scripts.belts")

local belt_line = {}

belt_line.MAX_BELTS = 3000
belt_line.HEAD_TAIL = 6
belt_line.MAX_LISTED = 40
local CELL = 16
local LANE_SLOTS = 4   -- items one belt tile holds on one lane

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

function belt_line.read(character, start, max, visible)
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
  for _, i in ipairs(inserters_near(w.nodes, list, surface, force)) do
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
  if trim(entries) then out.entries_truncated = true end
  if trim(exits) then out.exits_truncated = true end
  out.entries, out.exits = entries, exits
  out.note = "a read takes no game time: items per lane at the head and the tail, not a flow"
  return out
end

return belt_line
