-- The belt_contaminated alert (watch.lua calls tick): a belt line that carries an item no consumer
-- along it can use. Reads only; it changes nothing (honesty.lua's audit list, item 12). Facts, no
-- advice.
--
-- A line is the belts connected to a seed belt (a belt some inserter of the force picks from, so
-- only lines near the force's machines are ever looked at), followed both ways through belts,
-- undergrounds and splitters (belt_neighbours; an underground entrance to its exit). An item on a
-- belt of the line is contaminating when no consumer DOWNSTREAM of that belt takes it. Consumers:
--   assembling machine / rocket silo   the ingredients of its recipe (a machine with none takes
--                      nothing and is no consumer), plus its fuel if it burns;
--   furnace            the ingredients of every recipe its crafting categories allow, plus fuel;
--   lab                its lab_inputs;   boiler: its fuel (items of a fuel category it burns);
--   anything else an inserter drops into (a chest, a turret, a belt, the ground ...): takes
--                      everything (a wildcard), as does a line end that is not a belt (a loader, a
--                      linked belt) or that lies beyond the followed belts (unknown).
-- Nothing is flagged on a line with no consumer of a known kind downstream, or one with a loop
-- (a sushi belt is mixed on purpose).
--
-- Lanes (belts.lua): the items of a belt are read per lane (left / right of the way it runs) and
-- followed downstream lane by lane (a side-load puts both lanes of the joining belt on the near
-- lane of the belt it joins). An item no consumer downstream takes is contaminating on a lane
-- only when it is in the way there: the same lane carries (upstream of it or on it) an item the
-- consumers do take, which it blocks; or nothing the consumers take reaches that belt at all
-- (the whole line brings the wrong thing). A lane that holds only an item nobody takes, beside a
-- lane of what they take, blocks nothing and is not flagged. Furnaces take the ingredients of
-- their recipes and fuel (coal beside ore is no contamination); the game's 2.1 prototype names
-- are `recipe.categories` and `item.fuel_categories` (lists; older games had the singular).
--
-- The entry (where the item first appears): from the most upstream contaminated belt H of the item,
--   1. an inserter dropping onto a contaminated belt of the item, that holds it, or picks from a
--      machine whose recipe makes it or from a belt that carries it: via "inserter from <name>",
--      enters_at = the inserter, line_at = the belt it drops on;
--   2. else following the item downstream from H (on to the next belt even if the item has not
--      reached it) to the first belt that also has an input without the item: a merge, via "transport-belt side-load from the <side>" (or "splitter"),
--      enters_at = the last belt carrying only the item, line_at = the belt it joins;
--   3. else entry_unknown = true, line_at = H, and suspects (when any): up to MAX_SUSPECTS
--      inserters dropping on any belt of the line that hold the item, or pick it from a chest or
--      a finished-output slot holding it, an assembler making it or a belt carrying it, nearest
--      to H first: {x, y, unit_number, why}.
--
-- belt_contaminated: {item, lane ("left" | "right" | "both": where it sits, looking along the
--   belts' way), line_at {x, y}, enters_at? {x, y}, via?, entry_unknown?,
--   consumers_on_line [items consumers downstream of line_at take that are on the followed belts,
--   <= MAX_LISTED], belts (contaminated belts of the item)}. One event per line and item. It is
-- raised when found in CONFIRM_PASSES passes in a row, then again after REMIND_TICKS while it
-- persists. A line is told apart by its smallest belt unit_number (line_id), so one that flickers
-- between passes is still the same line: one event per line and item, a reminder at most every
-- REMIND_TICKS (10 game minutes) however often it vanishes and comes back, a new line or item at
-- once. At most MAX_EVENTS per pass.
-- contamination.in_area(area) gives the confirmed ones inside an area (area_status).
--
-- Bounds and cost: a pass starts every CHECK_TICKS (after the last one ended) and walks the force's
-- inserters with sweep.lua's chunk cursor, per tick: INDEX_PER_TICK inserters indexed (their pickup
-- and drop targets), then lines, NODES_PER_TICK belts read each (items of its transport lines,
-- neighbours); the evaluation of a line is one tick of table work with no game reads. At most
-- MAX_NODES belts per line (one line is bounded, the number of lines is not: every seed belt of the
-- factory is followed, the pass lasts as long as the factory is big; belt_contaminated carries sweep_s,
-- the pass's duration); a belt already
-- in a line of the pass is not read again. State: storage.watch.contam.

local sweep = require("scripts.sweep")
local belts = require("scripts.belts")
local honesty = require("scripts.honesty")

local contamination = {}

contamination.CHECK_TICKS = 1800
contamination.CONFIRM_PASSES = 2
contamination.REMIND_TICKS = 36000   -- 10 game minutes
contamination.INDEX_PER_TICK = 40
contamination.NODES_PER_TICK = 30
contamination.MAX_NODES = 300
contamination.MAX_EVENTS = 3
contamination.MAX_LISTED = 6
contamination.MAX_SUSPECTS = 3
contamination.MAX_AREA = 3

local BELT_TYPES = {["transport-belt"] = true, ["underground-belt"] = true, ["splitter"] = true,
                    ["lane-splitter"] = true}
local STRICT_TYPES = {["assembling-machine"] = true, ["rocket-silo"] = true, furnace = true,
                      lab = true, boiler = true}

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function pos_of(p) return {x = r2(p.x), y = r2(p.y)} end

local cache = {}   -- prototype name -> {possible = set, fuel = set}; prototype reads only
function contamination.reset_cache() cache = {} end

---------------------------------------------------------------------------- what a target takes

-- The names of a prototype property that is a list, a set or (older games) one name.
local function names_of(v)
  local out = {}
  if type(v) == "string" then out[v] = true
  elseif type(v) == "table" then
    for k, x in pairs(v) do
      if type(k) == "string" and x == true then out[k] = true
      elseif type(x) == "string" then out[x] = true
      elseif type(x) == "table" and x.name then out[x.name] = true end
    end
  end
  return out
end
local function recipe_categories(r)
  local c = names_of(try(function() return r.categories end))
  if next(c) == nil then c = names_of(try(function() return r.category end)) end
  return c
end
local function item_fuel_categories(item)
  local c = names_of(try(function() return item.fuel_categories end))
  if next(c) == nil then c = names_of(try(function() return item.fuel_category end)) end
  return c
end

local function fuel_set(e)
  local proto = e.prototype
  local key = "fuel|" .. e.name
  local hit = cache[key]
  if hit then return hit end
  local out = {}
  local burner = try(function() return proto.burner_prototype end)
  local cats = burner and names_of(try(function() return burner.fuel_categories end))
  if cats and next(cats) ~= nil then
    for iname, item in pairs(prototypes.item) do
      local v = try(function() return item.fuel_value end)
      if type(v) == "number" and v > 0 then
        for c in pairs(item_fuel_categories(item)) do
          if cats[c] then out[iname] = true end
        end
      end
    end
  end
  cache[key] = out
  return out
end

local function add_ingredients(set, recipe)
  for _, ing in pairs(try(function() return recipe.ingredients end) or {}) do
    if ing.type ~= "fluid" then set[ing.name] = true end
  end
end

local function possible_set(e)
  local key = "possible|" .. e.name
  local hit = cache[key]
  if hit then return hit end
  local cats = names_of(try(function() return e.prototype.crafting_categories end))
  local out = {}
  for _, r in pairs(prototypes.recipe or {}) do
    for c in pairs(recipe_categories(r)) do
      if cats[c] then add_ingredients(out, r) break end
    end
  end
  cache[key] = out
  return out
end

-- {wild = true} | {set = {item = true}, consumer = true} | {set = {}} for an inserter's drop target.
local function accepts_of(t)
  if t == nil or not t.valid or not STRICT_TYPES[t.type] then return {wild = true} end
  local set = {}
  local kind = t.type
  if kind == "assembling-machine" or kind == "rocket-silo" then
    local r = try(function() return t.get_recipe() end)
    if r == nil then return {set = set} end
    add_ingredients(set, r)
  elseif kind == "furnace" then
    for k in pairs(possible_set(t)) do set[k] = true end
  elseif kind == "lab" then
    for _, n in pairs(try(function() return t.prototype.lab_inputs end) or {}) do set[n] = true end
  end
  for k in pairs(fuel_set(t)) do set[k] = true end
  return {set = set, consumer = true}
end

contamination.accepts = accepts_of   -- (belt_line.lua's junction risks)

---------------------------------------------------------------------------- reading a belt

local function valid_belt(e)
  return e and e.valid and BELT_TYPES[e.type] and e.unit_number ~= nil or false
end

-- The belt a node reads: items on its lanes, belts into and out of it, and the lane each edge
-- fills where it is a side-load (belts.side_load).
local function read_node(e)
  local n = {e = e, id = e.unit_number, items = {}, ins = {}, outs = {}, accept = {}, consumers = 0,
             open = false, drops = {}, lanes = belts.lane_items(e), in_lane = {}}
  for _, lane in ipairs({"left", "right"}) do
    for k in pairs(n.lanes[lane]) do n.items[k] = true end
  end
  local ins, outs, open = belts.neighbours(e)
  n.ins, n.outs, n.open = ins, outs, open
  for _, i in ipairs(ins) do n.in_lane[i.unit_number] = belts.side_load(i, e) or false end
  return n
end

local function compass(from, to)
  local dx, dy = from.x - to.x, from.y - to.y
  if math.abs(dx) >= math.abs(dy) then return dx > 0 and "east" or "west" end
  return dy > 0 and "south" or "north"
end

---------------------------------------------------------------------------- evaluating a line

-- The line's nodes (id -> node) against the inserter index: the flagged items, as findings.
-- Why an inserter could be putting `item` on the line: it holds it, or its pickup holds it in a
-- chest or a finished-output slot, makes it (an assembler's recipe), or is a belt carrying it.
local function feeds_item(ins, item)
  local holds = try(function()
    local hs = ins.e.held_stack
    return hs.valid_for_read and hs.name == item
  end)
  if holds then return "holds " .. item end
  local src = ins.pickup
  if src == nil or not src.valid then return nil end
  if src.type == "assembling-machine" then
    local r = try(function() return src.get_recipe() end)
    for _, p in pairs(r and try(function() return r.products end) or {}) do
      if p.name == item then return "from " .. src.name .. " making " .. item end
    end
  end
  if BELT_TYPES[src.type] then
    for i = 1, 2 do
      local line = try(function() return src.get_transport_line(i) end)
      for _, it in pairs(line and try(function() return line.get_contents() end) or {}) do
        if it.name == item then return "from a belt carrying " .. item end
      end
    end
    return nil
  end
  for _, inv in ipairs(try(function() return honesty.entity_inventories(src) end) or {}) do
    if inv.class == "chest" or inv.class == "output" then
      local c = try(function() return inv.inventory.get_item_count(item) end)
      if type(c) == "number" and c > 0 then return "from " .. src.name .. " holding " .. item end
    end
  end
  return nil
end

-- When the entry is unknown: the inserters dropping on any belt of the line that could be putting
-- the item there (feeds_item), nearest to the contaminated head first, at most MAX_SUSPECTS.
local function suspects(pass, nodes, item, head)
  local out = {}
  for _, n in pairs(nodes) do
    for _, ins in ipairs(pass.drop[n.id] or {}) do
      if ins.e.valid then
        local why = feeds_item(ins, item)
        if why then
          local p = ins.e.position
          out[#out + 1] = {x = r2(p.x), y = r2(p.y), unit_number = ins.e.unit_number, why = why,
                           d = (p.x - head.e.position.x) ^ 2 + (p.y - head.e.position.y) ^ 2}
        end
      end
    end
  end
  table.sort(out, function(a, b)
    if a.d ~= b.d then return a.d < b.d end
    return (a.unit_number or 0) < (b.unit_number or 0)
  end)
  for i = #out, contamination.MAX_SUSPECTS + 1, -1 do out[i] = nil end
  for _, o in ipairs(out) do o.d = nil end
  return out
end

local function evaluate(a, pass)
  local nodes = a.nodes
  a.line_id = nil
  for id in pairs(nodes) do
    if a.line_id == nil or id < a.line_id then a.line_id = id end
  end
  for _, n in pairs(nodes) do
    local kept = {}
    for _, o in ipairs(n.outs) do
      if nodes[o.unit_number] == nil then n.open = true   -- beyond the followed belts
      else kept[#kept + 1] = o end
    end
    n.outs = kept
    for _, p in ipairs(pass.pick[n.id] or {}) do
      local acc = accepts_of(p.target)
      if acc.wild then n.open = true
      else
        if acc.consumer then n.consumers = n.consumers + 1 end
        for k in pairs(acc.set) do n.accept[k] = true end
      end
    end
  end
  -- downstream acceptance, memoised; a loop ends the evaluation
  local state, loops = {}, false
  local function down(n)
    local s = state[n.id]
    if s == "busy" then loops = true return {set = {}, wild = false, consumer = false} end
    if s then return s end
    state[n.id] = "busy"
    local res = {set = {}, wild = n.open, consumer = n.consumers > 0}
    for k in pairs(n.accept) do res.set[k] = true end
    for _, o in ipairs(n.outs) do
      local d = down(nodes[o.unit_number])
      res.wild = res.wild or d.wild
      res.consumer = res.consumer or d.consumer
      for k in pairs(d.set) do res.set[k] = true end
    end
    state[n.id] = res
    return res
  end
  local order = {}
  for _, n in pairs(nodes) do order[#order + 1] = n end
  table.sort(order, function(x, y)
    if x.e.position.y ~= y.e.position.y then return x.e.position.y < y.e.position.y end
    return x.e.position.x < y.e.position.x
  end)
  local present = {}
  for _, n in ipairs(order) do
    down(n)
    for k in pairs(n.items) do present[k] = true end
  end
  if loops then return {} end
  -- what can be on each lane of a belt, from upstream (memoised): its own items on the lane, and
  -- what its inputs bring onto it (a side-load: both lanes of the joining belt, onto the near lane)
  local upstate = {}
  local function up(n)
    local s2 = upstate[n.id]
    if s2 == "busy" then return {left = {}, right = {}} end
    if s2 then return s2 end
    upstate[n.id] = "busy"
    local res = {left = {}, right = {}}
    for _, lane in ipairs({"left", "right"}) do
      for k in pairs(n.lanes[lane]) do res[lane][k] = true end
    end
    for _, i in ipairs(n.ins) do
      local inode = nodes[i.unit_number]
      if inode then
        local u = up(inode)
        local side = n.in_lane[i.unit_number]
        if side then
          for _, l2 in ipairs({"left", "right"}) do
            for k in pairs(u[l2]) do res[side][k] = true end
          end
        else
          for _, lane in ipairs({"left", "right"}) do
            for k in pairs(u[lane]) do res[lane][k] = true end
          end
        end
      end
    end
    upstate[n.id] = res
    return res
  end
  -- bad[item][id] = node; bad_lane[item][lane] = true. An item no consumer downstream takes is
  -- contaminating on a lane of a belt when it is in the way there: the lane carries (or is fed
  -- with) something the consumers do take, or nothing they take reaches the belt on any lane.
  local bad, items, bad_lane = {}, {}, {}
  for _, n in ipairs(order) do
    local d = state[n.id]
    if d.consumer and not d.wild then
      local u = up(n)
      local wanted_any = false
      for _, lane in ipairs({"left", "right"}) do
        for k in pairs(u[lane]) do if d.set[k] then wanted_any = true end end
      end
      for _, lane in ipairs({"left", "right"}) do
        for k in pairs(n.lanes[lane]) do
          if not d.set[k] then
            local blocks = not wanted_any
            for y in pairs(u[lane]) do
              if y ~= k and d.set[y] then blocks = true end
            end
            if blocks then
              if bad[k] == nil then bad[k] = {}; bad_lane[k] = {}; items[#items + 1] = k end
              bad[k][n.id] = n
              bad_lane[k][lane] = true
            end
          end
        end
      end
    end
  end
  table.sort(items)
  local findings = {}
  for _, item in ipairs(items) do
    local b = bad[item]
    local list, head = {}, nil
    for _, n in ipairs(order) do
      if b[n.id] then
        list[#list + 1] = n
        local fed = false
        for _, i in ipairs(n.ins) do
          if b[i.unit_number] then fed = true end
        end
        if not fed and head == nil then head = n end
      end
    end
    head = head or list[1]
    local f = {item = item, belts = #list, line_at = pos_of(head.e.position),
               lane = (bad_lane[item].left and bad_lane[item].right) and "both" or
                      (bad_lane[item].left and "left" or "right"),
               line_id = a.line_id}
    -- 1. an inserter dropping the item onto a contaminated belt
    for _, n in ipairs(list) do
      for _, ins in ipairs(pass.drop[n.id] or {}) do
        local src = ins.pickup
        local holds = try(function()
          local hs = ins.e.held_stack
          return hs.valid_for_read and hs.name == item
        end)
        local makes = false
        if src ~= nil and src.valid and not holds then
          local r = src.type == "assembling-machine" and try(function() return src.get_recipe() end)
          for _, p in pairs(r and try(function() return r.products end) or {}) do
            if p.name == item then makes = true end
          end
          if not makes and BELT_TYPES[src.type] and nodes[src.unit_number] then
            makes = nodes[src.unit_number].items[item] == true
          end
        end
        if holds or makes then
          f.via = "inserter from " .. ((src and src.valid) and src.name or "unknown")
          f.enters_at = pos_of(ins.e.position)
          f.line_at = pos_of(n.e.position)
          break
        end
      end
      if f.via then break end
    end
    -- 2. a merge: the first belt downstream of H that also has an input without the item
    if not f.via then
      local cur, seen = head, {}
      while cur and not seen[cur.id] and not f.via do
        seen[cur.id] = true
        local nxt = nil   -- the next belt: one still carrying the item first, else any
        for _, o in ipairs(cur.outs) do
          local on = nodes[o.unit_number]
          if on and (nxt == nil or (b[on.id] and not b[nxt.id])) then nxt = on end
        end
        if nxt == nil then break end
        for _, i in ipairs(nxt.ins) do
          local inode = nodes[i.unit_number]
          if i.unit_number ~= cur.id and inode and not inode.items[item] then
            f.line_at = pos_of(nxt.e.position)
            f.enters_at = pos_of(cur.e.position)
            if nxt.e.type == "splitter" or nxt.e.type == "lane-splitter" then
              f.via = nxt.e.type .. " input from the " .. compass(cur.e.position, nxt.e.position)
            else
              f.via = nxt.e.name .. " side-load from the " ..
                      compass(cur.e.position, nxt.e.position)
            end
            break
          end
        end
        if not b[nxt.id] then break end
        cur = nxt
      end
    end
    if not f.via then
      f.entry_unknown = true
      local sus = suspects(pass, nodes, item, head)
      if #sus > 0 then f.suspects = sus end
    end
    -- what the consumers downstream of line_at take, among the items on the followed belts
    local at = nil
    for _, n in ipairs(order) do
      local p = pos_of(n.e.position)
      if p.x == f.line_at.x and p.y == f.line_at.y then at = n break end
    end
    local took = {}
    for k in pairs(at and state[at.id].set or {}) do
      if present[k] and k ~= item then took[#took + 1] = k end
    end
    table.sort(took)
    while #took > contamination.MAX_LISTED do took[#took] = nil end
    f.consumers_on_line = took
    findings[#findings + 1] = f
  end
  return findings
end

---------------------------------------------------------------------------- the pass

local function new_pass(d, force, surface)
  local pass = {pick = {}, drop = {}, seeds = {}, seed_i = 1, started = game.tick,
                seed_seen = {}, covered = {}, nodes_read = 0, found = {}, a = nil, phase = "index"}
  pass.cur = sweep.cursor(d, pass, surface, game.tick)
  return pass
end

-- The force's inserters, INDEX_PER_TICK a tick, walked by sweep.lua's chunk cursor: every
-- inserter of the factory is indexed (no cap), the pass lasts as long as the factory is big.
local function index_step(pass, force, surface)
  local function find(area)
    return surface.find_entities_filtered{force = force, type = "inserter", area = area}
  end
  local batch, done = sweep.next(pass, surface, pass.cur, find, contamination.INDEX_PER_TICK,
                                 game.tick)
  for _, e in ipairs(batch) do
    if e.valid then
      local pick = try(function() return e.pickup_target end)
      local drop = try(function() return e.drop_target end)
      if valid_belt(pick) then
        local l = pass.pick[pick.unit_number]
        if l == nil then l = {}; pass.pick[pick.unit_number] = l end
        l[#l + 1] = {ins = e, target = drop}
        if not pass.seed_seen[pick.unit_number] then
          pass.seed_seen[pick.unit_number] = true
          pass.seeds[#pass.seeds + 1] = pick
        end
      end
      if valid_belt(drop) then
        local l = pass.drop[drop.unit_number]
        if l == nil then l = {}; pass.drop[drop.unit_number] = l end
        l[#l + 1] = {e = e, pickup = pick}
      end
    end
  end
  if done then pass.phase = "lines" end
end

-- A line is read over several ticks: a belt or inserter of it removed in between makes the
-- reading stale (any read of a removed entity raises). The line is then not judged this pass.
local function line_intact(a, pass)
  for _, n in pairs(a.nodes) do
    if not n.e.valid then return false end
    for _, list in ipairs({n.outs, n.ins}) do
      for _, o in ipairs(list) do if not o.valid then return false end end
    end
    for _, ins in ipairs(pass.drop[n.id] or {}) do
      if not ins.e.valid then return false end
    end
  end
  return true
end

local function lines_step(pass)
  local a = pass.a
  if a == nil then
    while pass.seed_i <= #pass.seeds do
      local s = pass.seeds[pass.seed_i]
      pass.seed_i = pass.seed_i + 1
      if s.valid and not pass.covered[s.unit_number] then
        a = {nodes = {}, queue = {s}, head = 1, count = 0}
        pass.a = a
        break
      end
    end
    if a == nil then return true end
  end
  local budget = contamination.NODES_PER_TICK
  while budget > 0 and a.head <= #a.queue and a.count < contamination.MAX_NODES and
        true do
    local e = a.queue[a.head]
    a.head = a.head + 1
    if e.valid and a.nodes[e.unit_number] == nil and not pass.covered[e.unit_number] then
      local n = read_node(e)
      a.nodes[n.id] = n
      a.count = a.count + 1
      pass.nodes_read = pass.nodes_read + 1
      budget = budget - 1
      for _, o in ipairs(n.outs) do a.queue[#a.queue + 1] = o end
      for _, i in ipairs(n.ins) do a.queue[#a.queue + 1] = i end
    end
  end
  if a.head > #a.queue or a.count >= contamination.MAX_NODES then
    for id in pairs(a.nodes) do pass.covered[id] = true end
    if line_intact(a, pass) then
      for _, f in ipairs(evaluate(a, pass)) do pass.found[#pass.found + 1] = f end
    end
    pass.a = nil
  end
  return false
end

local function key_of(f) return f.item .. "|" .. tostring(f.line_id) end

local function finish(st, pass, push)
  local tick = game.tick
  local seen, confirmed = {}, {}
  local fresh = 0
  for _, f in ipairs(pass.found) do
    local k = key_of(f)
    seen[k] = true
    st.count[k] = (st.count[k] or 0) + 1
    if st.count[k] >= contamination.CONFIRM_PASSES then
      confirmed[#confirmed + 1] = f
      local last = st.reported[k]
      if (last == nil or tick - last >= contamination.REMIND_TICKS) and
         fresh < contamination.MAX_EVENTS then
        st.reported[k] = tick
        fresh = fresh + 1
        local ev = {event = "belt_contaminated"}
        for k2, v in pairs(f) do ev[k2] = v end
        ev.line_id = nil
        ev.sweep_s = sweep.seconds(tick - pass.started)
        push(ev)
      end
    end
  end
  for k in pairs(st.count) do
    if not seen[k] then st.count[k] = nil end   -- (it must be seen CONFIRM_PASSES in a row again)
  end
  -- what was reported is forgotten only well after its reminder would be due: a line that
  -- flickers between passes is not told again before REMIND_TICKS have passed
  for k, t in pairs(st.reported) do
    if not seen[k] and tick - t >= 3 * contamination.REMIND_TICKS then st.reported[k] = nil end
  end
  st.found = confirmed
end

-- One tick of work; `d` is watch's storage table (d.contam is ours).
function contamination.tick(d, force, surface, push)
  local st = d.contam
  if st == nil then
    st = {count = {}, reported = {}, found = {}, last = game.tick - contamination.CHECK_TICKS}
    d.contam = st
  end
  local pass = st.pass
  if pass == nil then
    if game.tick - st.last < contamination.CHECK_TICKS then return end
    st.last = game.tick
    pass = new_pass(d, force, surface)
    st.pass = pass
  end
  if pass.phase == "index" then
    index_step(pass, force, surface)
  elseif lines_step(pass) then
    st.pass = nil
    finish(st, pass, push)
  end
end

-- The confirmed contaminations whose line_at or enters_at lies inside area {x1, y1, x2, y2}.
function contamination.in_area(area)
  local d = storage.watch
  local st = d and d.contam
  local out = {}
  if st == nil then return out end
  local function inside(p)
    return p ~= nil and p.x >= area.x1 and p.x < area.x2 and p.y >= area.y1 and p.y < area.y2
  end
  for _, f in ipairs(st.found) do
    if inside(f.line_at) or inside(f.enters_at) then
      out[#out + 1] = f
      if #out >= contamination.MAX_AREA then break end
    end
  end
  return out
end

return contamination
