-- The map view (ap_map): what a player sees on the map over the whole charted area, as text.
-- Reads only; no game time passes.
--
-- Claude sees only what its map shows (honesty.lua, "what the map shows"): resources and enemy
-- bases come only from chunks the run's force has charted (honesty.sight), never from uncharted
-- land; the force's own buildings are always visible.
--
--   resources  ore patches: the resource tiles of each charted chunk in cells of RES_CELL x
--              RES_CELL tiles; cells of one resource that touch (edges or corners; a fluid such
--              as crude oil within FLUID_REACH cells, its wells stand apart) are one patch:
--              {name, tiles, amount, bbox (tile edges), centre (of its tiles), distance (from
--              `from` to the centre), fluid?}. A fluid's `tiles` counts its wells. Only the part
--              of a patch in the chunks the view covers is counted.
--   enemies    spawners (unit-spawner) and worms (turrets) of a force that is the run force's
--              enemy, in cells of ENEMY_CELL tiles grouped the same way into bases: {spawners,
--              worms, centre, bbox, distance}.
--   buildings  the force's own buildings: count, bbox, count per type (the most common
--              MAX_TYPES; types_total counts the types).
--   charted    the charted extent of the surface: chunks, chunk_bbox (chunk coordinates,
--              inclusive), tile_bbox (tile edges).
-- Lists are nearest first and paged (PAGE per page): total, page, pages.
--
-- Cache: what a chunk holds is read once (find_entities_filtered over the chunk) and kept per
-- surface and chunk in mod storage (storage.map_cache; nothing in the world). A real game raises
-- on_chunk_charted whenever a chunk is charted again (the character's surroundings, radars):
-- that marks the chunk's entry stale, and a stale entry older than REFRESH_TICKS is read again on
-- the next view, so the view follows the map's own updates. The test interface's charted marks
-- (dev_chart) forget the marked chunks' entries.

local honesty = require("scripts.honesty")

local map = {}

map.CHUNK = 32
map.RES_CELL = 4        -- tiles per resource cell side (divides CHUNK)
map.ENEMY_CELL = 16     -- tiles per enemy cell side (divides CHUNK)
map.FLUID_REACH = 4     -- cells: a fluid's wells this far apart are one patch
map.REFRESH_TICKS = 3600
map.PAGE = 20
map.MAX_TYPES = 15
map.MAX_SIDE = 4096     -- an area's tiles per side; a radius at most half of it
map.KINDS = {resources = true, enemies = true, buildings = true}

-- cell keys: gx * KEY + gy, unique for |gx|, |gy| < KEY / 2 (cells of a map up to 1M tiles out)
local KEY = 4194304
local SCAN_TYPES = {"resource", "unit-spawner", "turret"}
local NOT_BUILDINGS = {character = true, ["character-corpse"] = true, ["item-entity"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, corpse = true,
                       ["item-request-proxy"] = true, projectile = true, explosion = true,
                       ["rail-remnants"] = true}

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

local function surface_key(surface)
  local ok, i = pcall(function() return surface.index end)
  if ok and i ~= nil then return i end
  return surface.name
end

local function cache_of(surface)
  storage.map_cache = storage.map_cache or {}
  local k = surface_key(surface)
  local c = storage.map_cache[k]
  if c == nil then
    c = {}
    storage.map_cache[k] = c
  end
  return c
end

-- on_chunk_charted: the chunk was charted (again); its entry is read again once it is older than
-- REFRESH_TICKS.
function map.on_chunk_charted(ev)
  local all = storage.map_cache
  local c = all and ev.position and all[ev.surface_index]
  if c == nil then return end
  local e = c[ev.position.x .. "," .. ev.position.y]
  if e then e.stale = true end
end

-- The test interface's marks (dev_chart): forget the entries of chunks cx1..cx2 x cy1..cy2 of
-- `surface` (every entry of the surface when `all`).
function map.forget(surface, cx1, cy1, cx2, cy2, all)
  local cache = storage.map_cache
  if cache == nil then return end
  local k = surface_key(surface)
  if all then
    cache[k] = nil
    return
  end
  local c = cache[k]
  if c == nil or cx1 == nil then return end
  for cy = cy1, cy2 do
    for cx = cx1, cx2 do c[cx .. "," .. cy] = nil end
  end
end

local fluid_of = {}
local function is_fluid(name)
  local v = fluid_of[name]
  if v == nil then
    v = false
    local ok, p = pcall(function() return prototypes.entity[name] end)
    local mp = ok and p and p.mineable_properties
    for _, prod in pairs(mp and mp.products or {}) do
      if prod.type == "fluid" then v = true end
    end
    fluid_of[name] = v
  end
  return v
end

-- What chunk (cx, cy) holds: res[name] = list of cells {gx, gy, n, amt, x1, y1, x2, y2, sx, sy}
-- (tile coordinates; sx / sy sum the tiles' x / y), en = list of {name, kind, x, y, force}.
local function read_chunk(surface, cx, cy)
  local C, RC = map.CHUNK, map.RES_CELL
  local x0, y0 = cx * C, cy * C
  local cells, en = {}, {}
  local found = surface.find_entities_filtered{area = {{x0, y0}, {x0 + C, y0 + C}},
                                               type = SCAN_TYPES}
  for _, e in pairs(found) do
    if e.valid then
      local p = e.position
      if math.floor(p.x / C) == cx and math.floor(p.y / C) == cy then
        if e.type == "resource" then
          local name = e.name
          local tx, ty = math.floor(p.x), math.floor(p.y)
          local gx, gy = math.floor(tx / RC), math.floor(ty / RC)
          local by = cells[name]
          if by == nil then
            by = {}
            cells[name] = by
          end
          local key = gx * KEY + gy
          local cell = by[key]
          if cell == nil then
            cell = {gx = gx, gy = gy, n = 0, amt = 0, x1 = tx, y1 = ty, x2 = tx, y2 = ty,
                    sx = 0, sy = 0}
            by[key] = cell
          end
          cell.n = cell.n + 1
          cell.amt = cell.amt + e.amount
          if tx < cell.x1 then cell.x1 = tx end
          if ty < cell.y1 then cell.y1 = ty end
          if tx > cell.x2 then cell.x2 = tx end
          if ty > cell.y2 then cell.y2 = ty end
          cell.sx = cell.sx + tx
          cell.sy = cell.sy + ty
        else
          en[#en + 1] = {name = e.name, kind = e.type == "unit-spawner" and "spawner" or "worm",
                         x = p.x, y = p.y, force = e.force.name}
        end
      end
    end
  end
  local res = {}
  for name, by in pairs(cells) do
    local list = {}
    for _, cell in pairs(by) do list[#list + 1] = cell end
    res[name] = list
  end
  return {tick = game.tick, res = res, en = en}
end

-- Cells (key -> {gx, gy, ...}) of one kind grouped: cells within `reach` cells of each other
-- (edges and corners) are one group. Returns a list of cell lists.
local function group(cells, reach)
  local seen, groups = {}, {}
  for key, cell in pairs(cells) do
    if not seen[key] then
      seen[key] = true
      local g, stack = {}, {cell}
      while #stack > 0 do
        local cur = stack[#stack]
        stack[#stack] = nil
        g[#g + 1] = cur
        for dx = -reach, reach do
          for dy = -reach, reach do
            local k = (cur.gx + dx) * KEY + (cur.gy + dy)
            local nb = cells[k]
            if nb and not seen[k] then
              seen[k] = true
              stack[#stack + 1] = nb
            end
          end
        end
      end
      groups[#groups + 1] = g
    end
  end
  return groups
end

local function distance(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end

local function box_distance(p, x1, y1, x2, y2)
  local dx = math.max(x1 - p.x, 0, p.x - x2)
  local dy = math.max(y1 - p.y, 0, p.y - y2)
  return math.sqrt(dx * dx + dy * dy)
end

-- One page of `list` (sorted nearest first): {total, page, pages, <key> = the page's items}.
local function page_of(list, page, key)
  local pages = math.max(1, math.ceil(#list / map.PAGE))
  local out = {total = #list, page = page, pages = pages}
  local items = {}
  for i = (page - 1) * map.PAGE + 1, math.min(#list, page * map.PAGE) do
    items[#items + 1] = list[i].out
  end
  out[key] = items
  return out
end

local function patches_of(res_cells, from)
  local patches, by_name = {}, {}
  for name, cells in pairs(res_cells) do
    local fluid = is_fluid(name)
    for _, g in ipairs(group(cells, fluid and map.FLUID_REACH or 1)) do
      local n, amt, sx, sy = 0, 0, 0, 0
      local x1, y1, x2, y2 = math.huge, math.huge, -math.huge, -math.huge
      for _, c in ipairs(g) do
        n, amt, sx, sy = n + c.n, amt + c.amt, sx + c.sx, sy + c.sy
        if c.x1 < x1 then x1 = c.x1 end
        if c.y1 < y1 then y1 = c.y1 end
        if c.x2 > x2 then x2 = c.x2 end
        if c.y2 > y2 then y2 = c.y2 end
      end
      local centre = {x = r1(sx / n + 0.5), y = r1(sy / n + 0.5)}
      local d = distance(from, centre)
      local out = {name = name, tiles = n, amount = amt, centre = centre, distance = r1(d),
                   bbox = {left_top = {x = x1, y = y1}, right_bottom = {x = x2 + 1, y = y2 + 1}}}
      if fluid then out.fluid = true end
      patches[#patches + 1] = {d = d, out = out}
      local s = by_name[name]
      if s == nil then
        s = {patches = 0, tiles = 0, amount = 0}
        by_name[name] = s
      end
      s.patches, s.tiles, s.amount = s.patches + 1, s.tiles + n, s.amount + amt  -- audit: R
    end
  end
  table.sort(patches, function(a, b) return a.d < b.d end)
  return patches, by_name
end

local function bases_of(en_cells, from)
  local bases, spawners, worms = {}, 0, 0
  for _, g in ipairs(group(en_cells, 1)) do
    local s, w, sx, sy, n = 0, 0, 0, 0, 0
    local x1, y1, x2, y2 = math.huge, math.huge, -math.huge, -math.huge
    for _, c in ipairs(g) do
      for _, e in ipairs(c.list) do
        if e.kind == "spawner" then s = s + 1 else w = w + 1 end
        n, sx, sy = n + 1, sx + e.x, sy + e.y
        x1, y1 = math.min(x1, e.x), math.min(y1, e.y)
        x2, y2 = math.max(x2, e.x), math.max(y2, e.y)
      end
    end
    local centre = {x = r1(sx / n), y = r1(sy / n)}
    local d = distance(from, centre)
    bases[#bases + 1] = {d = d, out = {spawners = s, worms = w, centre = centre, distance = r1(d),
      bbox = {left_top = {x = math.floor(x1), y = math.floor(y1)},
              right_bottom = {x = math.ceil(x2), y = math.ceil(y2)}}}}
    spawners, worms = spawners + s, worms + w
  end
  table.sort(bases, function(a, b) return a.d < b.d end)
  return bases, spawners, worms
end

local function buildings_of(force, surface, view)
  local filter = {force = force}
  if view.area then
    filter.area = {{view.area.x1, view.area.y1}, {view.area.x2, view.area.y2}}
  elseif view.radius then
    filter.position, filter.radius = view.centre, view.radius
  end
  local count, by_type = 0, {}
  local x1, y1, x2, y2 = math.huge, math.huge, -math.huge, -math.huge
  for _, e in pairs(surface.find_entities_filtered(filter)) do
    if e.valid and not NOT_BUILDINGS[e.type] then
      count = count + 1
      by_type[e.type] = (by_type[e.type] or 0) + 1
      local p = e.position
      x1, y1 = math.min(x1, p.x), math.min(y1, p.y)
      x2, y2 = math.max(x2, p.x), math.max(y2, p.y)
    end
  end
  local types = {}
  for t, n in pairs(by_type) do types[#types + 1] = {t, n} end
  table.sort(types, function(a, b) return a[2] > b[2] or (a[2] == b[2] and a[1] < b[1]) end)
  local out = {count = count, types_total = #types, types = {}}
  for i = 1, math.min(#types, map.MAX_TYPES) do out.types[types[i][1]] = types[i][2] end
  if count > 0 then
    out.bbox = {left_top = {x = math.floor(x1), y = math.floor(y1)},
                right_bottom = {x = math.ceil(x2), y = math.ceil(y2)}}
  end
  return out
end

-- Whether `force` counts `name` (a force name) as an enemy; cached per view.
local function enemy_check(force)
  local known = {}
  return function(name)
    local v = known[name]
    if v == nil then
      v = false
      if name ~= force.name then
        local ok, res = pcall(function() return force.is_enemy(game.forces[name]) end)
        if ok then v = res == true else v = name == "enemy" end
      end
      known[name] = v
    end
    return v
  end
end

-- The map of `force` on `surface`, distances from `from` ({x, y}).
-- view = {area = {x1, y1, x2, y2}? | centre = {x, y} and radius?, kinds = {resources = true, ...},
--         page = 1.., resource = name?}
function map.view(force, surface, from, view)
  local C = map.CHUNK
  local sight = honesty.sight(force, surface)
  local cache = cache_of(surface)
  local tick = game.tick
  local kinds, page = view.kinds, view.page or 1
  local want_chunks = kinds.resources or kinds.enemies
  local area, centre, radius = view.area, view.centre, view.radius
  local function covers(cx, cy)
    local x0, y0 = cx * C, cy * C
    if area then
      return x0 < area.x2 and x0 + C > area.x1 and y0 < area.y2 and y0 + C > area.y1
    elseif radius then
      return box_distance(centre, x0, y0, x0 + C, y0 + C) <= radius
    end
    return true
  end

  local charted, covered, read = 0, 0, 0
  local cx1, cy1, cx2, cy2 = math.huge, math.huge, -math.huge, -math.huge
  local res_cells, en_cells = {}, {}
  local is_enemy = enemy_check(force)
  local EC = map.ENEMY_CELL
  for c in surface.get_chunks() do
    if sight.charted(c.x, c.y) then
      charted = charted + 1
      if c.x < cx1 then cx1 = c.x end
      if c.y < cy1 then cy1 = c.y end
      if c.x > cx2 then cx2 = c.x end
      if c.y > cy2 then cy2 = c.y end
      if want_chunks and covers(c.x, c.y) then
        covered = covered + 1
        local key = c.x .. "," .. c.y
        local entry = cache[key]
        if entry == nil or (entry.stale and tick - entry.tick >= map.REFRESH_TICKS) then
          entry = read_chunk(surface, c.x, c.y)
          cache[key] = entry
          read = read + 1
        end
        if kinds.resources then
          for name, list in pairs(entry.res) do
            if view.resource == nil or view.resource == name then
              local by = res_cells[name]
              if by == nil then
                by = {}
                res_cells[name] = by
              end
              for _, cell in ipairs(list) do by[cell.gx * KEY + cell.gy] = cell end
            end
          end
        end
        if kinds.enemies then
          for _, e in ipairs(entry.en) do
            if is_enemy(e.force) then
              local gx, gy = math.floor(e.x / EC), math.floor(e.y / EC)
              local k = gx * KEY + gy
              local cell = en_cells[k]
              if cell == nil then
                cell = {gx = gx, gy = gy, list = {}}
                en_cells[k] = cell
              end
              cell.list[#cell.list + 1] = e
            end
          end
        end
      end
    end
  end

  local out = {tick = tick, from = {x = r1(from.x), y = r1(from.y)}, surface = surface.name,
               charted = {chunks = charted}}
  if charted > 0 then
    out.charted.chunk_bbox = {left_top = {x = cx1, y = cy1}, right_bottom = {x = cx2, y = cy2}}
    out.charted.tile_bbox = {left_top = {x = cx1 * C, y = cy1 * C},
                             right_bottom = {x = (cx2 + 1) * C, y = (cy2 + 1) * C}}
  end
  if area then out.area = area end
  if radius then out.centre, out.radius = {x = r1(centre.x), y = r1(centre.y)}, radius end
  if area or radius then
    out.charted.covered = covered
    local box = area or {x1 = centre.x - radius, y1 = centre.y - radius,
                         x2 = centre.x + radius, y2 = centre.y + radius}
    out.uncharted_chunks = honesty.charted_area(force, surface, box,
      function(cx, cy) return covers(cx, cy) end, sight).uncharted
  end
  out.chunks_read = read
  if kinds.resources then
    local patches, by_name = patches_of(res_cells, from)
    out.resources = page_of(patches, page, "patches")
    out.resources.by_name = by_name
    if view.resource then out.resources.resource = view.resource end
  end
  if kinds.enemies then
    local bases, spawners, worms = bases_of(en_cells, from)
    out.enemies = page_of(bases, page, "bases")
    out.enemies.spawners, out.enemies.worms = spawners, worms
  end
  if kinds.buildings then out.buildings = buildings_of(force, surface, view) end
  return out
end

---------------------------------------------------------------------------- ore tiles

map.MAX_ORE_SIDE = 256     -- ore_tiles: an area's tiles per side
map.MAX_ORE_BYTES = 8000   -- ore_tiles: the reply's JSON stays under this (rows cut past it)

-- ap_ore_tiles: the tiles of `resource` inside `area` ({x1, y1, x2, y2}, whole tiles, at most
-- MAX_ORE_SIDE per side) as the map's ore overlay shows them: only in chunks the force has
-- charted (honesty.sight); the rest of the area is reported only as uncharted chunks ([cx, cy]:
-- where the map is black, never what is there). Reads only (find_entities_filtered per charted
-- chunk); no game time passes.
--   rows:    [[y, x, w, x, w, ...], ...] per tile row (y) the runs of ore tiles: each from x,
--            w tiles long; rows sorted by y, runs by x;
--   tiles, amount {total, min, max, mean}: over every ore tile found in the area (a fluid such
--            as crude oil: its wells and their yield amounts);
--   charted_chunks, uncharted_chunks, uncharted.
-- Past MAX_ORE_BYTES the last rows are left out: truncated = true, rows_listed, and next_y1 (the
-- first row left out: ask again from there).
function map.ore_tiles(force, surface, resource, area)
  local sight = honesty.sight(force, surface)
  local hidden = honesty.charted_area(force, surface, area, nil, sight)
  local C = map.CHUNK
  local rows, seen = {}, {}
  local tiles, total, lo, hi = 0, 0, nil, nil
  for _, c in ipairs(hidden.charted) do
    local x1, y1 = math.max(area.x1, c.x * C), math.max(area.y1, c.y * C)
    local x2, y2 = math.min(area.x2, c.x * C + C), math.min(area.y2, c.y * C + C)
    for _, e in pairs(surface.find_entities_filtered{area = {{x1, y1}, {x2, y2}},
                                                      type = "resource", name = resource}) do
      if e.valid then
        local tx, ty = math.floor(e.position.x), math.floor(e.position.y)
        local key = tx .. "," .. ty
        if tx >= x1 and tx < x2 and ty >= y1 and ty < y2 and not seen[key] then
          seen[key] = true
          local row = rows[ty]
          if row == nil then row = {}; rows[ty] = row end
          row[#row + 1] = tx
          local a = e.amount or 0
          tiles = tiles + 1
          total = total + a
          if lo == nil or a < lo then lo = a end
          if hi == nil or a > hi then hi = a end
        end
      end
    end
  end
  local ys = {}
  for y in pairs(rows) do ys[#ys + 1] = y end
  table.sort(ys)
  local out_rows = {}
  for _, y in ipairs(ys) do
    local xs = rows[y]
    table.sort(xs)
    local r = {y}
    local start, prev = nil, nil
    for _, x in ipairs(xs) do
      if start ~= nil and x == prev + 1 then
        prev = x
      else
        if start ~= nil then r[#r + 1] = start; r[#r + 1] = prev - start + 1 end
        start, prev = x, x
      end
    end
    if start ~= nil then r[#r + 1] = start; r[#r + 1] = prev - start + 1 end
    out_rows[#out_rows + 1] = r
  end
  local uncharted = {}
  for i, c in ipairs(hidden.uncharted_list) do uncharted[i] = {c.x, c.y} end
  local out = {resource = resource,
               area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2},
               rows = out_rows, tiles = tiles,
               amount = {total = total, min = lo or 0, max = hi or 0,
                         mean = tiles > 0 and math.floor(total / tiles + 0.5) or 0},
               charted_chunks = #hidden.charted, uncharted_chunks = hidden.uncharted,
               uncharted = uncharted, tick = game.tick}
  local size = #helpers.table_to_json(out)
  if size > map.MAX_ORE_BYTES then
    local n_rows = #out_rows
    while #out_rows > 0 and #helpers.table_to_json(out) > map.MAX_ORE_BYTES do
      local cut = math.max(1, math.floor(#out_rows / 8))
      for _ = 1, cut do out_rows[#out_rows] = nil end
    end
    out.truncated = true
    out.rows_listed = #out_rows
    out.rows_total = n_rows
    out.next_y1 = ys[#out_rows + 1]
  end
  return out
end

return map
