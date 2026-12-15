-- The base as robots keep it: construction coverage over every site, robots against the work,
-- target stocks and requests filled, storage room, and destroyed buildings rebuilt. The
-- `network {logistics}` read, `network {targets}` (the force's target stock per surface: the
-- agent's own list, mod storage), `network {ready}` (is the surface ready to be left to its
-- robots) and four alerts (watch.lua calls tick). Reads only, but for the targets list, which is
-- the mod's own storage (honesty.lua's audit list, R).
--
-- A sweep (sweep.lua's chunk cursor, one per surface, every CHECK_TICKS) visits PER_TICK of the
-- force's entities per game tick and keeps a snapshot of what it saw:
--   gaps        buildings no roboport's construction area covers (a personal roboport does not
--               count: it leaves with the character), by 32-tile cell, joined into sites (cells
--               that touch); rails, poles, pipes and belts between sites are not counted (a
--               line between outposts is not a site);
--   unfilled    requester and buffer chests holding less than they request, per item, with the
--               tick it was first seen short;
--   congestion  roboports with QUEUE_CONGESTED or more robots waiting to charge;
--   storage     storage chests' slots and free slots per network;
--   jobs        ghosts inside construction coverage (robots' work waiting).
-- Live at each read and each check (cheap: a few calls per network and target): the networks'
-- robots, and the targets against the networks' contents. Destroyed buildings come from
-- on_post_entity_died (the ghost the game leaves when create_ghost_on_entity_death is on),
-- kept per surface (MAX_DEATHS) and classified at the read as construction.lua does.
--
-- Alerts (each with `surface`, debounced: once per key, again after REMIND_TICKS while it
-- lasts, rearmed when it clears):
--   logistics_short  a target item below its minimum for SHORT_TICKS, or a request unfilled for
--                    UNFILLED_TICKS: {count, items = [{item, kind = target | request, have,
--                    want, minutes, chests?, place?}], more?}.
--   robots_short     for CONFIRM_CHECKS sweeps: covered jobs over JOBS_PER_ROBOT per robot (or
--                    jobs and no robot), a congested charging queue, or old unfilled requests
--                    with no logistic robot free: {reasons, construction, logistic, jobs,
--                    congested, waiting_to_charge, worst = [{x, y, waiting}]}.
--   storage_full     a network's storage chests over STORAGE_FULL of their slots: {networks =
--                    [{network, used_pct, slots, free}]}; rearmed under STORAGE_REARM.
--   coverage_gap     buildings outside construction coverage for GAP_TICKS, on a surface that
--                    has a roboport: {count, sites = [{place, x1, y1, x2, y2, buildings, names,
--                    attacked?}], more?, roboports}. attacked: a building of the site died
--                    within ATTACK_TICKS (what robots would rebuild is out of their reach).

local sweep = require("scripts.sweep")
local construction = require("scripts.construction")
local settings = require("scripts.actions.settings")

local logistics = {}

logistics.CHECK_TICKS = 1800          -- between two sweeps' starts
logistics.PER_TICK = 30               -- entities a sweep visits per game tick
logistics.CELL = 32
logistics.GAP_TICKS = 18000           -- five game minutes outside coverage (a site being built)
logistics.SHORT_TICKS = 7200          -- a target item short this long
logistics.UNFILLED_TICKS = 18000      -- a request unfilled this long
logistics.REMIND_TICKS = 108000       -- 30 game minutes
logistics.ATTACK_TICKS = 18000
logistics.CONFIRM_CHECKS = 2
logistics.QUEUE_CONGESTED = 10        -- robots waiting at one roboport (4 charge at a time)
logistics.JOBS_PER_ROBOT = 20
logistics.MIN_JOBS = 50
logistics.STORAGE_FULL = 0.9
logistics.STORAGE_REARM = 0.8
logistics.MAX_TARGETS = 40
logistics.MAX_TARGET_COUNT = 1000000
logistics.MAX_LISTED = 8
logistics.MAX_KEPT = 200              -- unfilled requests a snapshot keeps
logistics.MAX_DEATHS = 500            -- destroyed buildings kept per surface
logistics.MAX_REBUILD_EXAMINED = 200
logistics.DEATH_KEEP_TICKS = 216000   -- an hour
logistics.MAX_NETWORKS = 32

-- Not sites: the links between them, vehicles, robots and what is not a building.
logistics.NOT_SITE = {}
for _, t in ipairs({"straight-rail", "curved-rail-a", "curved-rail-b", "half-diagonal-rail",
                    "elevated-straight-rail", "elevated-curved-rail-a", "elevated-curved-rail-b",
                    "elevated-half-diagonal-rail", "legacy-straight-rail", "legacy-curved-rail",
                    "rail-ramp", "rail-support", "rail-signal", "rail-chain-signal",
                    "electric-pole", "pipe", "pipe-to-ground", "transport-belt",
                    "underground-belt", "heat-pipe", "character", "car", "spider-vehicle",
                    "locomotive", "cargo-wagon", "fluid-wagon", "artillery-wagon",
                    "infinity-cargo-wagon", "construction-robot", "logistic-robot",
                    "combat-robot", "capture-robot", "entity-ghost", "tile-ghost",
                    "item-request-proxy", "corpse", "character-corpse", "item-entity",
                    "deconstructible-tile-proxy", "cargo-pod", "spider-unit", "unit",
                    "spider-leg", "arrow", "projectile", "fire", "sticker", "smoke-with-trigger",
                    "space-platform-hub", "asteroid", "particle-source", "beam", "stream"}) do
  logistics.NOT_SITE[t] = true
end
local GHOSTS = {["entity-ghost"] = true, ["tile-ghost"] = true}

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

---------------------------------------------------------------------------- targets (storage)

-- The force's target stock of a surface: {item = minimum in logistic storage}.
function logistics.targets(surface)
  local all = storage.logistics_targets
  return (all and all[surface.name]) or {}
end

-- Replaces the surface's list ({} clears it). Returns nil, or the refusal's detail.
function logistics.set_targets(surface, list)
  if type(list) ~= "table" then return "targets must be {item = minimum}" end
  local out, n = {}, 0
  for item, count in pairs(list) do
    if type(item) ~= "string" or try(function() return prototypes.item[item].name end) == nil then
      return "not an item: " .. tostring(item)
    end
    if type(count) ~= "number" or count ~= math.floor(count) or count < 0
       or count > logistics.MAX_TARGET_COUNT then
      return "the minimum of " .. item .. " must be an integer from 0 to " ..
             logistics.MAX_TARGET_COUNT
    end
    n = n + 1
    if count > 0 then out[item] = count end
  end
  if n > logistics.MAX_TARGETS then return "at most " .. logistics.MAX_TARGETS .. " items" end
  storage.logistics_targets = storage.logistics_targets or {}
  storage.logistics_targets[surface.name] = next(out) and out or nil
  return nil
end

---------------------------------------------------------------------------- networks (live)

local function personal(net)
  local cells = try(function() return net.cells end) or {}
  return #cells > 0 and try(function() return cells[1].mobile end) == true
end

-- The surface's roboport networks of the force (personal ones left out).
local function nets_of(force, surface)
  local by = try(function() return force.logistic_networks end)
  local list = by and by[surface.name] or {}
  local out = {}
  for _, n in ipairs(list) do
    if not personal(n) and #out < logistics.MAX_NETWORKS then out[#out + 1] = n end
  end
  return out
end

local function robots(nets)
  local c = {available = 0, total = 0}
  local l = {available = 0, total = 0}
  local ports = 0
  for _, n in ipairs(nets) do
    c.total = c.total + (try(function() return n.all_construction_robots end) or 0)
    c.available = c.available + (try(function() return n.available_construction_robots end) or 0)
    l.total = l.total + (try(function() return n.all_logistic_robots end) or 0)
    l.available = l.available + (try(function() return n.available_logistic_robots end) or 0)
    ports = ports + #(try(function() return n.cells end) or {})
  end
  return c, l, ports
end

-- {item, have, want, short} per target, the networks' contents summed; short first.
local function stock(nets, targets)
  local out = {}
  for item, want in pairs(targets) do
    local have = 0
    for _, n in ipairs(nets) do have = have + (try(function() return n.get_item_count(item) end) or 0) end
    out[#out + 1] = {item = item, have = have, want = want, short = math.max(0, want - have)}
  end
  table.sort(out, function(a, b)
    if (a.short > 0) ~= (b.short > 0) then return a.short > 0 end
    return a.item < b.item
  end)
  return out
end

local function live(force, surface)
  local nets = nets_of(force, surface)
  local c, l, ports = robots(nets)
  return {nets = nets, construction = c, logistic = l, roboports = ports,
          targets = stock(nets, logistics.targets(surface))}
end

-- Whether a non-personal roboport's construction area covers `pos`.
function logistics.covered(force, surface, pos)
  local nets = try(function()
    return surface.find_logistic_networks_by_construction_area(pos, force)
  end) or {}
  for _, n in ipairs(nets) do
    if not personal(n) then return true end
  end
  return false
end

---------------------------------------------------------------------------- the sweep's visit

local function cell_key(p)
  local cx, cy = math.floor(p.x / logistics.CELL), math.floor(p.y / logistics.CELL)
  return cx .. "," .. cy, cx, cy
end

local function visit(st, sc, force, surface, e, tick)
  local t = e.type
  if GHOSTS[t] then
    if logistics.covered(force, surface, e.position) then sc.jobs = sc.jobs + 1 end
    return
  end
  if logistics.NOT_SITE[t] then return end
  if t == "roboport" then
    local cell = try(function() return e.logistic_cell end)
    local waiting = cell and try(function() return cell.to_charge_robot_count end) or 0
    sc.waiting = sc.waiting + waiting
    if waiting >= logistics.QUEUE_CONGESTED then
      sc.congested[#sc.congested + 1] = {x = r1(e.position.x), y = r1(e.position.y),
                                         waiting = waiting}
    end
  elseif t == "logistic-container" then
    local mode = try(function() return e.prototype.logistic_mode end)
    if mode == "storage" then
      local inv = try(function() return e.get_inventory(defines.inventory.chest) end)
                  or try(function() return e.get_inventory(1) end)
      local net = try(function() return e.logistic_network.network_id end) or 0
      if inv then
        local s = sc.storage[net]
        if s == nil then s = {network = net, slots = 0, free = 0}; sc.storage[net] = s end
        s.slots = s.slots + #inv
        s.free = s.free + (try(function() return inv.count_empty_stacks() end) or 0)
      end
    elseif mode == "requester" or mode == "buffer" then
      local reqs = (try(function() return settings.read(e) end) or {}).requests or {}
      local n = e.unit_number or 0
      for _, r in ipairs(reqs) do
        local have = try(function() return e.get_item_count(r.item) end) or 0
        local key = n .. "|" .. r.item
        if have < r.count then
          local u = st.unfilled[key]
          if u == nil then
            u = {since = tick, unit = n, item = r.item, s = sweep.index(surface)}
            st.unfilled[key] = u
          end
          u.sw, u.have, u.want, u.name = sc.no, have, r.count, e.name
          u.pos = {x = r1(e.position.x), y = r1(e.position.y)}
        else
          st.unfilled[key] = nil
        end
      end
    end
  end
  sc.buildings = sc.buildings + 1
  if not logistics.covered(force, surface, e.position) then
    local k, cx, cy = cell_key(e.position)
    local c = sc.gaps[k]
    if c == nil then c = {cx = cx, cy = cy, count = 0, names = {}}; sc.gaps[k] = c end
    c.count = c.count + 1
    c.names[e.name] = (c.names[e.name] or 0) + 1
  end
end

-- Uncovered cells joined into sites (cells that touch, diagonals too), biggest first.
function logistics.sites(cells)
  local seen, out = {}, {}
  for k, c in pairs(cells) do
    if not seen[k] then
      seen[k] = true
      local site = {buildings = 0, names = {}, keys = {}}
      local x1, y1, x2, y2
      local stack = {c}
      while #stack > 0 do
        local cur = table.remove(stack)
        site.keys[#site.keys + 1] = cur.cx .. "," .. cur.cy
        site.buildings = site.buildings + cur.count
        for n, v in pairs(cur.names) do site.names[n] = (site.names[n] or 0) + v end
        x1 = math.min(x1 or cur.cx, cur.cx); y1 = math.min(y1 or cur.cy, cur.cy)
        x2 = math.max(x2 or cur.cx, cur.cx); y2 = math.max(y2 or cur.cy, cur.cy)
        for dx = -1, 1 do
          for dy = -1, 1 do
            local nk = (cur.cx + dx) .. "," .. (cur.cy + dy)
            if not seen[nk] and cells[nk] then
              seen[nk] = true
              stack[#stack + 1] = cells[nk]
            end
          end
        end
      end
      local C = logistics.CELL
      site.x1, site.y1, site.x2, site.y2 = x1 * C, y1 * C, (x2 + 1) * C, (y2 + 1) * C
      site.place = {x = (site.x1 + site.x2) / 2, y = (site.y1 + site.y2) / 2}
      local list = {}
      for n, v in pairs(site.names) do list[#list + 1] = {n, v} end
      table.sort(list, function(a, b)
        if a[2] ~= b[2] then return a[2] > b[2] end
        return a[1] < b[1]
      end)
      site.names = {}
      for i = 1, math.min(3, #list) do site.names[i] = list[i][1] end
      table.sort(site.keys)
      out[#out + 1] = site
    end
  end
  table.sort(out, function(a, b)
    if a.buildings ~= b.buildings then return a.buildings > b.buildings end
    return a.keys[1] < b.keys[1]
  end)
  return out
end

local function snapshot(st, sc, tick, ticks, surface)
  sweep.prune(st.unfilled, sc.no, sweep.index(surface))
  local unfilled = {}
  for _, u in pairs(st.unfilled) do
    if u.s == sweep.index(surface) then unfilled[#unfilled + 1] = u end
  end
  table.sort(unfilled, function(a, b)
    if a.since ~= b.since then return a.since < b.since end
    if a.unit ~= b.unit then return a.unit < b.unit end
    return a.item < b.item
  end)
  local kept = {}
  for i = 1, math.min(#unfilled, logistics.MAX_KEPT) do
    local u = unfilled[i]
    kept[i] = {unit_number = u.unit, name = u.name, position = u.pos, item = u.item,
               have = u.have, want = u.want, since = u.since}
  end
  table.sort(sc.congested, function(a, b) return a.waiting > b.waiting end)
  local stor = {}
  for _, s in pairs(sc.storage) do stor[#stor + 1] = s end
  table.sort(stor, function(a, b) return a.network < b.network end)
  -- gap cells are kept with the tick each was first seen uncovered
  st.gap_since = st.gap_since or {}
  local since = {}
  for k in pairs(sc.gaps) do since[k] = st.gap_since[k] or tick end
  st.gap_since = since
  return {tick = tick, swept_s = sweep.seconds(ticks), buildings = sc.buildings,
          gaps = sc.gaps, gap_since = since, unfilled = kept, unfilled_total = #unfilled,
          congested = sc.congested, waiting = sc.waiting, storage = stor, jobs = sc.jobs}
end

---------------------------------------------------------------------------- destroyed buildings

-- on_entity_died: the dying building's force, kept by unit number until on_post_entity_died
-- (that event's `force` is the killer's, not the owner's; the entity is gone by then).
function logistics.on_entity_died(ev)
  local e = ev.entity
  if e == nil or not e.valid then return end
  local u = try(function() return e.unit_number end)
  local f = try(function() return e.force.name end)
  if u == nil or f == nil or f == "enemy" or f == "neutral" then return end
  local t = try(function() return e.type end)
  if t == nil or logistics.NOT_SITE[t] then return end
  local dying = storage.logistics_dying
  if dying == nil then dying = {}; storage.logistics_dying = dying end
  dying[u] = {force = f, tick = game.tick}
end

-- on_post_entity_died: a building of a player force died; the ghost the game left, if any. Its
-- force is the ghost's, else the one on_entity_died kept; a death of anything else is ignored.
function logistics.on_post_entity_died(ev)
  local proto = ev.prototype
  if proto == nil then return end
  local dying = storage.logistics_dying or {}
  local kept = ev.unit_number and dying[ev.unit_number]
  if ev.unit_number then dying[ev.unit_number] = nil end
  -- stale entries (a death whose post event never came) go after a minute
  for u, r in pairs(dying) do
    if game.tick - r.tick > 3600 then dying[u] = nil end
  end
  local owner = ev.ghost and ev.ghost.valid and try(function() return ev.ghost.force.name end)
  owner = owner or (kept and kept.force)
  if owner == nil or owner == "enemy" or owner == "neutral" then return end
  local t = try(function() return proto.type end)
  if t == nil or logistics.NOT_SITE[t] then return end
  local d = storage.logistics_deaths
  if d == nil then d = {}; storage.logistics_deaths = d end
  local key = tostring(ev.surface_index) .. "|" .. owner
  local list = d[key]
  if list == nil then list = {}; d[key] = list end
  list[#list + 1] = {name = try(function() return proto.name end), tick = game.tick,
                     x = ev.position and ev.position.x, y = ev.position and ev.position.y,
                     ghost = ev.ghost}
  while #list > logistics.MAX_DEATHS do table.remove(list, 1) end
end

local function deaths_of(force, surface)
  local d = storage.logistics_deaths
  return d and d[tostring(surface.index) .. "|" .. force.name] or {}
end

-- {pending, rebuilt, lost, blocked = {missing_items = {item = n}, no_coverage, no_robots},
-- ghosts_on_death, places = [{x, y, name, reason?}]} of the deaths kept.
function logistics.rebuild(force, surface)
  local list = deaths_of(force, surface)
  local tick = game.tick
  local out = {pending = 0, rebuilt = 0, lost = 0, blocked = {}}
  out.ghosts_on_death = try(function() return force.create_ghost_on_entity_death end)
  local keep, pass, examined, places = {}, construction.new_pass(), 0, {}
  for _, r in ipairs(list) do
    local g = r.ghost
    if g ~= nil and try(function() return g.valid end) then
      keep[#keep + 1] = r
      out.pending = out.pending + 1
      if examined < logistics.MAX_REBUILD_EXAMINED then
        examined = examined + 1
        local why = construction.classify(force, surface, g, pass, true)
        if why ~= nil then
          local b = out.blocked
          if why.reason == "missing_items" then
            b.missing_items = b.missing_items or {}
            b.missing_items[why.item] = (b.missing_items[why.item] or 0) + 1
          else
            b[why.reason] = (b[why.reason] or 0) + 1
          end
          if #places < 3 then
            places[#places + 1] = {x = r1(r.x), y = r1(r.y), name = r.name, reason = why.reason,
                                   item = why.item}
          end
        end
      end
    elseif tick - r.tick < logistics.DEATH_KEEP_TICKS then
      keep[#keep + 1] = r
      local stands = r.x and try(function()
        return surface.find_entity(r.name, {x = r.x, y = r.y})
      end)
      if stands then out.rebuilt = out.rebuilt + 1 else out.lost = out.lost + 1 end
      r.ghost = nil
    end
  end
  local d = storage.logistics_deaths
  if d then d[tostring(surface.index) .. "|" .. force.name] = keep end
  if #places > 0 then out.places = places end
  if next(out.blocked) == nil then out.blocked = nil end
  return out
end

-- Deaths within ATTACK_TICKS inside the box (a coverage gap's site).
local function attacked(force, surface, site, tick)
  for _, r in ipairs(deaths_of(force, surface)) do
    if r.x and tick - r.tick <= logistics.ATTACK_TICKS and r.x >= site.x1 and r.x < site.x2
       and r.y >= site.y1 and r.y < site.y2 then
      return true
    end
  end
  return false
end

---------------------------------------------------------------------------- alerts

-- Fires `make(fresh_keys)` when a key is new since its last report, or REMIND_TICKS after it;
-- forgets keys that cleared (they fire again when they come back).
local function debounce(rec, keys, tick)
  local fresh, any = false, false
  for k in pairs(rec.keys or {}) do
    if not keys[k] then rec.keys[k] = nil end
  end
  rec.keys = rec.keys or {}
  for k in pairs(keys) do
    any = true
    if not rec.keys[k] then fresh = true end
  end
  if not any then rec.tick = nil; return false end
  local remind = rec.tick ~= nil and tick - rec.tick >= logistics.REMIND_TICKS
  if not (fresh or remind) then return false end
  for k in pairs(keys) do rec.keys[k] = true end
  rec.tick = tick
  return true
end

-- The short items (targets and old requests) of a snapshot and the live targets.
function logistics.shortfalls(st, snap, lv, tick)
  st.short_since = st.short_since or {}
  local now, out = {}, {}
  for _, t in ipairs(lv.targets) do
    if t.short > 0 then
      local since = st.short_since[t.item] or tick
      now[t.item] = since
      out[#out + 1] = {item = t.item, kind = "target", have = t.have, want = t.want,
                       minutes = math.floor((tick - since) / 3600), ticks = tick - since}
    end
  end
  st.short_since = now
  local by = {}
  for _, u in ipairs(snap and snap.unfilled or {}) do
    local b = by[u.item]
    if b == nil then
      b = {item = u.item, kind = "request", have = 0, want = 0, chests = 0, ticks = 0,
           place = u.position}
      by[u.item] = b
      out[#out + 1] = b
    end
    b.have, b.want, b.chests = b.have + u.have, b.want + u.want, b.chests + 1
    b.ticks = math.max(b.ticks, tick - u.since)
    b.minutes = math.floor(b.ticks / 3600)
  end
  return out
end

function logistics.alerts(st, snap, lv, tick, push, force, surface)
  st.al = st.al or {short = {}, robots = {}, storage = {}, gap = {}}
  local al = st.al
  -- logistics_short
  local items, keys = {}, {}
  for _, s in ipairs(logistics.shortfalls(st, snap, lv, tick)) do
    local need = s.kind == "target" and logistics.SHORT_TICKS or logistics.UNFILLED_TICKS
    if s.ticks >= need then
      keys[s.kind .. "|" .. s.item] = true
      items[#items + 1] = s
    end
  end
  if debounce(al.short, keys, tick) then
    table.sort(items, function(a, b) return a.ticks > b.ticks end)
    local ev = {event = "logistics_short", count = #items, items = {}}
    for i = 1, math.min(#items, logistics.MAX_LISTED) do
      local s = items[i]
      ev.items[i] = {item = s.item, kind = s.kind, have = s.have, want = s.want,
                     minutes = s.minutes, chests = s.chests, place = s.place}
    end
    if #items > #ev.items then ev.more = #items - #ev.items end
    push(ev)
  end
  if snap == nil then return end
  -- robots_short
  local reasons = {}
  local c, l = lv.construction, lv.logistic
  if snap.jobs > 0 and (c.total == 0 or (snap.jobs >= logistics.MIN_JOBS and
                                         snap.jobs > logistics.JOBS_PER_ROBOT * c.total)) then
    reasons[#reasons + 1] = "jobs"
  end
  if #snap.congested > 0 then reasons[#reasons + 1] = "congested" end
  local old = false
  for _, u in ipairs(snap.unfilled) do
    if tick - u.since >= logistics.UNFILLED_TICKS then old = true end
  end
  if old and (l.total == 0 or l.available == 0) then reasons[#reasons + 1] = "logistic" end
  al.robots.checks = #reasons > 0 and (al.robots.checks or 0) + 1 or 0
  local rkeys = {}
  if al.robots.checks >= logistics.CONFIRM_CHECKS then
    for _, r in ipairs(reasons) do rkeys[r] = true end
  end
  if debounce(al.robots, rkeys, tick) then
    local worst = {}
    for i = 1, math.min(3, #snap.congested) do worst[i] = snap.congested[i] end
    push({event = "robots_short", reasons = reasons, construction = c, logistic = l,
          jobs = snap.jobs, congested = #snap.congested, waiting_to_charge = snap.waiting,
          worst = #worst > 0 and worst or nil, roboports = lv.roboports})
  end
  -- storage_full
  al.storage.full = al.storage.full or {}
  local nets, skeys = {}, {}
  for _, s in ipairs(snap.storage) do
    local used = s.slots > 0 and (s.slots - s.free) / s.slots or 0
    local k = tostring(s.network)
    if used >= logistics.STORAGE_FULL then al.storage.full[k] = true end
    if used < logistics.STORAGE_REARM then al.storage.full[k] = nil end
    if al.storage.full[k] then
      skeys[k] = true
      nets[#nets + 1] = {network = s.network, used_pct = math.floor(used * 100 + 0.5),
                         slots = s.slots, free = s.free}
    end
  end
  if debounce(al.storage, skeys, tick) then
    push({event = "storage_full", networks = nets})
  end
  -- coverage_gap
  local gkeys, aged = {}, {}
  if lv.roboports > 0 then
    for k, c in pairs(snap.gaps) do
      if tick - (snap.gap_since[k] or tick) >= logistics.GAP_TICKS then
        gkeys[k] = true
        aged[k] = c
      end
    end
  end
  if debounce(al.gap, gkeys, tick) then
    local sites = logistics.sites(aged)
    local ev = {event = "coverage_gap", count = 0, sites = {}, roboports = lv.roboports}
    for i, s in ipairs(sites) do
      ev.count = ev.count + s.buildings
      if i <= logistics.MAX_LISTED then
        ev.sites[i] = {place = s.place, x1 = s.x1, y1 = s.y1, x2 = s.x2, y2 = s.y2,
                       buildings = s.buildings, names = s.names,
                       attacked = attacked(force, surface, s, tick) or nil}
      end
    end
    if #sites > #ev.sites then ev.more = #sites - #ev.sites end
    push(ev)
  end
end

---------------------------------------------------------------------------- the watcher

-- Called every game tick by watch.lua with the surface's state table `d` (d.logistics is ours).
function logistics.tick(d, force, surface, push)
  local tick = game.tick
  local st = d.logistics
  if st == nil then
    st = {unfilled = {}, lasts = {}}
    d.logistics = st
  end
  local cur
  if not sweep.active(st, surface) then
    local last = st.lasts[sweep.index(surface)]
    if last ~= nil and tick - last < logistics.CHECK_TICKS then return end
    st.lasts[sweep.index(surface)] = tick
    cur = sweep.cursor(d, st, surface, tick)
    cur.scratch = {no = sweep.stamp(st), gaps = {}, congested = {}, storage = {}, jobs = 0,
                   waiting = 0, buildings = 0}
  else
    cur = st.cursors[sweep.index(surface)]
  end
  local function find(area)
    return surface.find_entities_filtered{force = force, area = area}
  end
  local batch, done, ticks = sweep.next(st, surface, cur, find, logistics.PER_TICK, tick)
  local sc = cur.scratch
  for _, e in ipairs(batch) do
    if e.valid then visit(st, sc, force, surface, e, tick) end
  end
  if not done then return end
  st.snap = snapshot(st, sc, tick, ticks, surface)
  logistics.alerts(st, st.snap, live(force, surface), tick, push, force, surface)
end

---------------------------------------------------------------------------- the reads

-- The watcher's state of a surface (watch.lua keeps the home's in storage.watch, the others'
-- in storage.watch.by_surface[name]).
local function state_of(surface)
  local d = storage.watch
  if d == nil then return nil end
  if d.home == surface.name then return d.logistics end
  local x = d.by_surface and d.by_surface[surface.name]
  return x and x.logistics
end

-- network {logistics}: see the header.
function logistics.read(force, surface)
  local tick = game.tick
  local lv = live(force, surface)
  local st = state_of(surface)
  local snap = st and st.snap
  local out = {surface = surface.name, roboports = lv.roboports,
               construction = lv.construction, logistic = lv.logistic}
  local tg = {}
  for i, t in ipairs(lv.targets) do
    tg[i] = {item = t.item, have = t.have, want = t.want, short = t.short > 0 and t.short or nil}
  end
  out.targets = tg
  out.rebuild = logistics.rebuild(force, surface)
  if snap == nil then
    out.note = "the first logistics sweep is not done yet (one runs every " ..
               math.floor(logistics.CHECK_TICKS / 60) .. " game seconds while a run runs)"
    return out
  end
  out.swept_s, out.sweep_age_s = snap.swept_s, math.floor((tick - snap.tick) / 60)
  out.jobs = snap.jobs
  local sites = logistics.sites(snap.gaps)
  local gaps = {}
  for i = 1, math.min(#sites, logistics.MAX_LISTED) do
    local s = sites[i]
    gaps[i] = {place = s.place, x1 = s.x1, y1 = s.y1, x2 = s.x2, y2 = s.y2,
               buildings = s.buildings, names = s.names}
  end
  local uncovered = 0
  for _, s in ipairs(sites) do uncovered = uncovered + s.buildings end
  out.coverage = {buildings = snap.buildings, uncovered = uncovered, gaps = gaps,
                  more_gaps = #sites > #gaps and #sites - #gaps or nil}
  local unf = {}
  for i = 1, math.min(#snap.unfilled, logistics.MAX_LISTED) do
    local u = snap.unfilled[i]
    unf[i] = {unit_number = u.unit_number, name = u.name, position = u.position, item = u.item,
              have = u.have, want = u.want, minutes = math.floor((tick - u.since) / 3600)}
  end
  out.unfilled = unf
  if snap.unfilled_total > #unf then out.more_unfilled = snap.unfilled_total - #unf end
  local worst = {}
  for i = 1, math.min(3, #snap.congested) do worst[i] = snap.congested[i] end
  out.congestion = {waiting_to_charge = snap.waiting, congested = #snap.congested,
                    worst = worst}
  local stor = {}
  for i, s in ipairs(snap.storage) do
    stor[i] = {network = s.network, slots = s.slots, free = s.free,
               used_pct = s.slots > 0 and math.floor((s.slots - s.free) / s.slots * 100 + 0.5) or 0}
  end
  out.storage = stor
  return out
end

-- The robot-ready verdict from a logistics read `v` and a defence rating `def` (rating.read, or
-- nil): {ready, reasons = [...], checks = {coverage, robots, stocks, storage, rebuild, defence},
-- summary = {roboports, construction, logistic, jobs, uncovered, gap_sites, short = [item],
-- storage_pct (the fullest network's), congested, rebuild_pending}}.
function logistics.verdict(v, def)
  local reasons, checks = {}, {}
  local function fail(check, why)
    checks[check] = false
    reasons[#reasons + 1] = why
  end
  for _, k in ipairs({"coverage", "robots", "stocks", "storage", "rebuild", "defence"}) do
    checks[k] = true
  end
  if (v.roboports or 0) == 0 then
    fail("coverage", "no roboport on " .. tostring(v.surface))
  elseif v.coverage == nil then
    fail("coverage", "the first logistics sweep is not done yet")
  elseif v.coverage.uncovered > 0 then
    local g = v.coverage.gaps[1]
    fail("coverage", string.format("%d buildings outside construction coverage in %d sites "
         .. "(largest at %s,%s)", v.coverage.uncovered, #v.coverage.gaps +
         (v.coverage.more_gaps or 0), g.place.x, g.place.y))
  end
  local c = v.construction or {total = 0}
  if c.total == 0 then
    fail("robots", "no construction robots")
  elseif (v.jobs or 0) >= logistics.MIN_JOBS and v.jobs > logistics.JOBS_PER_ROBOT * c.total then
    fail("robots", string.format("%d jobs for %d construction robots", v.jobs, c.total))
  end
  if v.congestion and v.congestion.congested > 0 then
    fail("robots", v.congestion.congested .. " roboports with a congested charging queue")
  end
  if #(v.targets or {}) == 0 then
    fail("stocks", "no target stock set (network {targets})")
  else
    local short = {}
    for _, t in ipairs(v.targets) do
      if t.short then short[#short + 1] = t.item .. " " .. t.have .. "/" .. t.want end
    end
    if #short > 0 then fail("stocks", "short: " .. table.concat(short, ", ", 1, math.min(4, #short))) end
  end
  local old = 0
  for _, u in ipairs(v.unfilled or {}) do
    if (u.minutes or 0) * 3600 >= logistics.UNFILLED_TICKS then old = old + 1 end
  end
  if old > 0 then fail("stocks", old .. " requests unfilled for 5 minutes or more") end
  for _, s in ipairs(v.storage or {}) do
    if s.used_pct >= logistics.STORAGE_FULL * 100 then
      fail("storage", "storage of network " .. tostring(s.network) .. " is " .. s.used_pct .. "% full")
    end
  end
  local r = v.rebuild or {}
  if r.ghosts_on_death == false then fail("rebuild", "destroyed buildings leave no ghost") end
  if r.blocked then
    local parts = {}
    for item, n in pairs(r.blocked.missing_items or {}) do parts[#parts + 1] = n .. " need " .. item end
    table.sort(parts)
    for _, k in ipairs({"no_coverage", "no_robots"}) do
      if r.blocked[k] then parts[#parts + 1] = r.blocked[k] .. " " .. k end
    end
    fail("rebuild", "destroyed buildings wait: " .. table.concat(parts, ", "))
  end
  if def ~= nil then
    local bad = (def.outgunned or 0) + (def.marginal or 0)
    if bad > 0 then
      local s = def.sites and def.sites[1]
      fail("defence", string.format("%d sites outgunned, %d marginal%s", def.outgunned or 0,
           def.marginal or 0, s and s.place and string.format(" (worst at %s,%s)",
           r1(s.place.x), r1(s.place.y)) or ""))
    elseif (def.spawners_charted or 0) > 0 and (def.sites_total or 0) == 0 then
      fail("defence", "no turrets while spawners are charted")
    end
    local soon = 0
    for _, s in ipairs(def.sites or {}) do
      if s.verdict == "holds" and s.in_30_min and s.in_30_min.verdict ~= "holds" then soon = soon + 1 end
    end
    if soon > 0 then fail("defence", soon .. " sites stop holding within 30 minutes") end
  end
  local short, full = {}, 0
  for _, t in ipairs(v.targets or {}) do
    if t.short then short[#short + 1] = t.item end
  end
  for _, s in ipairs(v.storage or {}) do full = math.max(full, s.used_pct or 0) end
  local cov = v.coverage or {}
  local summary = {roboports = v.roboports, construction = v.construction, logistic = v.logistic,
                   jobs = v.jobs, uncovered = cov.uncovered,
                   gap_sites = cov.gaps and #cov.gaps + (cov.more_gaps or 0) or nil,
                   short = short, storage_pct = full,
                   congested = v.congestion and v.congestion.congested or nil,
                   rebuild_pending = r.pending}
  return {ready = #reasons == 0, reasons = reasons, checks = checks, summary = summary}
end

return logistics
