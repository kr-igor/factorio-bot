-- Proactive map alerts, as game events (events.lua's buffer): what Claude would learn only by
-- polling. Reads only; it changes nothing (honesty.lua's audit list, item 12). Only while a run
-- is running, for the run's force, on every surface it has buildings on (surfaces.lua); every event
-- carries `surface` (its name). Only what the force has charted (honesty.sight): Claude sees only
-- what its map shows. The map scan (resources, enemies, pollution) is of the home surface, the
-- character's when the run started, and of the planet the character stands on when that is
-- another one (it landed there: resources and enemies only, kept per planet); defences, construction, trains, supply and contamination
-- are checked on every surface, each with its own state, one other surface per tick in turn.
--
--   resources_charted      newly charted chunks hold ore patches not seen before:
--                          {patches = [{resource, position (centre), tiles, amount, distance
--                          (from the force's spawn)}], more? (patches not listed), more_by_resource?}.
--                          Once per patch (a patch spread over chunks charted one after the other is
--                          reported once, after SETTLE_TICKS without news of it); the MAX_LISTED
--                          nearest are listed, the rest counted.
--   enemies_charted        newly charted chunks hold spawners or worms not seen before:
--                          {count, spawners, worms, nearest = {name, position, distance_to_building?
--                          (to the force's nearest building), building?}}.
--   supply_short          >= 5 machines have been starved on the same item for 3 minutes or more
--                          (supply.lua's tracker): {item, machines, produced_per_s, demand_per_s};
--                          at most once per item per 10 minutes.
--   pollution_near_spawners the pollution cloud reached, or came within NEAR_CHUNKS chunks of, a
--                          known spawner: {distance_chunks (cloud edge to the nearest such
--                          spawner's chunk; 0 = reached), touching (spawners the cloud is on),
--                          nearest = {name, position, unit_number}}. Once per change in band: when
--                          the nearest band gets closer, or more spawners are touched; after the
--                          cloud recedes, again. A touched spawner is kept in d.touched (tick):
--                          rating.lua's nests absorbing pollution count it for ABSORB_TICKS.
--   defences_low          turrets of any kind (ammo, fluid, electric, artillery) empty or low on
--                          supply, grouped by place and kind (defences.lua): {count, empty,
--                          groups = [{place, count, empty, kind, worst, needs}]}.
--   buildings_damaged     turrets, walls and gates under half health with no enemy hit on them for
--                          30 s (damaged.lua): {count, worst = [{name, unit_number, position,
--                          health_pct}], places = [{place, count}]}.
--   machines_down         crafting machines, furnaces, drills, labs, inserters, pumps, boilers and
--                          generators in no_fuel, no_power, low_power, no_minable_resources or
--                          low_input_fluid for 2 minutes or more, grouped by reason and name
--                          (machines.lua): {count, oldest_minutes, groups = [{reason, name, count,
--                          oldest_minutes, places, example}]}; reminded every 5 minutes.
--   outdated_machines     machines of a name whose better tier the force can craft now (outdated.lua)
--   machines_underused    groups of assembling machines, furnaces, drills and labs working under 60% of
--                          the samples of the last 5-10 minutes (underused.lua, fed by machines.lua's
--                          sweep): {working_pct, window_minutes, groups = [{name, recipe?|resource?,
--                          count, working_pct, idle_state, idle_pct, missing_item?, product?, places,
--                          hint}]}; reminded every 10 minutes.
--   resources_low         drills of one ore whose ore runs out in under 30, then 10 game minutes at
--                          the measured rate (depletion.lua, fed by machines.lua's sweep): {resource,
--                          drills, position, bbox, ore_left, minutes_left, per_min, patches = [{position,
--                          amount, tiles, distance}] (charted, no drill on them, nearest first), note?}.
--   power_short           an electric network whose consumers got less than they asked for for a
--                          minute (machines.lua): {network, satisfaction, demand_w,
--                          production_max_w, minutes, position}.
--   construction_stalled  ghosts that waited 3 minutes or more with the same reason (no roboport
--                          covers them, no construction robots, items missing in the network),
--                          grouped by reason (construction.lua): {count, oldest_minutes, groups =
--                          [{reason, item?, count, oldest_minutes, places, example}]}.
--   logistics_short, robots_short, storage_full, coverage_gap: the base as robots keep it
--                          (logistics.lua's header: target stocks and requests unfilled, robots
--                          against the work or a congested charging queue, storage chests over
--                          90%, buildings outside construction coverage).
--   train_stuck           a train in no_path, out of fuel or not moving when it should be (trains.lua):
--                          {count, trains = [{id, reason, detail, state, minutes, position,
--                          destination?, locomotives}]}.
--   enemy_base_near       a known spawner within bases.NEAR_TILES of a building or in a polluted
--                          chunk (bases.lua): {count, bases = [{place, spawners, polluted?,
--                          nearest_building?}], more_bases?}.
--   defence_outgunned     a defended site (turrets chained within 24 tiles) beats too small an
--                          attack group of the units the evolution sends, now or in 30 minutes
--                          at the current trend (rating.lua): {count, sites = [{place, verdict,
--                          in_30_min?, beats, vs, reason, turrets, under_attack?,
--                          attacks_coming?}], evolution}.
--   evolution_tier        a new enemy unit starts to spawn within 20 game minutes ("soon") or
--                          just did ("changed") (rating.lua): {stage, at, units, factor,
--                          per_hour?, eta_minutes?}.
--   nest_absorbing_pollution charted spawners in polluted chunks within 224 tiles of a building
--                          (rating.lua): {count, nests = [{place, spawners, worms, threat,
--                          distance, nearest_building}], more?}.
--   platform_trouble      a space platform with a damaged hull, thrusters without fuel, a stuck
--                          schedule or ghosts unbuilt for 5 minutes (space.lua): {count, platforms =
--                          [{index, name, state, location?, trouble = [{reason, detail, minutes}]}]}.
--   rocket_ready          a rocket silo holds a finished rocket and auto-launch is off (space.lua):
--                          {count, silos = [{unit_number, position, cargo}]}.
--   belt_contaminated     a belt line carries an item no consumer along it takes (contamination.lua):
--                          {item, line_at, enters_at?, via?, entry_unknown?, consumers_on_line,
--                          belts}; once per line and item, again after 5 minutes while it persists.
--
-- Coverage of the factory: machines, defences, construction, contamination, trains and space are
-- walked by scripts/sweep.lua (a chunk cursor per watcher and surface, a fixed budget per tick, no
-- entity cap): a sweep lasts as long as the factory is big, thresholds count from each entity's own
-- first-seen tick, and those alerts carry sweep_s (seconds the last sweep took: how fresh they are).
--
-- Cost: nothing is read in on_tick except small slices. on_chunk_charted queues the chunk (once
-- per RESCAN_TICKS); SCAN_PER_TICK queued chunks are read per tick (one find_entities_filtered for
-- resources, one for enemies, over that chunk's area); the chunks charted before the run are read
-- silently the same way (the baseline: they are not news). The known spawners are kept from those
-- reads, on_biter_base_built and on_entity_died, never searched surface-wide. The pollution check
-- starts every POLLUTION_TICKS and reads PASS_PER_TICK spawner chunks per tick (rings around the
-- chunk, cached for the pass). The state is in storage.watch; watch.reset (ap_start) clears it.

local run = require("scripts.run")
local runner = require("scripts.runner")
local honesty = require("scripts.honesty")
local events = require("scripts.events")
local supply = require("scripts.supply")
local defences = require("scripts.defences")
local damaged = require("scripts.damaged")
local contamination = require("scripts.contamination")
local machines = require("scripts.machines")
local construction = require("scripts.construction")
local logistics = require("scripts.logistics")
local trains = require("scripts.trains")
local bases = require("scripts.bases")
local rating = require("scripts.rating")
local perf = require("scripts.perf")
local space = require("scripts.space")
local surfaces = require("scripts.surfaces")

local watch = {}

local contamination_tick = perf.wrap("tick_contamination", contamination.tick)
local construction_tick = perf.wrap("tick_construction", construction.tick)
local logistics_tick = perf.wrap("tick_logistics", logistics.tick)
local machines_tick = perf.wrap("tick_machines", machines.tick)
local trains_check = perf.wrap("tick_trains", trains.check)
local space_check = perf.wrap("tick_space", space.check)
local defences_check = perf.wrap("tick_defences", defences.check)
local damaged_check = perf.wrap("tick_damaged", damaged.check)
local rating_check = perf.wrap("tick_rating", rating.check)

watch.SCAN_PER_TICK = 2
watch.BASELINE_PER_TICK = 100     -- chunks looked at per tick to queue the already charted map
watch.RESCAN_TICKS = 7200         -- a chunk charted again is read again after this long
watch.SETTLE_TICKS = 120          -- news is reported after this long without more of it
watch.POLLUTION_TICKS = 600
watch.PASS_PER_TICK = 25
watch.NEAR_CHUNKS = 3
watch.MAX_LISTED = 5
watch.MAX_CANDIDATES = 12         -- enemies measured against the buildings

local C = honesty.CHUNK

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function pos_of(p) return {x = r2(p.x), y = r2(p.y)} end

function watch.reset()
  storage.watch = nil
end

local function data()
  local d = storage.watch
  if d == nil then
    d = {queue = {}, head = 1, tail = 0, queued = {}, scanned = {}, patches = {}, next_patch = 1,
         chunk_patch = {}, pending_patches = {}, enemies_known = {}, spawners = {},
         pending_enemies = {}, band = {best = nil, touching = 0}}
    storage.watch = d
  end
  return d
end

-- The chart scan's state of a planet other than home that the character landed on (the same
-- fields as the home's, which are in storage.watch itself): storage.watch.scans[name].
local function scan_state(d, name)
  d.scans = d.scans or {}
  local s = d.scans[name]
  if s == nil then
    s = {queue = {}, head = 1, tail = 0, queued = {}, scanned = {}, patches = {}, next_patch = 1,
         chunk_patch = {}, pending_patches = {}, enemies_known = {}, spawners = {},
         pending_enemies = {}, away = true}
    d.scans[name] = s
  end
  return s
end
watch.scan_state = scan_state

-- The planet's surface the character stands on when it is not the home surface; nil at home, on
-- a platform or in flight.
local function away_planet(character, home)
  local ok, s, planet = pcall(function()
    local sf = character.surface
    return sf, sf.planet
  end)
  if not ok or s == nil or planet == nil or s == home then return nil end
  local okp, pod = pcall(function() return character.cargo_pod end)
  if okp and pod ~= nil then return nil end
  return s
end

-- The run's force, its home surface and character, or nil. The home surface is the character's
-- surface when the run started (nauvis): the map scan, the enemy bases and the pollution check
-- stay on it however far the character travels. The other checks follow the force's buildings
-- (surfaces.lua): the home surface every tick, every other surface one per tick in turn.
local function context()
  if run.state() ~= "running" then return nil end
  local _, character = runner.resolve()
  if character == nil or not character.valid then return nil end
  local d = data()
  local home = d.home ~= nil and game.surfaces[d.home] or nil
  if home == nil or home.valid == false then
    home = character.surface
    d.home = home.name
  end
  return character.force, home, character
end

local function enqueue(d, cx, cy, silent)
  local key = cx .. "," .. cy
  if d.queued[key] then return end
  local last = d.scanned[key]
  if last ~= nil and game.tick - last < watch.RESCAN_TICKS then return end
  d.queued[key] = true
  d.tail = d.tail + 1
  d.queue[d.tail] = {cx, cy, silent}
end

-- on_chunk_charted: queue the chunk of the run's force and surface.
function watch.on_chunk_charted(ev)
  local force, surface, character = context()
  if force == nil or ev.position == nil then return end
  local ok, same = pcall(function()
    return (ev.force == nil or ev.force == force or ev.force.name == force.name) and
           (ev.surface_index == nil or surface.index == nil or ev.surface_index == surface.index)
  end)
  if ok and same then
    enqueue(data(), ev.position.x, ev.position.y, false)
    return
  end
  -- the planet the character landed on
  local away = away_planet(character, surface)
  local ok2, there = pcall(function()
    return (ev.force == nil or ev.force == force or ev.force.name == force.name) and
           ev.surface_index == away.index
  end)
  if away ~= nil and ok2 and there then
    enqueue(scan_state(data(), away.name), ev.position.x, ev.position.y, false)
  end
end

-- The test interface's marks (control.lua dev_chart): the chunks cx1..cx2 x cy1..cy2 count as
-- charted just now.
function watch.test_charted(cx1, cy1, cx2, cy2, surface)
  local force, home = context()
  if force == nil or cx1 == nil then return end
  local d = data()
  local name = surface ~= nil and (type(surface) == "string" and surface or surface.name) or nil
  if name ~= nil and name ~= home.name then d = scan_state(d, name) end
  for cy = cy1, cy2 do
    for cx = cx1, cx2 do enqueue(d, cx, cy, false) end
  end
end

-- A base the biters built: a spawner or worm in a charted chunk is known (quietly: it is not in
-- newly charted land), so the pollution check follows it.
function watch.on_biter_base_built(ev)
  local force, surface = context()
  local e = ev.entity
  if force == nil or e == nil or not e.valid or e.unit_number == nil then return end
  local d = data()
  if d.enemies_known[e.unit_number] then return end
  local sight = honesty.sight(force, surface)
  if not sight.position(e.position) then return end
  d.enemies_known[e.unit_number] = true
  if e.type == "unit-spawner" then d.spawners[e.unit_number] = e end
end

function watch.on_entity_died(ev)
  local e = ev.entity
  local d = storage.watch
  if d == nil or e == nil or not e.valid or e.type ~= "unit-spawner" then return end
  if e.unit_number then d.spawners[e.unit_number] = nil end
end

---------------------------------------------------------------------------- reading a chunk

local function chunk_key(name, cx, cy) return name .. "|" .. cx .. "," .. cy end

local function add_resource(d, name, cx, cy, count, amount, sx, sy, silent)
  local k = chunk_key(name, cx, cy)
  local own = d.chunk_patch[k] and d.patches[d.chunk_patch[k]]
  if own ~= nil then
    -- the chunk read again (charted again, a radar's cover): its part is replaced, not added,
    -- so a patch's amount follows the mining (depletion.lua lists untouched patches by it)
    own.parts = own.parts or {}
    local old = own.parts[k]
    if old ~= nil then
      own.count, own.amount, own.sx, own.sy = own.count - old[1], own.amount - old[2],
                                                own.sx - old[3], own.sy - old[4]
    end
    own.parts[k] = {count, amount, sx, sy}
    own.count, own.amount, own.sx, own.sy = own.count + count, own.amount + amount,
                                            own.sx + sx, own.sy + sy
    return
  end
  local ids, order = {}, {}
  for dy = -1, 1 do
    for dx = -1, 1 do
      local id = d.chunk_patch[chunk_key(name, cx + dx, cy + dy)]
      if id ~= nil and not ids[id] then ids[id] = true; order[#order + 1] = id end
    end
  end
  local p
  if #order == 0 then
    p = {id = d.next_patch, name = name, count = 0, amount = 0, sx = 0, sy = 0, chunks = {},
         parts = {}, reported = silent}
    d.next_patch = d.next_patch + 1
    d.patches[p.id] = p
  else
    p = d.patches[order[1]]
    for i = 2, #order do   -- the chunk joins patches seen apart: one patch now
      local q = d.patches[order[i]]
      p.count, p.amount, p.sx, p.sy = p.count + q.count, p.amount + q.amount, p.sx + q.sx, p.sy + q.sy
      for _, qk in ipairs(q.chunks) do
        d.chunk_patch[qk] = p.id
        p.chunks[#p.chunks + 1] = qk
      end
      p.parts = p.parts or {}
      for qk, part in pairs(q.parts or {}) do p.parts[qk] = part end
      p.reported = p.reported or q.reported
      d.patches[q.id], d.pending_patches[q.id] = nil, nil
    end
  end
  d.chunk_patch[k] = p.id
  p.chunks[#p.chunks + 1] = k
  p.parts = p.parts or {}
  p.parts[k] = {count, amount, sx, sy}
  p.count, p.amount, p.sx, p.sy = p.count + count, p.amount + amount, p.sx + sx, p.sy + sy
  if silent then p.reported = true end
  if not p.reported then
    p.tick = game.tick
    d.pending_patches[p.id] = true
  end
end

local function scan_chunk(d, surface, cx, cy, silent)
  local area = {{cx * C, cy * C}, {cx * C + C, cy * C + C}}
  local ok, found = pcall(function()
    return surface.find_entities_filtered{area = area, type = "resource"}
  end)
  if ok then
    local by = {}
    for _, e in pairs(found) do
      if e.valid then
        local g = by[e.name]
        if g == nil then g = {n = 0, sum = 0, sx = 0, sy = 0}; by[e.name] = g end
        g.n = g.n + 1
        g.sum = g.sum + (e.amount or 0)
        g.sx, g.sy = g.sx + e.position.x, g.sy + e.position.y
      end
    end
    for name, g in pairs(by) do
      add_resource(d, name, cx, cy, g.n, g.sum, g.sx, g.sy, silent)
    end
    -- a resource the chunk held before and holds no more (mined out): its part is emptied
    d.chunk_res = d.chunk_res or {}
    local ck = cx .. "," .. cy
    for name in pairs(d.chunk_res[ck] or {}) do
      if by[name] == nil then add_resource(d, name, cx, cy, 0, 0, 0, 0, silent) end
    end
    local names = nil
    for name in pairs(by) do names = names or {}; names[name] = true end
    d.chunk_res[ck] = names
  end
  local oke, enemies = pcall(function()
    return surface.find_entities_filtered{area = area, force = "enemy",
                                          type = {"unit-spawner", "turret"}}
  end)
  if oke then
    for _, e in pairs(enemies) do
      local u = e.valid and e.unit_number
      if u and not d.enemies_known[u] then
        d.enemies_known[u] = true
        if e.type == "unit-spawner" then d.spawners[u] = e end
        if not silent then
          d.pending_enemies[#d.pending_enemies + 1] = {
            name = e.name, type = e.type, position = {x = e.position.x, y = e.position.y}}
          d.enemy_tick = game.tick
        end
      end
    end
  end
end

---------------------------------------------------------------------------- reports

local function spawn_of(force, surface)
  local ok, sp = pcall(function() return force.get_spawn_position(surface) end)
  return (ok and sp) or {x = 0, y = 0}
end

local function dist(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end

local function report_resources(d, force, surface)
  local ready = {}
  for id in pairs(d.pending_patches) do
    local p = d.patches[id]
    if p == nil or p.reported then
      d.pending_patches[id] = nil
    elseif game.tick - p.tick >= watch.SETTLE_TICKS then
      ready[#ready + 1] = p
    end
  end
  if #ready == 0 then return end
  local spawn = spawn_of(force, surface)
  local list = {}
  for _, p in ipairs(ready) do
    p.reported = true
    d.pending_patches[p.id] = nil
    local centre = {x = p.sx / p.count, y = p.sy / p.count}
    list[#list + 1] = {resource = p.name, position = pos_of(centre), tiles = p.count,
                       amount = math.floor(p.amount), distance = r1(dist(centre, spawn))}
  end
  table.sort(list, function(a, b)
    if a.distance ~= b.distance then return a.distance < b.distance end
    return a.resource < b.resource
  end)
  local e = {event = "resources_charted", patches = {}}
  local more, by = 0, {}
  for i, p in ipairs(list) do
    if i <= watch.MAX_LISTED then
      e.patches[i] = p
    else
      more = more + 1
      by[p.resource] = (by[p.resource] or 0) + 1
    end
  end
  if more > 0 then e.more, e.more_by_resource = more, by end
  e.surface = surface.name
  events.push(e)
end

-- The force's building nearest `pos` (among what stands within growing radii) and its distance.
local function nearest_building(force, surface, pos)
  for _, radius in ipairs({64, 256, 1024, 4096}) do
    local ok, found = pcall(function()
      return surface.find_entities_filtered{position = pos, radius = radius, force = force,
                                            limit = 200}
    end)
    local best, bd = nil, nil
    if ok then
      for _, b in pairs(found) do
        if b.valid and b.type ~= "character" then
          local d2 = dist(b.position, pos)
          if bd == nil or d2 < bd then best, bd = b, d2 end
        end
      end
    end
    if best ~= nil then return best, bd end
  end
  return nil
end

local function report_enemies(d, force, surface)
  if #d.pending_enemies == 0 or game.tick - (d.enemy_tick or 0) < watch.SETTLE_TICKS then return end
  local list = d.pending_enemies
  d.pending_enemies = {}
  local spawn = spawn_of(force, surface)
  for _, x in ipairs(list) do x.d = dist(x.position, spawn) end
  table.sort(list, function(a, b) return a.d < b.d end)
  local spawners, worms = 0, 0
  for _, x in ipairs(list) do
    if x.type == "unit-spawner" then spawners = spawners + 1 else worms = worms + 1 end
  end
  local nearest, nd, nb = nil, nil, nil
  for i = 1, math.min(#list, watch.MAX_CANDIDATES) do
    local b, bd = nearest_building(force, surface, list[i].position)
    if bd ~= nil and (nd == nil or bd < nd) then nearest, nd, nb = list[i], bd, b end
  end
  local n
  if nearest ~= nil then
    n = {name = nearest.name, position = pos_of(nearest.position),
         distance_to_building = r1(nd), building = {name = nb.name, position = pos_of(nb.position)}}
  else  -- no building of the force yet: the one nearest the spawn
    n = {name = list[1].name, position = pos_of(list[1].position)}
  end
  events.push({event = "enemies_charted", surface = surface.name, count = #list, spawners = spawners, worms = worms,
               nearest = n})
end

---------------------------------------------------------------------------- pollution

local function polluted(surface, memo, cx, cy)
  local k = cx .. "," .. cy
  local v = memo[k]
  if v == nil then
    local ok, p = pcall(function()
      return surface.get_pollution({x = cx * C + C / 2, y = cy * C + C / 2})
    end)
    v = ok and type(p) == "number" and p > 0
    memo[k] = v
  end
  return v
end

-- Chunks between the cloud and chunk (cx, cy): 0 when it is on it, up to NEAR_CHUNKS, else nil.
local function band_of(surface, memo, cx, cy)
  for r = 0, watch.NEAR_CHUNKS do
    for dy = -r, r do
      local step = (dy == -r or dy == r) and 1 or 2 * r
      if step == 0 then step = 1 end
      local dx = -r
      while dx <= r do
        if polluted(surface, memo, cx + dx, cy + dy) then return r end
        dx = dx + step
      end
    end
  end
  return nil
end

local function start_pass(d, force, surface)
  local sight = honesty.sight(force, surface)
  d.touched = d.touched or {}
  for u, t in pairs(d.touched) do
    if d.spawners[u] == nil or game.tick - t > rating.ABSORB_TICKS then d.touched[u] = nil end
  end
  local list = {}
  for u, s in pairs(d.spawners) do
    if s.valid then
      if sight.position(s.position) then list[#list + 1] = s end
    else
      d.spawners[u] = nil
    end
  end
  if #list == 0 then
    d.band = {best = nil, touching = 0}
    return
  end
  d.pass = {list = list, i = 1, memo = {}, best = nil, touching = 0}
end

local function finish_pass(d)
  local p = d.pass
  d.pass = nil
  local prev = d.band
  d.band = {best = p.best and p.best.band, touching = p.touching}
  if p.best == nil then return end
  local closer = prev.best == nil or p.best.band < prev.best
  local more = p.best.band == 0 and p.touching > (prev.touching or 0)
  if not (closer or more) then return end
  local s = p.best.spawner
  events.push({event = "pollution_near_spawners", surface = d.home, distance_chunks = p.best.band,
               touching = p.touching,
               nearest = {name = s.name, position = pos_of(s.position), unit_number = s.unit_number}})
end

local function step_pass(d, force, surface)
  local p = d.pass
  local last = math.min(p.i + watch.PASS_PER_TICK - 1, #p.list)
  local spawn = nil
  for i = p.i, last do
    local s = p.list[i]
    if s.valid then
      local b = band_of(surface, p.memo, math.floor(s.position.x / C), math.floor(s.position.y / C))
      if b ~= nil then
        if b == 0 then
          p.touching = p.touching + 1
          d.touched = d.touched or {}
          d.touched[s.unit_number] = game.tick  -- rating.lua counts it as absorbing
        end
        if p.best == nil or b < p.best.band then
          p.best = {band = b, spawner = s}
        elseif b == p.best.band then
          spawn = spawn or spawn_of(force, surface)
          if dist(s.position, spawn) < dist(p.best.spawner.position, spawn) then
            p.best = {band = b, spawner = s}
          end
        end
      end
    end
  end
  p.i = last + 1
  if p.i > #p.list then finish_pass(d) end
end

---------------------------------------------------------------------------- on_tick

local function baseline_step(d, force, surface)
  local b = d.baseline
  if b == nil then
    local list = {}
    pcall(function()
      for c in surface.get_chunks() do list[#list + 1] = {c.x, c.y} end
    end)
    d.baseline = {list = list, i = 1}
    return
  end
  local sight = honesty.sight(force, surface)
  local last = math.min(b.i + watch.BASELINE_PER_TICK - 1, #b.list)
  for i = b.i, last do
    local c = b.list[i]
    -- (a planet landed on: what was charted there before the character came is news too)
    if sight.charted(c[1], c[2]) then enqueue(d, c[1], c[2], not d.away) end
  end
  b.i = last + 1
  if b.i > #b.list then b.done, b.list = true, nil end
end

-- events.push with the surface's name on every event (an event that has one keeps it).
local pushers = {}
local function surface_push(name)
  local f = pushers[name]
  if f == nil then
    f = function(e)
      if e.surface == nil then e.surface = name end
      events.push(e)
    end
    pushers[name] = f
  end
  return f
end

-- The checks of the force's other surfaces (landed planets, platforms): one surface per tick, in
-- turn, each with its own debounce state (d.by_surface[name]). They read only the force's
-- buildings there; what the chunk scan finds (ore, enemies) stays on the home surface.
local function other_surface_tick(d, force, home)
  local rows = surfaces.watched(force)
  local list = {}
  for _, r in ipairs(rows) do
    if r.surface ~= home then list[#list + 1] = r end
  end
  if #list == 0 then return end
  d.cursor = ((d.cursor or 0) % #list) + 1
  local r = list[d.cursor]
  d.by_surface = d.by_surface or {}
  local x = d.by_surface[r.name]
  if x == nil then
    x = {}
    d.by_surface[r.name] = x
  end
  local push = surface_push(r.name)
  x.supply = x.supply or supply.new_state()
  supply.tick(x.supply, force, r.surface, push)
  defences_check(x, force, r.surface, push)
  damaged_check(x, force, r.surface, push)
  trains_check(x, force, r.surface, push)
  contamination_tick(x, force, r.surface, push)
  construction_tick(x, force, r.surface, push)
  logistics_tick(x, force, r.surface, push)
  machines_tick(x, force, r.surface, push)
end
local other_surface = perf.wrap("tick_other_surfaces", other_surface_tick)

-- The chart scan of one surface (d: its state): the already charted chunks queued once
-- (baseline), a few queued chunks read per tick, news reported once settled.
local function scan_tick(d, force, surface)
  if d.baseline == nil or not d.baseline.done then baseline_step(d, force, surface) end
  -- queued chunks, a few per tick
  local n = 0
  while d.head <= d.tail and n < watch.SCAN_PER_TICK do
    local q = d.queue[d.head]
    d.queue[d.head] = nil
    d.head = d.head + 1
    d.queued[q[1] .. "," .. q[2]] = nil
    d.scanned[q[1] .. "," .. q[2]] = game.tick
    scan_chunk(d, surface, q[1], q[2], q[3])
    n = n + 1
  end
  if d.head > d.tail then d.queue, d.head, d.tail = {}, 1, 0 end
  if game.tick % 60 == 0 then
    if next(d.pending_patches) ~= nil then report_resources(d, force, surface) end
    if #d.pending_enemies > 0 then report_enemies(d, force, surface) end
  end
end

function watch.on_tick()
  local force, surface, character = context()
  if force == nil then return end
  local d = data()
  scan_tick(d, force, surface)
  local away = away_planet(character, surface)
  if away ~= nil then scan_tick(scan_state(d, away.name), force, away) end
  local t = game.tick
  local push = surface_push(surface.name)
  d.supply = d.supply or supply.new_state()
  supply.tick(d.supply, force, surface, push)
  defences_check(d, force, surface, push)
  damaged_check(d, force, surface, push)
  trains_check(d, force, surface, push)
  bases.check(d, force, surface, push)
  rating_check(d, force, surface, push)
  space_check(d, force, surface, push)
  contamination_tick(d, force, surface, push)
  construction_tick(d, force, surface, push)
  logistics_tick(d, force, surface, push)
  machines_tick(d, force, surface, push)
  other_surface(d, force, surface)
  if d.pass then
    step_pass(d, force, surface)
  elseif t % watch.POLLUTION_TICKS == 0 then
    if next(d.spawners) ~= nil then
      start_pass(d, force, surface)
    else
      d.band = {best = nil, touching = 0}
    end
  end
end

return watch
