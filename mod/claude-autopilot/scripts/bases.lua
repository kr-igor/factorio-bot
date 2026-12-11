-- Enemies as the player's map and eyes show them: the `enemies` read (ap_enemies) and the
-- enemy_base_near alert (watch.lua calls bases.check). Reads only (honesty.lua audit list, R).
--
-- Only what the force has charted, or what the character can see (within SIGHT_TILES of it), is
-- listed: honesty.sight. Everything else is not mentioned.
--
-- enemies {x?, y?, radius?} (default: around the character, radius 64, at most 256):
--   {center, radius, evolution = {factor, unit_tier}, units = [...nearest first, <= MAX_UNITS],
--    units_total, spawners = [...], worms = [...], others = [...] (demolishers and the like),
--    bases = [{place, radius, spawners, worms, units, worm_names {name = n}, distance (from
--    the character to the nearest part), nearest = {x, y}, threat = {score, level}, evolution_tier}],
--    nearest_base = {the base nearest the character, as above} | nil}
-- Each entity: {unit_number, name, kind (unit | spawner | worm | demolisher), position,
-- health, max_health, distance}.
--
-- The threat estimate: score = sum of the worms' weights (small 1, medium 3, big 8, behemoth 20)
-- + spawners * (1 + 4 * evolution factor); level low < 8 <= medium < 25 <= high. unit_tier is
-- the biter size the evolution factor mostly sends (small < 0.2, medium < 0.5, big < 0.9, else
-- behemoth).
--
-- enemy_base_near: a spawner (known to watch.lua: charted) within NEAR_TILES of a building of the
-- force, or standing in a polluted chunk. Checked every CHECK_TICKS, PER_TICK spawners per tick
-- (one find_entities_filtered with limit each). Reported after CONFIRM_CHECKS checks in a row
-- found it near; again after REMIND_TICKS while any stays near:
--   {event = "enemy_base_near", count, bases = [{place, spawners, polluted, nearest_building =
--    {name, position, distance}?, worms_known?}], more_bases?}

local honesty = require("scripts.honesty")

local bases = {}

bases.SIGHT_TILES = 40
bases.DEFAULT_RADIUS, bases.MAX_RADIUS = 64, 256
bases.MAX_UNITS, bases.MAX_FIXED, bases.MAX_BASES = 30, 60, 12
bases.JOIN_TILES = 28
bases.WORM_JOIN_TILES = 34
bases.TYPES = {"unit", "unit-spawner", "turret", "segmented-unit", "spider-unit"}

bases.NEAR_TILES = 64
bases.CHECK_TICKS = 600
bases.CONFIRM_CHECKS = 2
bases.REMIND_TICKS = 18000
bases.PER_TICK = 10
bases.ALERT_BASES = 3

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function dist(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end

function bases.kind_of(e)
  local t = e.type
  if t == "unit-spawner" then return "spawner" end
  if t == "turret" then return "worm" end
  if t == "segmented-unit" then return "demolisher" end
  return "unit"
end

local WORM_WEIGHT = {small = 1, medium = 3, big = 8, behemoth = 20}
function bases.worm_weight(name)
  for tier, w in pairs(WORM_WEIGHT) do
    if name:find("^" .. tier) then return w end
  end
  return 3
end

function bases.unit_tier(evo)
  if evo < 0.2 then return "small" end
  if evo < 0.5 then return "medium" end
  if evo < 0.9 then return "big" end
  return "behemoth"
end

-- The enemy force's evolution factor on a surface (0 when unreadable).
function bases.evolution(surface)
  local v = try(function() return game.forces.enemy.get_evolution_factor(surface) end)
  if type(v) ~= "number" then return 0 end
  return v
end

local function row(e, from)
  local health = try(function() return e.health end)
  local mh = try(function() return e.max_health end) or try(function() return e.prototype.get_max_health() end)
  return {unit_number = e.unit_number, name = e.name, kind = bases.kind_of(e),
          position = {x = r1(e.position.x), y = r1(e.position.y)},
          health = health and r1(health) or nil, max_health = mh and r1(mh) or nil,
          distance = r1(dist(from, e.position))}
end

-- Groups spawners and worms into bases: [{members = [entity rows], ...}] (rows hold a `raw`
-- position; the caller shapes them).
function bases.cluster(rows)
  local cl = {}
  local function join(r, limit)
    local best, bd = nil, limit
    for _, c in ipairs(cl) do
      for _, m in ipairs(c.members) do
        local d = dist(m.position, r.position)
        if d <= bd then best, bd = c, d end
      end
    end
    return best
  end
  -- spawners first (they define bases), merging clusters a new spawner links
  for _, r in ipairs(rows) do
    if r.kind == "spawner" then
      local linked = {}
      for _, c in ipairs(cl) do
        for _, m in ipairs(c.members) do
          if m.kind == "spawner" and dist(m.position, r.position) <= bases.JOIN_TILES then
            linked[#linked + 1] = c
            break
          end
        end
      end
      if #linked == 0 then
        cl[#cl + 1] = {members = {r}}
      else
        local into = linked[1]
        into.members[#into.members + 1] = r
        for i = 2, #linked do
          for _, m in ipairs(linked[i].members) do into.members[#into.members + 1] = m end
          for j, c in ipairs(cl) do
            if c == linked[i] then table.remove(cl, j) break end
          end
        end
      end
    end
  end
  for _, r in ipairs(rows) do
    if r.kind == "worm" then
      local c = join(r, bases.WORM_JOIN_TILES)
      if c then c.members[#c.members + 1] = r else cl[#cl + 1] = {members = {r}} end
    end
  end
  return cl
end

local function shape(c, evo, from, units)
  local sx, sy, n = 0, 0, 0
  local spawners, worms, names, score = 0, 0, {}, 0
  local nearest, nd = nil, math.huge
  for _, m in ipairs(c.members) do
    sx, sy, n = sx + m.position.x, sy + m.position.y, n + 1
    if m.kind == "spawner" then
      spawners = spawners + 1
      score = score + 1 + 4 * evo
    else
      worms = worms + 1
      names[m.name] = (names[m.name] or 0) + 1
      score = score + bases.worm_weight(m.name)
    end
    local d = dist(from, m.position)
    if d < nd then nearest, nd = m.position, d end
  end
  local cx, cy = sx / n, sy / n
  local radius = 0
  for _, m in ipairs(c.members) do radius = math.max(radius, dist({x = cx, y = cy}, m.position)) end
  local near_units = 0
  for _, u in ipairs(units or {}) do
    if dist({x = cx, y = cy}, u.position) <= radius + 20 then near_units = near_units + 1 end
  end
  local level = score < 8 and "low" or (score < 25 and "medium" or "high")
  return {place = {x = r1(cx), y = r1(cy)}, radius = r1(radius), spawners = spawners,
          worms = worms, units = near_units, worm_names = names, distance = r1(nd),
          nearest = {x = r1(nearest.x), y = r1(nearest.y)},
          threat = {score = r1(score), level = level}}
end

-- The enemies read. `character` gives the default centre and what it can see.
function bases.read(force, surface, character, args)
  local from = character and character.valid and character.position or {x = 0, y = 0}
  local center = {x = args.x or from.x, y = args.y or from.y}
  local radius = math.min(args.radius or bases.DEFAULT_RADIUS, bases.MAX_RADIUS)
  local sight = honesty.sight(force, surface)
  local list = surface.find_entities_filtered{position = center, radius = radius, force = "enemy",
                                              type = bases.TYPES}
  local units, spawners, worms, others, all = {}, {}, {}, {}, {}
  local hidden = 0
  for _, e in ipairs(list) do
    if e.valid then
      local seen = sight.position(e.position) or dist(from, e.position) <= bases.SIGHT_TILES
      if seen then
        local r = row(e, from)
        local k = r.kind
        if k == "unit" then units[#units + 1] = r
        elseif k == "spawner" then spawners[#spawners + 1] = r
        elseif k == "worm" then worms[#worms + 1] = r
        else others[#others + 1] = r end
        all[#all + 1] = r
      else
        hidden = hidden + 1
      end
    end
  end
  local function nearest_first(t, cap)
    table.sort(t, function(a, b)
      if a.distance ~= b.distance then return a.distance < b.distance end
      return (a.unit_number or 0) < (b.unit_number or 0)
    end)
    local out = {}
    for i = 1, math.min(#t, cap) do out[i] = t[i] end
    return out
  end
  local evo = bases.evolution(surface)
  local clusters = bases.cluster(all)
  local shaped = {}
  for _, c in ipairs(clusters) do shaped[#shaped + 1] = shape(c, evo, from, units) end
  table.sort(shaped, function(a, b) return a.distance < b.distance end)
  local out_bases = {}
  for i = 1, math.min(#shaped, bases.MAX_BASES) do out_bases[i] = shaped[i] end
  local out = {
    center = {x = r1(center.x), y = r1(center.y)}, radius = radius,
    evolution = {factor = r1(evo * 1000) / 1000, unit_tier = bases.unit_tier(evo)},
    units_total = #units, spawners_total = #spawners, worms_total = #worms,
    units = nearest_first(units, bases.MAX_UNITS),
    spawners = nearest_first(spawners, bases.MAX_FIXED),
    worms = nearest_first(worms, bases.MAX_FIXED),
    others = nearest_first(others, bases.MAX_FIXED),
    bases = out_bases, nearest_base = out_bases[1],
  }
  if #shaped > #out_bases then out.more_bases = #shaped - #out_bases end
  return out
end

---------------------------------------------------------------------------- the alert

local NOT_BUILDINGS = {character = true, ["character-corpse"] = true, ["entity-ghost"] = true,
                       corpse = true, ["item-entity"] = true, ["tile-ghost"] = true}

-- {name, position, distance} of the nearest building of `force` within NEAR_TILES of `s`.
local function nearest_building(force, surface, s)
  local list = try(function()
    return surface.find_entities_filtered{position = s.position, radius = bases.NEAR_TILES,
                                          force = force, limit = 8}
  end)
  local best, bd = nil, math.huge
  for _, e in ipairs(list or {}) do
    if e.valid and not NOT_BUILDINGS[e.type] then
      local d = dist(s.position, e.position)
      if d < bd then best, bd = e, d end
    end
  end
  if best == nil then return nil end
  return {name = best.name, position = {x = r1(best.position.x), y = r1(best.position.y)},
          distance = r1(bd)}
end

local function polluted(surface, s)
  local v = try(function() return surface.get_pollution(s.position) end)
  return type(v) == "number" and v > 0
end

local function build(rows)
  local cl = bases.cluster((function()
    local t = {}
    for _, r in ipairs(rows) do t[#t + 1] = r.row end
    return t
  end)())
  local by_unit = {}
  for _, r in ipairs(rows) do by_unit[r.row.unit_number] = r end
  local out = {}
  for _, c in ipairs(cl) do
    local sx, sy, n, poll, nb = 0, 0, 0, false, nil
    for _, m in ipairs(c.members) do
      sx, sy, n = sx + m.position.x, sy + m.position.y, n + 1
      local r = by_unit[m.unit_number]
      poll = poll or r.polluted
      if r.building and (nb == nil or r.building.distance < nb.distance) then nb = r.building end
    end
    out[#out + 1] = {place = {x = r1(sx / n), y = r1(sy / n)}, spawners = n, polluted = poll or nil,
                     nearest_building = nb}
  end
  table.sort(out, function(a, b)
    local da = a.nearest_building and a.nearest_building.distance or math.huge
    local db = b.nearest_building and b.nearest_building.distance or math.huge
    return da < db
  end)
  local ev = {event = "enemy_base_near", count = #rows, bases = {}}
  for i = 1, math.min(#out, bases.ALERT_BASES) do ev.bases[i] = out[i] end
  if #out > #ev.bases then ev.more_bases = #out - #ev.bases end
  return ev
end

local function finish_pass(st, push)
  local tick = game.tick
  local rows, fresh = {}, false
  local seen = {}
  for _, r in ipairs(st.pass.rows) do
    local n = r.row.unit_number
    seen[n] = true
    local u = st.units[n]
    if r.near then
      if u == nil then u = {checks = 0}; st.units[n] = u end
      u.checks = u.checks + 1
      if u.checks >= bases.CONFIRM_CHECKS then
        rows[#rows + 1] = r
        if not u.reported then fresh = true end
      end
    elseif u ~= nil then
      st.units[n] = nil
    end
  end
  for n in pairs(st.units) do
    if not st.pass.checked[n] then st.units[n] = nil end
  end
  st.pass = nil
  if #rows == 0 then st.reported_tick = nil return end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= bases.REMIND_TICKS
  if not (fresh or remind) then return end
  st.reported_tick = tick
  for _, r in ipairs(rows) do st.units[r.row.unit_number].reported = true end
  push(build(rows))
end

-- One step per tick; `d` is watch's storage table (d.spawners: unit_number -> spawner entity;
-- d.base_alert is ours).
function bases.check(d, force, surface, push)
  local tick = game.tick
  local st = d.base_alert
  if st == nil then
    st = {units = {}, last = tick - bases.CHECK_TICKS}
    d.base_alert = st
  end
  if st.pass == nil then
    if tick - st.last < bases.CHECK_TICKS then return end
    st.last = tick
    local list = {}
    for _, s in pairs(d.spawners or {}) do
      if s.valid then list[#list + 1] = s end
    end
    table.sort(list, function(a, b) return (a.unit_number or 0) < (b.unit_number or 0) end)
    st.pass = {list = list, i = 1, rows = {}, checked = {}}
    if #list == 0 then
      st.units = {}
      st.pass = nil
      st.reported_tick = nil
      return
    end
  end
  local p = st.pass
  local last = math.min(p.i + bases.PER_TICK - 1, #p.list)
  for i = p.i, last do
    local s = p.list[i]
    if s.valid and s.unit_number then
      p.checked[s.unit_number] = true
      local b = nearest_building(force, surface, s)
      local pol = polluted(surface, s)
      local base = {unit_number = s.unit_number, name = s.name, kind = "spawner",
                    position = {x = s.position.x, y = s.position.y}}
      p.rows[#p.rows + 1] = {row = base, near = b ~= nil or pol, building = b, polluted = pol}
    end
  end
  p.i = last + 1
  if p.i > #p.list then finish_pass(st, push) end
end

return bases
