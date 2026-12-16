-- Danger zones for walk_to (actions/walk.lua, and ride.lua's walk_to car mode): the enemy
-- military the force knows of on a surface, and routes that keep clear of it. A live run lost the
-- unarmed character several times to worms and nests walk_to pathed straight past.
--
-- Known: spawners (unit-spawner), worms (turret) and turrets (ammo / electric / fluid) of a force
-- the run's force is at war with, standing in a chunk the force has charted (honesty.sight: what
-- the map shows; nothing else is looked at). Each is a circle: a spawner SPAWNER_RADIUS tiles
-- (its biters guard that far), a worm or turret its prototype's attack range + RANGE_MARGIN.
-- The circles are what routes keep out of; for reports they are grouped into bases as the
-- enemies read groups them (bases.cluster): {x, y, r (around its members' circles), spawners,
-- worms, turrets}.
--
-- The cache (storage.danger, per surface): the known entities, filled by one surface-wide query
-- when there is none or it is older than FULL_TICKS (only when a walk asks), and kept between by
-- events: a chunk charted since is read with one area query at the next ask (at most MAX_PENDING
-- chunks, else the full query), a base the biters built in a charted chunk is added, an entity
-- that died is dropped (one destroyed without an event is dropped when the zones are next built:
-- it is no longer valid). The test interface's charted marks (dev_chart) drop the surface's
-- cache. The zones are rebuilt only when the set changed.
--
-- plan(from, goal): the zones the straight line crosses; when there are any, a detour: A* on a
-- grid of cells (at least MIN_CELL tiles, at most MAX_CELLS cells) where cells within a zone (plus
-- half a cell and a tile) are walls, pulled taut to few waypoints that keep CLEAR tiles off every
-- zone. A zone holding `from` (the character is already in it) is ignored, so the way out is free.
--
-- in_range(pos, box): the known worms and enemy turrets whose attack reaches a building there
-- (actions/place.lua refuses it: in_worm_range).
--
-- Reads only (the enemy's entities in charted chunks, prototypes); writes mod storage only
-- (honesty.lua's audit list, R).

local honesty = require("scripts.honesty")
local bases = require("scripts.bases")
local combat = require("scripts.combat")
local equipment = require("scripts.equipment")

local danger = {}

danger.SPAWNER_RADIUS = 40    -- tiles: biters guard their spawner this far
danger.RANGE_MARGIN = 8       -- tiles beyond a worm's or turret's attack range
danger.DEFAULT_RANGE = 30     -- a worm whose prototype names no range
danger.TYPES = {"unit-spawner", "turret", "ammo-turret", "electric-turret", "fluid-turret"}
danger.FULL_TICKS = 18000     -- the surface-wide query again after this long (5 minutes)
danger.MAX_PENDING = 512      -- charted chunks read one by one; more: the full query
danger.DETOUR_FACTOR = 2      -- a detour may be this many times the straight line ...
danger.DETOUR_EXTRA = 40      -- ... plus this many tiles
danger.NEAR = 24              -- tiles outside a zone that still count as near it (the warning)
danger.CLEAR = 6              -- tiles a pulled detour keeps off a zone (walking in 8
                              -- directions strays from the straight line)
danger.MIN_CELL = 4           -- tiles per detour grid cell, at least
danger.MAX_CELLS = 24000
danger.WIDER = 4              -- a second, wider grid when the first holds no way
danger.PUSH = 6               -- tiles outside a zone a waypoint pushed out of it lands
danger.MAX_LISTED = 5         -- bases named in a report

local C = honesty.CHUNK

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function dist(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end

local function surface_key(surface)
  local i = try(function() return surface.index end)
  if i ~= nil then return i end
  return surface.name
end

-- Distance from `c` to the segment p-q, and the segment's point nearest it.
local function seg_dist(c, p, q)
  local dx, dy = q.x - p.x, q.y - p.y
  local l2 = dx * dx + dy * dy
  local t = 0
  if l2 > 1e-12 then t = math.max(0, math.min(1, ((c.x - p.x) * dx + (c.y - p.y) * dy) / l2)) end
  local n = {x = p.x + dx * t, y = p.y + dy * t}
  return dist(c, n), n
end
danger.seg_dist = seg_dist

---------------------------------------------------------------------------- the known entities

local range_memo = {}

-- Tiles around an enemy entity that are dangerous to walk.
function danger.reach_of(name, etype)
  if etype == "unit-spawner" then return danger.SPAWNER_RADIUS end
  local r = range_memo[name]
  if r == nil then
    r = try(function() return prototypes.entity[name].attack_parameters.range end)
    if type(r) ~= "number" or r <= 0 then r = danger.DEFAULT_RANGE end
    range_memo[name] = r
  end
  return r + danger.RANGE_MARGIN
end

local KIND = {["unit-spawner"] = "spawner", turret = "worm"}

-- The force names `force` is at war with (the enemy force when none can be read).
local function enemy_forces(force)
  local out = {}
  pcall(function()
    for name, f in pairs(game.forces) do
      if f ~= force and force.is_enemy(f) then out[#out + 1] = name end
    end
  end)
  if #out == 0 then out[1] = "enemy" end
  return out
end

local function force_name(f)
  if type(f) == "string" then return f end
  return try(function() return f.name end)
end

local function add(st, e, sight)
  if not e.valid or e.unit_number == nil or not sight.position(e.position) then return end
  st.list[e.unit_number] = {e = e, x = e.position.x, y = e.position.y, name = e.name,
                            kind = KIND[e.type] or "turret", r = danger.reach_of(e.name, e.type)}
  st.version = st.version + 1
end

local function find(surface, fname, area)
  return try(function()
    return surface.find_entities_filtered{area = area, force = fname, type = danger.TYPES}
  end) or {}
end

local function full_scan(st, force, surface)
  st.list, st.scanned, st.pending, st.npending = {}, {}, {}, 0
  st.tick = game.tick
  st.version = st.version + 1
  local sight = honesty.sight(force, surface)
  for _, fname in ipairs(enemy_forces(force)) do
    for _, e in pairs(find(surface, fname, nil)) do add(st, e, sight) end
  end
end

-- The surface's cache, fresh: pending chunks read, or the full query when due.
local function fresh(force, surface)
  storage.danger = storage.danger or {}
  local k = surface_key(surface)
  local st = storage.danger[k]
  local fname = force_name(force)
  if st == nil or st.force ~= fname then
    st = {force = fname, force_ref = force, version = 0}
    storage.danger[k] = st
    full_scan(st, force, surface)
  elseif game.tick - st.tick >= danger.FULL_TICKS or st.npending > danger.MAX_PENDING then
    full_scan(st, force, surface)
  elseif st.npending > 0 then
    local sight = honesty.sight(force, surface)
    local forces = enemy_forces(force)
    for key in pairs(st.pending) do
      local cx, cy = key:match("^(-?%d+),(-?%d+)$")
      cx, cy = tonumber(cx), tonumber(cy)
      local area = {{cx * C, cy * C}, {cx * C + C, cy * C + C}}
      for _, fname2 in ipairs(forces) do
        for _, e in pairs(find(surface, fname2, area)) do add(st, e, sight) end
      end
      st.scanned[key] = true
    end
    st.pending, st.npending = {}, 0
  end
  return st
end

---------------------------------------------------------------------------- events

-- on_chunk_charted: a chunk not read since the last full query is read at the next ask.
function danger.on_chunk_charted(ev)
  local all = storage.danger
  local st = all and ev.position and all[ev.surface_index]
  if st == nil or (ev.force ~= nil and force_name(ev.force) ~= st.force) then return end
  local key = ev.position.x .. "," .. ev.position.y
  if st.scanned[key] or st.pending[key] then return end
  st.pending[key] = true
  st.npending = st.npending + 1
end

function danger.on_biter_base_built(ev)
  local e = ev.entity
  local all = storage.danger
  if all == nil or e == nil or not e.valid then return end
  local st = all[surface_key(e.surface)]
  if st == nil then return end
  local known = false
  for _, t in ipairs(danger.TYPES) do if e.type == t then known = true end end
  local force = st.force_ref
  if known and force ~= nil then add(st, e, honesty.sight(force, e.surface)) end
end

function danger.on_entity_died(ev)
  local e = ev.entity
  local all = storage.danger
  if all == nil or e == nil then return end
  local u = try(function() return e.unit_number end)
  if u == nil then return end
  for _, st in pairs(all) do
    if st.list[u] then
      st.list[u] = nil
      st.version = st.version + 1
    end
  end
end

-- The test interface's charted marks changed: the surface's cache is built again.
function danger.forget(surface)
  if storage.danger and surface ~= nil then storage.danger[surface_key(surface)] = nil end
end

---------------------------------------------------------------------------- zones

-- The zones the force knows of on the surface: a list of circles {x, y, r, base}, base the
-- base (bases.cluster's group) the circle belongs to.
function danger.zones(force, surface)
  local st = fresh(force, surface)
  if st.zones ~= nil and st.zones_version == st.version then return st.zones end
  local rows = {}
  for u, m in pairs(st.list) do
    if m.e.valid then
      rows[#rows + 1] = {unit_number = u, kind = m.kind == "spawner" and "spawner" or "worm",
                         what = m.kind, position = {x = m.x, y = m.y}, r = m.r}
    else
      st.list[u] = nil
    end
  end
  table.sort(rows, function(a, b) return a.unit_number < b.unit_number end)
  local zones = {}
  for _, cl in ipairs(bases.cluster(rows)) do
    local sx, sy, n = 0, 0, 0
    local b = {spawners = 0, worms = 0, turrets = 0}
    for _, m in ipairs(cl.members) do
      sx, sy, n = sx + m.position.x, sy + m.position.y, n + 1
      local f = m.what == "spawner" and "spawners" or (m.what == "worm" and "worms" or "turrets")
      b[f] = b[f] + 1
    end
    b.x, b.y, b.r = sx / n, sy / n, 0
    for _, m in ipairs(cl.members) do
      b.r = math.max(b.r, dist(b, m.position) + m.r)
      zones[#zones + 1] = {x = m.position.x, y = m.position.y, r = m.r, base = b, kind = m.kind}
    end
  end
  st.zones, st.zones_version = zones, st.version
  return zones
end

local function inside(z, p) return dist(z, p) < z.r end

-- A zone's base as a report shows it; `from`, `to`: the route it is measured against (the
-- distance to its nearest circle's edge, 0 when the route enters it).
function danger.row(z, from, to)
  local gap = from and math.max(0, seg_dist(z, from, to or from) - z.r)
  z = z.base or z
  local out = {center = {x = r1(z.x), y = r1(z.y)}, radius = r1(z.r)}
  if z.spawners > 0 then out.spawners = z.spawners end
  if z.worms > 0 then out.worms = z.worms end
  if z.turrets > 0 then out.turrets = z.turrets end
  if gap ~= nil then out.distance = r1(gap) end
  return out
end

-- The zones of `list` that do not hold `from`.
local function live(list, from)
  local out = {}
  for _, z in ipairs(list) do if not inside(z, from) then out[#out + 1] = z end end
  return out
end

-- The first zone (one that does not hold `from`) the path from..pts passes into, and the path's
-- point deepest in it; nil when it keeps out of all.
function danger.first_hit(list, from, pts)
  -- only the circles near the path's box (a big map knows thousands)
  local x1, y1, x2, y2 = from.x, from.y, from.x, from.y
  for _, p in ipairs(pts) do
    x1, y1, x2, y2 = math.min(x1, p.x), math.min(y1, p.y), math.max(x2, p.x), math.max(y2, p.y)
  end
  local zs = {}
  for _, z in ipairs(live(list, from)) do
    if z.x + z.r > x1 and z.x - z.r < x2 and z.y + z.r > y1 and z.y - z.r < y2 then
      zs[#zs + 1] = z
    end
  end
  if #zs == 0 then return nil end
  local prev = from
  for i, q in ipairs(pts) do
    for _, z in ipairs(zs) do
      local d, n = seg_dist(z, prev, q)
      if d < z.r then
        -- deepest point of the stretch inside z
        local best, bp, p2 = d, n, q
        for j = i + 1, #pts do
          local d2, n2 = seg_dist(z, p2, pts[j])
          if d2 >= z.r then break end
          if d2 < best then best, bp = d2, n2 end
          p2 = pts[j]
        end
        return z, bp
      end
    end
    prev = q
  end
  return nil
end

-- A waypoint PUSH tiles outside `z`, on the side of `p`.
function danger.push_out(z, p)
  local dx, dy = p.x - z.x, p.y - z.y
  local n = math.sqrt(dx * dx + dy * dy)
  if n < 1e-6 then dx, dy, n = 1, 0, 1 end
  local r = z.r + danger.PUSH
  return {x = r1(z.x + dx / n * r), y = r1(z.y + dy / n * r)}
end

---------------------------------------------------------------------------- the detour

local function clear(zs, p, q)
  for _, z in ipairs(zs) do
    if seg_dist(z, p, q) < z.r + danger.CLEAR then return false end
  end
  return true
end

-- A binary heap of {f, i}.
local function push(h, f, i)
  local n = #h + 1
  h[n] = {f, i}
  while n > 1 do
    local p = math.floor(n / 2)
    if h[p][1] <= h[n][1] then break end
    h[p], h[n] = h[n], h[p]
    n = p
  end
end
local function pop(h)
  local top = h[1]
  local last = table.remove(h)
  if #h > 0 then
    h[1] = last
    local n = 1
    while true do
      local l, r, m = 2 * n, 2 * n + 1, n
      if h[l] and h[l][1] < h[m][1] then m = l end
      if h[r] and h[r][1] < h[m][1] then m = r end
      if m == n then break end
      h[m], h[n] = h[n], h[m]
      n = m
    end
  end
  return top
end

-- Waypoints from `from` to `goal` (the last is `goal`) around the zones `zs`; nil when the grid
-- finds no way. `passable(p)` (optional): false for ground no walk may use (ungenerated land).
local function grid_detour(zs, from, goal, passable, m)
  local x1, y1 = math.min(from.x, goal.x) - m, math.min(from.y, goal.y) - m
  local x2, y2 = math.max(from.x, goal.x) + m, math.max(from.y, goal.y) + m
  local s = math.max(danger.MIN_CELL, math.sqrt((x2 - x1) * (y2 - y1) / danger.MAX_CELLS))
  local cols, rows = math.ceil((x2 - x1) / s), math.ceil((y2 - y1) / s)
  local function idx(gx, gy) return gy * cols + gx end
  local function centre(gx, gy) return {x = x1 + (gx + 0.5) * s, y = y1 + (gy + 0.5) * s} end
  local wall = {}
  local near = {}
  for _, z in ipairs(zs) do
    local R = z.r + math.max(s * 0.75 + 1, danger.CLEAR + 2)
    if z.x + R >= x1 and z.x - R <= x2 and z.y + R >= y1 and z.y - R <= y2 then
      near[#near + 1] = z
      for gy = math.max(0, math.floor((z.y - R - y1) / s)), math.min(rows - 1, math.floor((z.y + R - y1) / s)) do
        for gx = math.max(0, math.floor((z.x - R - x1) / s)), math.min(cols - 1, math.floor((z.x + R - x1) / s)) do
          if dist(centre(gx, gy), z) < R then wall[idx(gx, gy)] = true end
        end
      end
    end
  end
  local memo = {}
  local function free(gx, gy)
    local i = idx(gx, gy)
    if wall[i] then return false end
    if passable == nil then return true end
    local p = centre(gx, gy)
    local k = math.floor(p.x / C) .. "," .. math.floor(p.y / C)
    local v = memo[k]
    if v == nil then v = passable(p) ~= false; memo[k] = v end
    return v
  end
  local function cell(p)
    return math.max(0, math.min(cols - 1, math.floor((p.x - x1) / s))),
           math.max(0, math.min(rows - 1, math.floor((p.y - y1) / s)))
  end
  local sx, sy = cell(from)
  local gx, gy = cell(goal)
  local si, gi = idx(sx, sy), idx(gx, gy)
  wall[si], wall[gi] = nil, nil
  local g, came, closed = {[si] = 0}, {}, {}
  local h = {}
  local D2 = math.sqrt(2)
  local function heur(x, y)
    local dx, dy = math.abs(x - gx), math.abs(y - gy)
    return (math.max(dx, dy) + (D2 - 1) * math.min(dx, dy))
  end
  push(h, heur(sx, sy), si)
  local found = false
  while #h > 0 do
    local i = pop(h)[2]
    if i == gi then found = true break end
    if not closed[i] then
      closed[i] = true
      local cx, cy = i % cols, math.floor(i / cols)
      for dy = -1, 1 do
        for dx = -1, 1 do
          local nx, ny = cx + dx, cy + dy
          if (dx ~= 0 or dy ~= 0) and nx >= 0 and ny >= 0 and nx < cols and ny < rows then
            local ni = idx(nx, ny)
            if not closed[ni] and (ni == gi or free(nx, ny)) then
              local ng = g[i] + ((dx ~= 0 and dy ~= 0) and D2 or 1)
              if g[ni] == nil or ng < g[ni] then
                g[ni], came[ni] = ng, i
                push(h, ng + heur(nx, ny), ni)
              end
            end
          end
        end
      end
    end
  end
  if not found then return nil end
  local cells = {}
  local i = gi
  while i ~= nil and i ~= si do
    table.insert(cells, 1, i)
    i = came[i]
  end
  local pts = {from}
  for k = 1, #cells - 1 do
    local c = cells[k]
    pts[#pts + 1] = centre(c % cols, math.floor(c / cols))
  end
  pts[#pts + 1] = goal
  -- pulled taut: from each kept point, the farthest next point the straight line reaches clear
  local out = {}
  local a = 1
  while a < #pts do
    local b = a + 1
    while b + 1 <= #pts and clear(near, pts[a], pts[b + 1]) do b = b + 1 end
    if b < #pts then
      out[#out + 1] = {x = r1(pts[b].x), y = r1(pts[b].y)}
    else
      out[#out + 1] = goal
    end
    a = b
  end
  return out
end

local function length(from, pts)
  local n, prev = 0, from
  for _, p in ipairs(pts) do
    n = n + dist(prev, p)
    prev = p
  end
  return n
end
danger.length = length

-- The route from `from` to `goal` against the known zones:
--   {legs = [waypoints..., goal], detour = {bases (rows of the zones avoided), extra (tiles)}?,
--    near = true when the route passes within NEAR tiles of a zone}
--   {blocked = "goal_in_enemy_zone", base = row}
--   {blocked = "enemy_on_route", bases = [rows], waypoints = [...]? (a detour longer than allowed)}
-- The zones a walk to `goal` must keep out of: all known ones, less a spawner's circle around a
-- goal our own armed turrets hold (danger.held: our ground, so the goal and the way in are
-- allowed; a worm's or enemy turret's reach still counts: they shoot whatever comes). Second
-- value: the zone that refuses the goal itself (goal_in_enemy_zone), if any.
function danger.zones_for(force, surface, goal)
  local zs = danger.zones(force, surface)
  local held, kept, refuse = nil, {}, nil
  for _, z in ipairs(zs) do
    if goal ~= nil and inside(z, goal) then
      if z.kind == "spawner" and held == nil then held = danger.held(force, surface, goal) end
      if z.kind ~= "spawner" or not held then refuse = refuse or z end
    else
      kept[#kept + 1] = z
    end
  end
  if refuse then return zs, refuse end
  if held then return kept, nil end
  return zs, nil
end

function danger.plan(force, surface, from, goal, passable)
  local all, refuse = danger.zones_for(force, surface, goal)
  if refuse then return {blocked = "goal_in_enemy_zone", base = danger.row(refuse.base)} end
  local zs = live(all, from)
  local crossed, near = {}, false
  for _, z in ipairs(zs) do
    local d = seg_dist(z, from, goal)
    if d < z.r then crossed[#crossed + 1] = z end
    if d < z.r + danger.NEAR then near = true end
  end
  if #crossed == 0 then return {legs = {goal}, near = near} end
  table.sort(crossed, function(a, b) return dist(a, from) < dist(b, from) end)
  local rows, seen = {}, {}
  for _, z in ipairs(crossed) do
    if not seen[z.base] and #rows < danger.MAX_LISTED then
      seen[z.base] = true
      rows[#rows + 1] = danger.row(z, from, goal)
    end
  end
  -- the grid spans the straight line and as far beside it as a detour allowed could go; when
  -- that holds none, a wider one finds the way to suggest
  local direct = dist(from, goal)
  local allowed = direct * danger.DETOUR_FACTOR + danger.DETOUR_EXTRA
  local maxr = 0
  for _, z in ipairs(crossed) do maxr = math.max(maxr, z.r) end
  local m = math.max(maxr, (allowed - direct) / 2) + danger.NEAR
  local pts = grid_detour(zs, from, goal, passable, m)
  if pts == nil then pts = grid_detour(zs, from, goal, passable, m * danger.WIDER) end
  if pts == nil then return {blocked = "enemy_on_route", bases = rows} end
  local len = length(from, pts)
  if len > allowed then
    return {blocked = "enemy_on_route", bases = rows, waypoints = pts, length = r1(len),
            direct = r1(direct)}
  end
  return {legs = pts, near = true, detour = {bases = rows, extra = r1(len - direct)}}
end

-- Whether `force`'s own turrets that can fire stand within HELD_TILES of `p`: an ammo turret
-- with ammo, a fluid turret with fluid, an electric turret on a powered network.
danger.HELD_TILES = 24
function danger.held(force, surface, p)
  local list = try(function()
    return surface.find_entities_filtered{position = p, radius = danger.HELD_TILES, force = force,
                                          type = {"ammo-turret", "fluid-turret", "electric-turret"}}
  end) or {}
  for _, t in ipairs(list) do
    if t.valid then
      local armed = false
      if t.type == "ammo-turret" then
        local inv = try(function() return t.get_inventory(defines.inventory.turret_ammo) end)
        armed = inv ~= nil and not inv.is_empty()
      elseif t.type == "fluid-turret" then
        local fb = try(function() return t.fluidbox[1] end)
        armed = fb ~= nil and (fb.amount or 0) > 0
      else
        armed = (try(function() return t.energy end) or 0) > 0
      end
      if armed then return true end
    end
  end
  return false
end

---------------------------------------------------------------------------- place's check

local attack_memo = {}

-- {range, mode, box} of a worm's or turret's attack: attack_parameters.range and range_mode
-- (2.1.25: worms and gun turrets center-to-center, laser turrets center-to-bounding-box), its
-- collision box; nil when the prototype names no range. Measured 2.1.25, a small worm (range 25,
-- center-to-center) and gun turrets: hit at centre distance 25.46 (diagonal), not at 26 (along an
-- axis): the target's radius counts, so center-to-center is taken as the centre distance less
-- the target's radius (half its box's diagonal).
local function attack_of(name)
  local a = attack_memo[name]
  if a == nil then
    a = try(function()
      local p = prototypes.entity[name]
      local ap = p.attack_parameters
      return {range = ap.range, mode = ap.range_mode or "center-to-center", box = p.collision_box}
    end) or false
    if a and (type(a.range) ~= "number" or a.range <= 0) then a = false end
    attack_memo[name] = a
  end
  return a or nil
end

-- Distance from point p to box b ({left_top, right_bottom}).
local function point_box(p, b)
  local dx = math.max(b.left_top.x - p.x, 0, p.x - b.right_bottom.x)
  local dy = math.max(b.left_top.y - p.y, 0, p.y - b.right_bottom.y)
  return math.sqrt(dx * dx + dy * dy)
end

-- Distance between two boxes.
local function box_box(a, b)
  local dx = math.max(b.left_top.x - a.right_bottom.x, 0, a.left_top.x - b.right_bottom.x)
  local dy = math.max(b.left_top.y - a.right_bottom.y, 0, a.left_top.y - b.right_bottom.y)
  return math.sqrt(dx * dx + dy * dy)
end

local function half_diag(b)
  local w, h = b.right_bottom.x - b.left_top.x, b.right_bottom.y - b.left_top.y
  return math.sqrt(w * w + h * h) / 2
end

-- The known worms and enemy turrets (not spawners: they do not shoot) whose attack reaches a
-- building with collision box `box` centred at `pos`, measured as the game measures the attacker's
-- range (range_mode): [{name, kind (worm | turret), position, range, distance (centre to centre),
-- safe_distance (centre to centre beyond which it is out of reach, rounded up, +1)}], nearest
-- first; {} when none.
function danger.in_range(force, surface, pos, box)
  local st = fresh(force, surface)
  local out = {}
  for u, m in pairs(st.list) do
    if m.kind ~= "spawner" and m.e.valid then
      local a = attack_of(m.name)
      local d = dist(m, pos)
      if a and d <= a.range + 16 then
        local wbox = {left_top = {x = m.x + a.box.left_top.x, y = m.y + a.box.left_top.y},
                      right_bottom = {x = m.x + a.box.right_bottom.x,
                                      y = m.y + a.box.right_bottom.y}}
        local gap, extra = d - half_diag(box), half_diag(box)
        if a.mode == "center-to-bounding-box" then
          gap, extra = point_box(m, box), half_diag(box)
        elseif a.mode == "bounding-box-to-bounding-box" then
          gap, extra = box_box(wbox, box), half_diag(box) + half_diag(a.box)
        end
        if gap <= a.range then
          out[#out + 1] = {name = m.name, kind = m.kind, position = {x = r1(m.x), y = r1(m.y)},
                           range = r1(a.range), distance = r1(d),
                           safe_distance = math.ceil(a.range + extra) + 1}
        end
      end
    elseif not m.e.valid then
      st.list[u] = nil
      st.version = st.version + 1
    end
  end
  table.sort(out, function(a, b) return a.distance < b.distance end)
  return out
end

-- True when the character has no gun with ammunition and no armour.
function danger.unarmed(c)
  if combat.gun(c) ~= nil then return false end
  local inv = equipment.inventory(c, "armor")
  return inv == nil or equipment.stack_at(inv, 1) == nil
end

function danger.reset() storage.danger = nil end

return danger
