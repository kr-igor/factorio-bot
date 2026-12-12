-- Logistic networks, robots and pending construction: the `network` read (ap_network), the
-- personal roboport's state (observe_self), and the construction_stalled alert (watch.lua calls
-- tick). Reads only; it changes nothing (honesty.lua's audit list, item R).
--
-- What a ghost or a deconstruction order waits for is one of:
--   no_coverage     no roboport's construction area covers it (no network can reach it);
--   no_robots       a network covers it but has no construction robots at all;
--   missing_items   a covering network holds fewer of the ghost's item than the ghosts of that
--                   item (in the examined set) need: {item, have, need}.
-- A ghost with none of these is waiting for robots that are busy or on the way.
--
-- network read: {networks = [{id, personal?, roboports, positions, coverage, construction =
--   {available, total}, logistic = {available, total}, charging, waiting_to_charge, stationed,
--   storage = {items, kinds, top = [{name, count}]}}], more_networks?, pending = {ghosts,
--   by_name, deconstruct, deconstruct_by_name}, blocked = {examined, no_coverage?, no_robots?,
--   missing_items?}, personal?}.
-- construction_stalled: {count, oldest_minutes, groups = [{reason, item?, count, oldest_minutes,
--   places = [{x, y, count}], example}], more_groups?}: ghosts that have had the same reason for
--   at least STALL_TICKS. A sweep (sweep.lua's chunk cursor, one per CHECK_TICKS) classifies PER_TICK
--   ghosts per game tick: bounded per tick, no cap on the ghosts; sweep_s says how long it took.

local honesty = require("scripts.honesty")
local sweep = require("scripts.sweep")

local construction = {}

construction.MAX_NETWORKS = 8
construction.MAX_EXAMINED = 400       -- ghosts classified per read
construction.TOP_ITEMS = 10
construction.MAX_NAMES = 10
construction.DEFAULT_RADIUS = 64
construction.MAX_RADIUS = 128
construction.CHECK_TICKS = 900        -- between the alert's scans
construction.PER_TICK = 20            -- ghosts the alert classifies per game tick
construction.STALL_TICKS = 10800      -- three game minutes with the same reason
construction.REMIND_TICKS = 18000
construction.MAX_GROUPS = 5
construction.CELL = 32

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

local function top(counts, n)
  local list = {}
  for name, c in pairs(counts) do list[#list + 1] = {name = name, count = c} end
  table.sort(list, function(a, b)
    if a.count ~= b.count then return a.count > b.count end
    return a.name < b.name
  end)
  while #list > n do list[#list] = nil end
  return list
end

local function networks_of(force, surface)
  local by_surface = try(function() return force.logistic_networks end)
  local list = by_surface and by_surface[surface.name]
  return list or {}
end

local function robots(net, kind)
  local total = try(function() return net["all_" .. kind .. "_robots"] end) or 0
  local avail = try(function() return net["available_" .. kind .. "_robots"] end) or 0
  return {available = avail, total = total}
end

local function describe(net)
  local out = {id = try(function() return net.network_id end)}
  local cells = try(function() return net.cells end) or {}
  local roboports, charging, waiting, stationed = 0, 0, 0, 0
  local positions = {}
  local x1, y1, x2, y2
  for _, cell in ipairs(cells) do
    if try(function() return cell.mobile end) then
      out.personal = true
    else
      roboports = roboports + 1
    end
    charging = charging + (try(function() return cell.charging_robot_count end) or 0)
    waiting = waiting + (try(function() return cell.to_charge_robot_count end) or 0)
    stationed = stationed + (try(function() return cell.stationed_construction_robot_count end) or 0)
    local owner = try(function() return cell.owner end)
    local p = owner and try(function() return owner.position end)
    local radius = try(function() return cell.construction_radius end) or 0
    if p then
      if #positions < 5 and not try(function() return cell.mobile end) then
        positions[#positions + 1] = {x = r1(p.x), y = r1(p.y)}
      end
      x1 = math.min(x1 or p.x - radius, p.x - radius)
      y1 = math.min(y1 or p.y - radius, p.y - radius)
      x2 = math.max(x2 or p.x + radius, p.x + radius)
      y2 = math.max(y2 or p.y + radius, p.y + radius)
    end
  end
  out.roboports, out.positions = roboports, positions
  if x1 then out.coverage = {x1 = math.floor(x1), y1 = math.floor(y1), x2 = math.ceil(x2),
                             y2 = math.ceil(y2)} end
  out.construction, out.logistic = robots(net, "construction"), robots(net, "logistic")
  out.charging, out.waiting_to_charge, out.stationed = charging, waiting, stationed
  local counts, items, kinds = {}, 0, 0
  for _, s in pairs(try(function() return net.get_contents() end) or {}) do
    counts[s.name] = (counts[s.name] or 0) + s.count
  end
  for _, c in pairs(counts) do items, kinds = items + c, kinds + 1 end
  out.storage = {items = items, kinds = kinds, top = top(counts, construction.TOP_ITEMS)}
  return out
end

-- The networks of the force on the surface that reach `point` (within radius of a cell).
local function near(nets, point, radius)
  if point == nil then return nets end
  local out = {}
  for _, net in ipairs(nets) do
    for _, cell in ipairs(try(function() return net.cells end) or {}) do
      local owner = try(function() return cell.owner end)
      local p = owner and try(function() return owner.position end)
      local reach = radius + (try(function() return cell.construction_radius end) or 0)
      if p and math.abs(p.x - point.x) <= reach and math.abs(p.y - point.y) <= reach then
        out[#out + 1] = net
        break
      end
    end
  end
  return out
end

---------------------------------------------------------------------------- what a ghost waits for

local function covering(force, surface, pos)
  return try(function()
    return surface.find_logistic_networks_by_construction_area(pos, force)
  end) or {}
end

local function items_of(ghost)
  local proto = try(function() return ghost.ghost_prototype end)
  local list = proto and try(function() return proto.items_to_place_this end) or {}
  return list
end

-- State of one classification pass: need[netid][item] running demand.
function construction.new_pass()
  return {need = {}}
end

-- {reason, item?, have?, need?} for a ghost (or a deconstruction order: needs_items false), or nil
-- when nothing blocks it.
function construction.classify(force, surface, e, pass, needs_items)
  local nets = covering(force, surface, e.position)
  if #nets == 0 then return {reason = "no_coverage"} end
  local best = nets[1]
  local any = false
  for _, n in ipairs(nets) do
    if (try(function() return n.all_construction_robots end) or 0) > 0 then best, any = n, true; break end
  end
  if not any then return {reason = "no_robots"} end
  if needs_items == false then return nil end
  local id = try(function() return best.network_id end) or 0
  local per = pass.need[id]
  if per == nil then per = {}; pass.need[id] = per end
  for _, it in ipairs(items_of(e)) do
    per[it.name] = (per[it.name] or 0) + (it.count or 1)
    local have = try(function() return best.get_item_count(it.name) end) or 0
    if have < per[it.name] then
      return {reason = "missing_items", item = it.name, have = have, need = per[it.name]}
    end
  end
  return nil
end

local function add_name(map, name)
  map[name] = (map[name] or 0) + 1
end

local GHOST_TYPES = {"entity-ghost", "tile-ghost"}

local function area_of(point, radius)
  if point == nil then return nil end
  return {{point.x - radius, point.y - radius}, {point.x + radius, point.y + radius}}
end

-- What waits for robots in the area (or on the whole surface): counts, and what blocks it.
local function pending(force, surface, point, radius)
  local area = area_of(point, radius)
  local ghosts = surface.find_entities_filtered{area = area, force = force, type = GHOST_TYPES}
  local by_name = {}
  for _, g in ipairs(ghosts) do add_name(by_name, g.ghost_name or g.name) end
  local decon = surface.find_entities_filtered{area = area, to_be_deconstructed = true}
  local sight = honesty.sight(force, surface)
  local decon_by_name, n_decon, orders = {}, 0, {}
  for _, e in ipairs(decon) do
    if e.valid and sight.position(e.position) then
      n_decon = n_decon + 1
      add_name(decon_by_name, e.name)
      orders[#orders + 1] = e
    end
  end
  local out = {ghosts = #ghosts, by_name = top(by_name, construction.MAX_NAMES),
               deconstruct = n_decon, deconstruct_by_name = top(decon_by_name, construction.MAX_NAMES)}
  local blocked = {examined = 0}
  local pass = construction.new_pass()
  local function note(kind, e, why)
    local b = blocked[kind]
    if b == nil then b = {count = 0, sample = {}}; blocked[kind] = b end
    b.count = b.count + 1
    if #b.sample < 3 then b.sample[#b.sample + 1] = {x = r1(e.position.x), y = r1(e.position.y)} end
  end
  local items = {}
  local function look(e, needs_items)
    if blocked.examined >= construction.MAX_EXAMINED then return end
    blocked.examined = blocked.examined + 1
    local why = construction.classify(force, surface, e, pass, needs_items)
    if why == nil then return end
    if why.reason == "missing_items" then
      local m = items[why.item]
      if m == nil then m = {ghosts = 0, have = why.have, need = 0}; items[why.item] = m end
      m.ghosts = m.ghosts + 1
      m.need = math.max(m.need, why.need)
    else
      note(why.reason, e)
    end
  end
  for _, g in ipairs(ghosts) do look(g, true) end
  for _, e in ipairs(orders) do look(e, false) end
  if next(items) then blocked.missing_items = items end
  if #ghosts + #orders > blocked.examined then blocked.not_examined = #ghosts + #orders - blocked.examined end
  return out, blocked
end

---------------------------------------------------------------------------- personal roboport

-- The character's own roboport network, or nil when its armour has none.
function construction.personal(character)
  local cell = try(function() return character.logistic_cell end)
  if cell == nil then return nil end
  local net = try(function() return cell.logistic_network end)
  if net == nil then return nil end
  local out = {id = try(function() return net.network_id end)}
  out.construction, out.logistic = robots(net, "construction"), robots(net, "logistic")
  out.robots_out = math.max(0, out.construction.total - (try(function()
    return cell.stationed_construction_robot_count end) or 0))
  out.charging = try(function() return cell.charging_robot_count end) or 0
  local radius = try(function() return cell.construction_radius end) or 0
  out.construction_radius = radius
  local p = character.position
  local n = 0
  for _ in ipairs(character.surface.find_entities_filtered{
      area = {{p.x - radius, p.y - radius}, {p.x + radius, p.y + radius}},
      force = character.force, type = GHOST_TYPES}) do n = n + 1 end
  out.ghosts_in_range = n
  local counts = {}
  for _, s in pairs(try(function() return net.get_contents() end) or {}) do
    counts[s.name] = (counts[s.name] or 0) + s.count
  end
  out.storage_top = top(counts, 5)
  return out
end

---------------------------------------------------------------------------- the read

-- args {x?, y?, radius?}: see the header. `character` is the run's character (its personal
-- network); force and surface its own.
function construction.read(force, surface, character, args)
  local point = nil
  local radius = construction.DEFAULT_RADIUS
  if args.x ~= nil then
    point = {x = args.x, y = args.y}
    radius = math.min(args.radius or radius, construction.MAX_RADIUS)
  end
  local nets = near(networks_of(force, surface), point, radius)
  local out = {networks = {}}
  for i, net in ipairs(nets) do
    if i > construction.MAX_NETWORKS then out.more_networks = #nets - construction.MAX_NETWORKS; break end
    out.networks[i] = describe(net)
  end
  out.pending, out.blocked = pending(force, surface, point, radius)
  if point then out.area = {x = point.x, y = point.y, radius = radius} end
  if character ~= nil and character.valid then out.personal = construction.personal(character) end
  return out
end

---------------------------------------------------------------------------- construction_stalled

local function cell_of(p)
  return math.floor(p.x / construction.CELL), math.floor(p.y / construction.CELL)
end

local function key_of(why)
  return why.reason .. "|" .. (why.item or "")
end

-- Adds a ghost that has waited STALL_TICKS or more to the sweep's tally (as the sweep visits it).
local function tally(acc, u, tick)
  if not (u.reason and tick - u.since >= construction.STALL_TICKS) then return end
  local k = key_of(u)
  local g = acc.groups[k]
  if g == nil then
    g = {reason = u.reason, item = u.item, count = 0, oldest = 0, cells = {}, example = u.pos}
    acc.groups[k] = g
    acc.order[#acc.order + 1] = g
  end
  g.count = g.count + 1
  acc.total = acc.total + 1
  local age = tick - u.since
  g.oldest = math.max(g.oldest, age)
  acc.oldest = math.max(acc.oldest, age)
  local cx, cy = cell_of(u.pos)
  local ck = cx .. "," .. cy
  local c = g.cells[ck]
  if c == nil then
    c = {x = cx * construction.CELL + construction.CELL / 2,
         y = cy * construction.CELL + construction.CELL / 2, count = 0}
    g.cells[ck] = c
  end
  c.count = c.count + 1
end

local function report(st, tick, push, acc)
  local order, total, oldest = acc.order, acc.total, acc.oldest
  if total == 0 then st.reported, st.reported_tick = {}, nil; return end
  table.sort(order, function(a, b)
    if a.count ~= b.count then return a.count > b.count end
    return key_of(a) < key_of(b)
  end)
  local fresh = false
  for _, g in ipairs(order) do
    if not st.reported[key_of(g)] then fresh = true end
  end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= construction.REMIND_TICKS
  if not (fresh or remind) then return end
  st.reported_tick = tick
  local out = {}
  for i = 1, math.min(#order, construction.MAX_GROUPS) do
    local g = order[i]
    st.reported[key_of(g)] = true
    local places = {}
    for _, c in pairs(g.cells) do places[#places + 1] = c end
    table.sort(places, function(a, b)
      if a.count ~= b.count then return a.count > b.count end
      if a.x ~= b.x then return a.x < b.x end
      return a.y < b.y
    end)
    while #places > 3 do places[#places] = nil end
    out[i] = {reason = g.reason, item = g.item, count = g.count,
              oldest_minutes = math.floor(g.oldest / 3600), places = places,
              example = {x = r1(g.example.x), y = r1(g.example.y)}}
  end
  local ev = {event = "construction_stalled", count = total, sweep_s = sweep.seconds(st.sweep_ticks),
              oldest_minutes = math.floor(oldest / 3600), groups = out}
  if #order > #out then ev.more_groups = #order - #out end
  push(ev)
end

-- Called every game tick by watch.lua with its storage table `d` (d.construction is ours).
-- A sweep (sweep.lua's chunk cursor) starts every CHECK_TICKS and classifies PER_TICK ghosts per
-- tick, whatever their number: every ghost is visited, a sweep lasts as long as there are ghosts.
function construction.tick(d, force, surface, push)
  local tick = game.tick
  local st = d.construction
  if st == nil then
    st = {units = {}, lasts = {}, reported = {}}
    d.construction = st
  end
  local cur
  if not sweep.active(st, surface) then
    local last = st.lasts[sweep.index(surface)]
    if last ~= nil and tick - last < construction.CHECK_TICKS then return end
    st.lasts[sweep.index(surface)] = tick
    cur = sweep.cursor(d, st, surface, tick)
    cur.scratch = {pass = construction.new_pass(), no = sweep.stamp(st),
                   acc = {groups = {}, order = {}, total = 0, oldest = 0}}
  else
    cur = st.cursors[sweep.index(surface)]
  end
  local function find(area)
    return surface.find_entities_filtered{force = force, type = GHOST_TYPES, area = area}
  end
  local batch, done, ticks = sweep.next(st, surface, cur, find, construction.PER_TICK, tick)
  local sc = cur.scratch
  local sight = honesty.sight(force, surface)
  for _, g in ipairs(batch) do
    if g.valid and g.unit_number and sight.position(g.position) then
      local n = g.unit_number
      local why = construction.classify(force, surface, g, sc.pass, true)
      local u = st.units[n]
      if why == nil then
        st.units[n] = nil
      else
        if u == nil or u.reason ~= why.reason or u.item ~= why.item then
          u = {since = tick, reason = why.reason, item = why.item, s = sweep.index(surface),
               pos = {x = g.position.x, y = g.position.y}}
          st.units[n] = u
        end
        u.sw = sc.no
        tally(sc.acc, u, tick)
      end
    end
  end
  if not done then return end
  sweep.prune(st.units, sc.no, sweep.index(surface))
  st.sweep_ticks = ticks
  report(st, tick, push, sc.acc)
end

return construction
