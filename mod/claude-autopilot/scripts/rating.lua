-- The defence rating: how well each defended site of the force holds against the units the
-- enemy's evolution sends now and soon, the evolution's trend, and the charted nests that absorb
-- the force's pollution. The `enemies {defence = true}` read (ap_enemies) and three alerts
-- (watch.lua calls check): defence_outgunned, evolution_tier, nest_absorbing_pollution. Reads
-- only; it changes nothing (honesty.lua's audit list, R): the force's own turrets and walls, the
-- force's research bonuses, the evolution factor the map and stats show, prototypes (what the
-- tooltips show) and charted spawners (honesty.sight).
--
-- Sites: the force's turrets (ammo, fluid and electric; artillery is not rated) chained within
-- SITE_LINK tiles; walls and gates within WALL_LINK of a site's turret belong to it, `facing` the
-- ones on the side of the nearest charted nest. A site's `damaged` (damaged.summary): its turrets
-- and walls below full health, {count, worst = [{name, unit_number, position, health_pct}]}.
--
-- Units: the spawners' result_units (the charted spawners' prototypes; none charted: those the
-- surface's map settings place), each unit's weight interpolated at the evolution factor; the mix is the
-- mean of each spawner kind's shares, weighted by how many of it are charted. Max health,
-- resistances, speed, range and attack come from the unit prototypes, never from a list here.
--
-- Damage: a turret's per-shot damage is its ammo's (or its own, for fluid and electric turrets)
-- damage effects; a beam, stream or projectile's own damage and the stickers and fires it makes
-- come from data-final-fixes.lua's mod-data (the runtime API does not show them). Times the
-- turret's damage_modifier, (1 + the force's ammo damage bonus of the category), (1 + its turret
-- attack bonus), a fluid's damage_modifier; shots per second 60 / cooldown x (1 + the force's
-- shooting speed bonus). Each damage type is resisted as the game does: (amount - decrease) x
-- (1 - percent), at least 1 / (2 + decrease - amount) x (1 - percent). One target per shot (area
-- and burning ground are not counted: the rating errs low). A beam hits once per shot.
--
-- Verdict: the largest attack group of the current mix the site beats without losing a turret.
-- r = 1 / (mean seconds to kill one unit of the mix) is the site's kill rate; the units are under
-- fire for (turret range - their range) / speed before they reach it (k0 = r x that time); then
-- n of them chew through the buffer (the walls in front, at most BREACH_WALLS segments, and one
-- turret, each in effective hp against their damage types) while dying at rate r: the buffer
-- lasts while n^2 / (2 r) x c <= 1 (c: the share of the buffer the mix destroys per second per
-- unit). beats = k0 + sqrt(2 r / c). holds >= HOLD_GROUP, marginal >= MARGINAL_GROUP, else
-- outgunned. `in_30_min`: the same against the mix at the factor AHEAD_MINUTES from now at the
-- current trend.
--
-- Evolution trend: the factor sampled every SAMPLE_TICKS while a run runs (watch.lua) and at each
-- read, the last SAMPLES kept (a factor below the last sample, set by a script, starts them
-- again); per_hour over the samples of the last hour (at least
-- TREND_MIN_TICKS apart). `next`: the lowest factor above now at which a new unit starts to
-- spawn (a spawn point of weight 0 followed by one above 0), with eta_minutes at the trend.
--
-- Nests absorbing pollution: charted spawners in a polluted chunk, or one watch.lua's pollution
-- pass saw the cloud on (pollution_near_spawners' touching) within ABSORB_TICKS (a spawner
-- absorbs up to 20 a second, so a thin cloud's chunk often reads 0 between updates), with a
-- building of the force within the last NEST_RINGS radius (the earliest sign of attacks: what a
-- spawner absorbs, it sends back as attack groups), clustered into bases with their charted
-- worms and a threat score (bases.lua's).
--
-- Alerts, from a check every CHECK_TICKS spread over ticks (turrets found and clustered in one
-- tick, SITES_PER_TICK sites rated per tick, SPAWNERS_PER_TICK spawners looked at per tick):
--   defence_outgunned       a site outgunned now (stage 2), or by in_30_min (stage 1), for
--                           CONFIRM_CHECKS checks in a row: {count, sites = [{place, verdict,
--                           in_30_min?, beats, vs, reason, turrets, under_attack?, attacks_coming?}],
--                           evolution = {factor, per_hour?}}. Once per stage rise; again after
--                           REMIND_TICKS while outgunned, and once when an outgunned site is hit
--                           (under_attack: a turret or wall of it was hit within ATTACK_TICKS).
--                           Rearmed when the site beats REARM_GROUP again.
--                           attacks_coming: a nest absorbing pollution lies within NEST_TILES.
--   evolution_tier          a new unit starts to spawn within TIER_SOON_MINUTES (stage "soon") or
--                           just did (stage "changed"): {stage, at, units, factor, per_hour?,
--                           eta_minutes?}. Once per threshold and stage.
--   nest_absorbing_pollution charted spawners absorbing pollution (as above), for
--                           CONFIRM_CHECKS checks: {count, nests = [{place, spawners, worms,
--                           threat, distance, nearest_building}], more?}. When a
--                           spawner is new to it; again after REMIND_TICKS while any.

local honesty = require("scripts.honesty")
local bases = require("scripts.bases")
local defences = require("scripts.defences")
local events = require("scripts.events")
local damaged = require("scripts.damaged")

local rating = {}

rating.TURRET_TYPES = {"ammo-turret", "fluid-turret", "electric-turret"}
rating.WALL_TYPES = {"wall", "gate"}
rating.SITE_LINK = 24
rating.WALL_LINK = 12
rating.BREACH_WALLS = 6       -- wall segments a group breaks to get through, at most
rating.HOLD_GROUP = 20
rating.MARGINAL_GROUP = 8
rating.REARM_GROUP = 12
rating.MIN_SHARE = 0.01       -- units rarer than this in the mix are left out
rating.AHEAD_MINUTES = 30
rating.TIER_SOON_MINUTES = 20
rating.SAMPLE_TICKS = 3600
rating.SAMPLES = 61
rating.TREND_TICKS = 216000   -- the trend is measured over the last hour
rating.TREND_MIN_TICKS = 18000
rating.NEST_TILES = 224
rating.NEST_RINGS = {32, 64, 128, 224, 512, 1024}
rating.ABSORB_TICKS = 18000   -- a spawner watch saw the cloud on counts as absorbing this long
rating.MAX_SITES = 12
rating.MAX_NESTS = 6
rating.MAX_ALERT_SITES = 4
rating.CHECK_TICKS = 3600
rating.SITES_PER_TICK = 2
rating.SPAWNERS_PER_TICK = 10
rating.CONFIRM_CHECKS = 2
rating.REMIND_TICKS = 108000  -- 30 game minutes
rating.ATTACK_TICKS = 3600
rating.MAX_DEPTH = 3
rating.MOD_DATA = "autopilot-weapon-damage"

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function r3(v) return math.floor(v * 1000 + 0.5) / 1000 end
local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function dist(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end
local function list(v)
  if v == nil then return {} end
  if v.type ~= nil then return {v} end
  return v
end

---------------------------------------------------------------------------- damage (pure)

-- The game's resistance: one damage effect of `amount` against {decrease, percent} (or nil).
function rating.after_resist(amount, r)
  if r == nil then return amount end
  local dec, pct = r.decrease or 0, r.percent or 0
  local left
  if amount > dec then left = amount - dec else left = 1 / (2 + dec - amount) end
  return left * (1 - pct)
end

-- Adds `row` (a mod-data entry) and what it creates to dmg (per hit) and dot ({type =
-- {amount, interval}}).
local function add_named(row, times, named, dmg, dot, depth)
  if row == nil or depth > rating.MAX_DEPTH then return end
  for t, a in pairs(row.damage or {}) do dmg[t] = (dmg[t] or 0) + a * times end
  for t, a in pairs(row.per_tick or {}) do dot[t] = {amount = a, interval = row.interval or 1} end
  for _, c in ipairs(row.creates or {}) do add_named(named[c], 1, named, dmg, dot, depth + 1) end
end

-- A runtime trigger (an AmmoType's action): damage per hit {type = amount} and damage over time
-- {type = {amount, interval}}; `named` the mod-data rows by entity name.
function rating.trigger_damage(action, named)
  local dmg, dot = {}, {}
  named = named or {}
  for _, item in ipairs(list(action)) do
    local times = item.repeat_count or 1
    for _, d in ipairs(list(item.action_delivery)) do
      for _, eff in ipairs(list(d.target_effects)) do
        if eff.type == "damage" and eff.damage then
          local t = eff.damage.type
          if t ~= nil and type(t) ~= "string" then t = try(function() return t.name end) end
          t = t or "physical"
          dmg[t] = (dmg[t] or 0) + (eff.damage.amount or 0) * (eff.repeat_count or 1) * times
        elseif eff.type == "create-sticker" or eff.type == "create-fire" then
          add_named(named[eff.sticker or eff.entity_name], 1, named, dmg, dot, 1)
        end
      end
      local via = d.beam or d.stream or d.projectile
      if via ~= nil and type(via) ~= "string" then via = try(function() return via.name end) end
      if via then add_named(named[via], times, named, dmg, dot, 1) end
    end
  end
  return dmg, dot
end

-- A weapon: {per_s (shots), dmg, dot, mult, range} from attack parameters `ap`, the ammo type
-- `at` (the ammo item's, or ap.ammo_type) and the bonuses {damage, speed, turret, fluid}.
function rating.weapon(ap, at, named, bonus)
  bonus = bonus or {}
  local cd = (ap.cooldown or 60) * ((at and at.cooldown_modifier) or 1)
  local dmg, dot = rating.trigger_damage(at and at.action, named)
  return {per_s = 60 / math.max(cd, 1) * (1 + (bonus.speed or 0)), dmg = dmg, dot = dot,
          mult = (ap.damage_modifier or 1) * (1 + (bonus.damage or 0)) *
                 (1 + (bonus.turret or 0)) * (bonus.fluid or 1),
          range = (ap.range or 0) * ((at and at.range_modifier) or 1)}
end

-- Damage of one hit of `w` against resistances `res`, and the raw (unresisted) damage.
function rating.hit(w, res)
  local eff, raw = 0, 0
  for t, a in pairs(w.dmg) do
    eff = eff + rating.after_resist(a * w.mult, res and res[t])
    raw = raw + a * w.mult
  end
  return eff, raw
end

-- Damage per second of weapon `w` against a target with resistances `res`.
function rating.dps(w, res)
  local d = w.per_s * rating.hit(w, res)
  for t, x in pairs(w.dot) do
    d = d + rating.after_resist(x.amount * w.mult, res and res[t]) * 60 / math.max(x.interval, 1)
  end
  return d
end

-- The main damage type of a weapon (the biggest per hit), for the reason text.
local function main_type(w)
  local best, ba = nil, -1
  for t, a in pairs(w.dmg) do if a > ba then best, ba = t, a end end
  for t, x in pairs(w.dot) do if best == nil then best = t end end
  return best
end

---------------------------------------------------------------------------- units (pure)

-- A spawn definition's weight at factor `evo`: linear between points, the end weights beyond.
function rating.weight(points, evo)
  local n = #points
  if n == 0 then return 0 end
  local p1 = points[1]
  if evo <= (p1.evolution_factor or p1[1]) then return p1.weight or p1[2] end
  for i = 2, n do
    local a, b = points[i - 1], points[i]
    local ea, eb = a.evolution_factor or a[1], b.evolution_factor or b[1]
    local wa, wb = a.weight or a[2], b.weight or b[2]
    if evo <= eb then
      if eb <= ea then return wb end
      return wa + (wb - wa) * (evo - ea) / (eb - ea)
    end
  end
  local last = points[n]
  return last.weight or last[2]
end

-- The mix at `evo`: [{name, share}] (largest first, MIN_SHARE and up). `spawners`: [{units =
-- result_units, n = how many of that spawner}].
function rating.mix(spawners, evo)
  local total_n, shares = 0, {}
  for _, s in ipairs(spawners) do total_n = total_n + (s.n or 1) end
  for _, s in ipairs(spawners) do
    local ws, sum = {}, 0
    for _, u in ipairs(s.units or {}) do
      local w = math.max(0, rating.weight(u.spawn_points or {}, evo))
      ws[#ws + 1] = {u.unit, w}
      sum = sum + w
    end
    if sum > 0 then
      for _, x in ipairs(ws) do
        if x[2] > 0 then
          shares[x[1]] = (shares[x[1]] or 0) + x[2] / sum * (s.n or 1) / total_n
        end
      end
    end
  end
  local out = {}
  for name, sh in pairs(shares) do
    if sh >= rating.MIN_SHARE then out[#out + 1] = {name = name, share = sh} end
  end
  table.sort(out, function(a, b)
    if a.share ~= b.share then return a.share > b.share end
    return a.name < b.name
  end)
  local kept = 0
  for _, x in ipairs(out) do kept = kept + x.share end
  for _, x in ipairs(out) do x.share = kept > 0 and x.share / kept or 0 end
  return out
end

-- The factors at which a unit starts to spawn: [{at, units = [names]}], lowest first.
function rating.thresholds(spawners)
  local by = {}
  for _, s in ipairs(spawners) do
    for _, u in ipairs(s.units or {}) do
      local pts = u.spawn_points or {}
      for i = 2, #pts do
        local a, b = pts[i - 1], pts[i]
        if (a.weight or a[2]) <= 0 and (b.weight or b[2]) > 0 then
          local at = r3(a.evolution_factor or a[1])
          if at > 0 then
            by[at] = by[at] or {}
            by[at][u.unit] = true
          end
        end
      end
    end
  end
  local out = {}
  for at, names in pairs(by) do
    local ns = {}
    for n in pairs(names) do ns[#ns + 1] = n end
    table.sort(ns)
    out[#out + 1] = {at = at, units = ns}
  end
  table.sort(out, function(a, b) return a.at < b.at end)
  return out
end

function rating.next_tier(thresholds, evo)
  for _, t in ipairs(thresholds) do
    if t.at > evo then return t end
  end
  return nil
end

-- Evolution per hour from samples [{tick, f}] (oldest first) within TREND_TICKS of the last;
-- nil when they span less than TREND_MIN_TICKS.
function rating.trend(samples)
  local n = #samples
  if n < 2 then return nil end
  local last = samples[n]
  local first = nil
  for i = 1, n do
    if last.tick - samples[i].tick <= rating.TREND_TICKS then first = samples[i] break end
  end
  if first == nil or last.tick - first.tick < rating.TREND_MIN_TICKS then return nil end
  return (last.f - first.f) / (last.tick - first.tick) * 216000
end

-- Minutes until the factor reaches `at` at `per_hour`; nil when it does not rise.
function rating.eta_minutes(f, per_hour, at)
  if per_hour == nil or per_hour <= 0 or at <= f then return nil end
  return (at - f) / per_hour * 60
end

---------------------------------------------------------------------------- sites (pure)

-- Groups rows {position, ...} chained within `link` tiles: [[rows]] (a grid of link-sized cells:
-- each row is compared with the rows of its cell and the 8 around it).
function rating.cluster(rows, link)
  local parent = {}
  local function find(i)
    while parent[i] ~= i do
      parent[i] = parent[parent[i]]
      i = parent[i]
    end
    return i
  end
  local grid = {}
  for i, r in ipairs(rows) do
    parent[i] = i
    local cx, cy = math.floor(r.position.x / link), math.floor(r.position.y / link)
    for dx = -1, 1 do
      for dy = -1, 1 do
        for _, j in ipairs(grid[(cx + dx) .. "," .. (cy + dy)] or {}) do
          if dist(r.position, rows[j].position) <= link then
            local a, b = find(i), find(j)
            if a ~= b then parent[a] = b end
          end
        end
      end
    end
    local k = cx .. "," .. cy
    grid[k] = grid[k] or {}
    table.insert(grid[k], i)
  end
  local groups, order = {}, {}
  for i, r in ipairs(rows) do
    local root = find(i)
    if groups[root] == nil then
      groups[root] = {}
      order[#order + 1] = root
    end
    table.insert(groups[root], r)
  end
  local out = {}
  for _, root in ipairs(order) do out[#out + 1] = groups[root] end
  return out
end

-- The verdict of a site. `weapons`: [{w (rating.weapon), n, label}]; `units`: [{share, unit =
-- {name, hp, res, speed (tiles per second), range, w (its attack as a weapon)}}]; `buffer`:
-- [{hp, n, res}] (what a group must destroy before a turret falls).
-- {beats, verdict, vs, reason, worst = {unit, label, eff, raw, type}}
function rating.verdict(weapons, units, buffer)
  local T, A, c = 0, 0, 0
  local worst, wt = nil, -1
  for _, x in ipairs(units) do
    local u = x.unit
    local d, best, bd, range = 0, nil, -1, 0
    for _, s in ipairs(weapons) do
      local one = rating.dps(s.w, u.res) * s.n
      d = d + one
      if one > bd then best, bd, range = s, one, s.w.range end
    end
    local tk = d > 0 and u.hp / d or math.huge
    T = T + x.share * tk
    local speed = math.max(u.speed or 0, 0.01)
    A = A + x.share * math.max(0, range - (u.range or 0)) / speed
    -- the share of the buffer one unit destroys per second
    local raw_dps = u.w and u.w.per_s * select(2, rating.hit(u.w, nil)) or 0
    local eff_hp = 0
    for _, b in ipairs(buffer) do
      local e, raw = 0, 0
      if u.w then e, raw = rating.hit(u.w, b.res) end
      local f = (raw > 0 and e > 0) and raw / e or 1
      eff_hp = eff_hp + b.hp * (b.n or 1) * f
    end
    if eff_hp > 0 then c = c + x.share * raw_dps / eff_hp end
    local cost = x.share * tk
    if cost > wt then
      wt = cost
      local eff, raw = 0, 0
      if best then eff, raw = rating.hit(best.w, u.res) end
      worst = {unit = u, share = x.share, label = best and best.label, eff = eff, raw = raw,
               type = best and main_type(best.w), dps = d}
    end
  end
  local beats
  if T == math.huge or T <= 0 then
    beats = 0
  else
    local r = 1 / T
    beats = r * A + (c > 0 and math.sqrt(2 * r / c) or 1000)
  end
  beats = r1(math.min(beats, 1000))
  local verdict = beats >= rating.HOLD_GROUP and "holds" or
                  (beats >= rating.MARGINAL_GROUP and "marginal" or "outgunned")
  return {beats = beats, verdict = verdict, vs = worst and worst.unit.name, worst = worst}
end

-- The reason text of a verdict: what slows the kills most.
function rating.reason(v, better)
  local w = v.worst
  if w == nil then return "no enemy units known" end
  if (w.dps or 0) <= 0 then
    return "nothing here can shoot (no ammo, fluid or power)"
  end
  local res = w.type and w.unit.res and w.unit.res[w.type]
  local text = string.format("%s vs %s (%d%% of the mix)", w.label or "turrets", w.unit.name,
                             math.floor(w.share * 100 + 0.5))
  if res then
    text = text .. string.format(": %s resistance %s/%d%%, %s of %s damage per shot", w.type,
                                 r1(res.decrease or 0), math.floor((res.percent or 0) * 100 + 0.5),
                                 r1(w.eff), r1(w.raw))
  end
  text = text .. string.format("; beats groups of ~%s (holds at %d)", v.beats, rating.HOLD_GROUP)
  if v.verdict ~= "holds" then
    if better and #better > 0 then
      text = text .. "; stronger ammo you can make: " .. table.concat(better, ", ")
    elseif w.raw > 0 and w.eff < w.raw / 2 then
      text = text .. "; its resistance eats most of the damage: stronger ammo or turrets"
    else
      text = text .. "; more turrets or walls"
    end
  end
  return text
end

---------------------------------------------------------------------------- the game

local named_cache = nil
local function named()
  if named_cache == nil then
    named_cache = try(function() return prototypes.mod_data[rating.MOD_DATA].data end) or {}
  end
  return named_cache
end

local unit_cache = {}
-- {name, hp, res, speed, range, w} of a unit prototype.
function rating.unit_info(name)
  local hit = unit_cache[name]
  if hit then return hit end
  local p = prototypes.entity[name]
  if p == nil then return nil end
  local ap = try(function() return p.attack_parameters end) or {}
  local u = {name = name,
             hp = try(function() return p.get_max_health() end) or try(function() return p.max_health end) or 1,
             res = try(function() return p.resistances end) or {},
             speed = (try(function() return p.speed end) or 0.1) * 60,
             range = ap.range or 1,
             w = rating.weapon(ap, ap.ammo_type, named(), {})}
  unit_cache[name] = u
  return u
end

function rating.reset_cache()
  named_cache, unit_cache = nil, {}
end

-- The spawner kinds charted on the surface: [{name, units, n}]; none charted: the spawner
-- prototypes the surface's map settings place (their autoplace control is one of its).
local function spawner_kinds(list, surface)
  local by, out = {}, {}
  for _, s in ipairs(list) do
    by[s.name] = (by[s.name] or 0) + 1
  end
  if next(by) == nil then
    local controls = try(function() return surface.map_gen_settings.autoplace_controls end) or {}
    local all = try(function()
      return prototypes.get_entity_filtered({{filter = "type", type = "unit-spawner"}})
    end) or {}
    for name, p in pairs(all) do
      local ctl = try(function() return p.autoplace_specification.control end)
      if ctl and controls[ctl] then by[name] = 1 end
    end
  end
  for name, n in pairs(by) do
    local units = try(function() return prototypes.entity[name].result_units end) or {}
    out[#out + 1] = {name = name, units = units, n = n}
  end
  table.sort(out, function(a, b) return a.name < b.name end)
  return out
end

local function unit_mix(kinds, evo)
  local out = {}
  for _, x in ipairs(rating.mix(kinds, evo)) do
    local u = rating.unit_info(x.name)
    if u then out[#out + 1] = {share = x.share, unit = u} end
  end
  return out
end

-- Evolution samples (storage.rating.samples): one now if the last is SAMPLE_TICKS old.
function rating.sample(surface)
  storage.rating = storage.rating or {}
  local st = storage.rating
  st.samples = st.samples or {}
  local s = st.samples
  local f = bases.evolution(surface)
  local last = s[#s]
  if last ~= nil and (f < last.f or game.tick < last.tick) then  -- set by a script, another map
    st.samples = {}
    s, last = st.samples, nil
  end
  if last ~= nil and game.tick - last.tick < rating.SAMPLE_TICKS then return end
  s[#s + 1] = {tick = game.tick, f = f}
  while #s > rating.SAMPLES do table.remove(s, 1) end
end

local function evolution(surface, kinds)
  rating.sample(surface)
  local f = bases.evolution(surface)
  local per_hour = rating.trend((storage.rating or {}).samples or {})
  local ahead = per_hour and math.min(1, f + per_hour * rating.AHEAD_MINUTES / 60) or f
  local th = rating.thresholds(kinds)
  local nxt = rating.next_tier(th, f)
  local ev = {factor = r3(f), per_hour = per_hour and r3(per_hour) or nil, units_pct = {}}
  for _, x in ipairs(rating.mix(kinds, f)) do
    ev.units_pct[x.name] = math.floor(x.share * 100 + 0.5)
  end
  if nxt then
    local eta = rating.eta_minutes(f, per_hour, nxt.at)
    ev.next = {at = nxt.at, units = nxt.units, eta_minutes = eta and math.floor(eta + 0.5) or nil}
  end
  return ev, f, ahead, th, per_hour
end

local function bonus_of(force, category, turret)
  return {damage = try(function() return force.get_ammo_damage_modifier(category) end) or 0,
          speed = try(function() return force.get_gun_speed_modifier(category) end) or 0,
          turret = turret and (try(function() return force.get_turret_attack_modifier(turret) end) or 0) or 0}
end

local function category_of(ammo_proto)
  local c = try(function() return ammo_proto.ammo_category end)
  if c ~= nil and type(c) ~= "string" then c = try(function() return c.name end) end
  return c
end

-- What a turret fires: {key, label, w} or {key, label, w = nil, why} when it cannot shoot.
local function weapon_of(e, force, fallback_ammo)
  local p = e.prototype
  local ap = try(function() return p.attack_parameters end) or {}
  if e.type == "ammo-turret" then
    local inv = try(function() return e.get_inventory(defines.inventory.turret_ammo) end)
    local best, bc = nil, 0
    for _, s in pairs(inv and inv.get_contents() or {}) do
      if s.count > bc then best, bc = s.name, s.count end
    end
    local name = best or fallback_ammo
    local item = name and prototypes.item[name]
    if item == nil then return {key = e.name .. "|", label = e.name, why = "no ammo"} end
    local at = try(function() return item.get_ammo_type("turret") end) or
               try(function() return item.get_ammo_type() end)
    local cat = category_of(item)
    return {key = e.name .. "|" .. name, label = e.name .. " with " .. name, ammo = name,
            loaded = best ~= nil, category = cat,
            w = rating.weapon(ap, at, named(), bonus_of(force, cat, e.name))}
  elseif e.type == "fluid-turret" then
    local fb = try(function() return e.fluidbox end)
    local f = fb and fb[1]
    local fmod = nil
    for _, x in pairs(ap.fluids or {}) do
      if f and (x.type == f.name or (type(x.type) == "table" and x.type.name == f.name)) then
        fmod = x.damage_modifier or 1
      end
    end
    if f == nil or (f.amount or 0) <= 0 or fmod == nil then
      return {key = e.name .. "|", label = e.name, why = "no fluid"}
    end
    local cat = (ap.ammo_categories or {})[1]
    local b = bonus_of(force, cat, e.name)
    b.fluid = fmod
    return {key = e.name .. "|" .. f.name, label = e.name .. " with " .. f.name, fluid = f.name,
            category = cat, w = rating.weapon(ap, ap.ammo_type, named(), b)}
  else
    local net = try(function() return e.electric_network_id end)
    local energy = try(function() return e.energy end) or 0
    if net == nil and energy <= 0 then
      return {key = e.name .. "|", label = e.name, why = "no power"}
    end
    local cat = (ap.ammo_categories or {})[1]
    return {key = e.name .. "|power", label = e.name, category = cat,
            w = rating.weapon(ap, ap.ammo_type, named(), bonus_of(force, cat, e.name))}
  end
end

-- Ammo of the same category the force can make whose hit beats `eff` against `unit`.
local function better_ammo(force, category, turret_ap, unit, eff, turret)
  local out = {}
  if category == nil then return out end
  for _, iname in ipairs(defences.ammo_items(prototypes.entity[turret]) or {}) do
    local item = prototypes.item[iname]
    if item and category_of(item) == category then
      local craftable = try(function()
        local r = force.recipes[iname]
        return r ~= nil and r.enabled
      end)
      if craftable then
        local at = try(function() return item.get_ammo_type("turret") end)
        local w = rating.weapon(turret_ap, at, named(), bonus_of(force, category, turret))
        local e = rating.hit(w, unit.res)
        if e > eff * 1.2 then out[#out + 1] = string.format("%s (%s per shot)", iname, r1(e)) end
      end
    end
  end
  return out
end

local function turret_rows(force, surface)
  local list = surface.find_entities_filtered{force = force, type = rating.TURRET_TYPES}
  local rows = {}
  for _, e in ipairs(list) do
    if e.valid then rows[#rows + 1] = {e = e, position = e.position} end
  end
  return rows
end

local function bbox_of(members)
  local x1, y1, x2, y2 = math.huge, math.huge, -math.huge, -math.huge
  for _, m in ipairs(members) do
    local p = m.position
    x1, y1, x2, y2 = math.min(x1, p.x), math.min(y1, p.y), math.max(x2, p.x), math.max(y2, p.y)
  end
  return x1, y1, x2, y2
end

-- Rates one site (members: turret rows) against the mixes now and ahead. `nests`: the charted
-- nests' places, for the walls in front and attacks_coming.
local function rate_site(force, surface, members, mix_now, mix_ahead, nests, tick)
  local x1, y1, x2, y2 = bbox_of(members)
  local centre = {x = (x1 + x2) / 2, y = (y1 + y2) / 2}
  local radius = 0
  for _, m in ipairs(members) do radius = math.max(radius, dist(centre, m.position)) end
  -- the site's most common loaded ammo, for its empty ammo turrets
  local ammo_n, fallback, fn = {}, nil, 0
  for _, m in ipairs(members) do
    local e = m.e
    if e.valid and e.type == "ammo-turret" then
      local inv = try(function() return e.get_inventory(defines.inventory.turret_ammo) end)
      for _, s in pairs(inv and inv.get_contents() or {}) do
        ammo_n[s.name] = (ammo_n[s.name] or 0) + 1
        if ammo_n[s.name] > fn then fallback, fn = s.name, ammo_n[s.name] end
      end
    end
  end
  local by, order, turrets, empty, idle = {}, {}, {}, 0, 0
  local fills, filln = 0, 0
  local units, max_hp, max_res = {}, 0, nil
  local under_attack = false
  for _, m in ipairs(members) do
    local e = m.e
    if e.valid then
      turrets[e.name] = (turrets[e.name] or 0) + 1
      units[#units + 1] = e.unit_number
      local hp = try(function() return e.prototype.get_max_health() end) or 0
      if hp > max_hp then max_hp, max_res = hp, try(function() return e.prototype.resistances end) end
      local last = events.last_hit(e.unit_number)
      if last and tick - last <= rating.ATTACK_TICKS then under_attack = true end
      local wp = weapon_of(e, force, fallback)
      if wp.w == nil then
        idle = idle + 1
      else
        if wp.loaded == false then empty = empty + 1 end
        local g = by[wp.key]
        if g == nil then
          g = {w = wp.w, n = 0, label = wp.label, ammo = wp.ammo, fluid = wp.fluid,
               category = wp.category, turret = e.name, ap = e.prototype.attack_parameters}
          by[wp.key] = g
          order[#order + 1] = g
        end
        g.n = g.n + 1
      end
      local s = defences.supply_of(e)
      if s and s.full and s.full > 0 then
        fills = fills + (s.no_network and 0 or math.min(1, s.have / s.full))
        filln = filln + 1
      end
    end
  end
  -- the nearest nest, the walls (those on its side face it)
  local near, nd = nil, math.huge
  for _, n in ipairs(nests or {}) do
    local d = dist(centre, n.place)
    if d < nd then near, nd = n, d end
  end
  local L = rating.WALL_LINK
  local walls = try(function()
    return surface.find_entities_filtered{force = force, type = rating.WALL_TYPES,
                                          area = {{x1 - L, y1 - L}, {x2 + L, y2 + L}}}
  end) or {}
  local wall_total, facing, wall_hp, wall_res = 0, 0, 0, nil
  for _, w in ipairs(walls) do
    if w.valid then
      wall_total = wall_total + 1
      if wall_hp == 0 then
        wall_hp = try(function() return w.prototype.get_max_health() end) or 0
        wall_res = try(function() return w.prototype.resistances end)
      end
      if near then
        local ax, ay = near.place.x - centre.x, near.place.y - centre.y
        local bx, by_ = w.position.x - centre.x, w.position.y - centre.y
        if ax * bx + ay * by_ > 0 then facing = facing + 1 end
      end
      local last = events.last_hit(w.unit_number)
      if last and tick - last <= rating.ATTACK_TICKS then under_attack = true end
    end
  end
  if near == nil then facing = math.floor(wall_total / 4) end
  local hurt = {}   -- damaged.lua: the site's turrets and walls below full health
  for _, m in ipairs(members) do hurt[#hurt + 1] = m.e end
  for _, w in ipairs(walls) do hurt[#hurt + 1] = w end
  local buffer = {{hp = max_hp, n = 1, res = max_res}}
  local front = math.min(facing, rating.BREACH_WALLS)
  if front > 0 then buffer[#buffer + 1] = {hp = wall_hp, n = front, res = wall_res} end
  local now = rating.verdict(order, mix_now, buffer)
  local main = order[1]
  for _, g in ipairs(order) do if g.n > main.n then main = g end end
  local better = nil
  if now.verdict ~= "holds" and main and main.ammo and now.worst then
    better = better_ammo(force, main.category, main.ap, now.worst.unit, now.worst.eff, main.turret)
  end
  local weapons = {}
  for _, g in ipairs(order) do
    weapons[#weapons + 1] = {turret = g.turret, ammo = g.ammo, fluid = g.fluid, n = g.n}
  end
  local site = {place = {x = r1(centre.x), y = r1(centre.y)}, radius = r1(radius),
                turrets = turrets, weapons = weapons, empty = empty > 0 and empty or nil,
                idle = idle > 0 and idle or nil,
                fill_pct = filln > 0 and math.floor(fills / filln * 100 + 0.5) or nil,
                walls = {total = wall_total, facing = near and facing or nil},
                beats = now.beats, verdict = now.verdict, vs = now.vs,
                reason = rating.reason(now, better),
                under_attack = under_attack or nil, units = units,
                damaged = damaged.summary(hurt)}
  if near then
    site.nearest_nest = {place = near.place, distance = r1(nd)}
    if near.absorbing and nd <= rating.NEST_TILES then site.attacks_coming = true end
  end
  if mix_ahead then
    local later = rating.verdict(order, mix_ahead, buffer)
    if later.verdict ~= now.verdict or later.vs ~= now.vs then
      site.in_30_min = {verdict = later.verdict, beats = later.beats, vs = later.vs}
    end
  end
  return site
end

-- The force's building nearest `pos` within the last NEST_RINGS radius (growing rings), or nil.
local NOT_BUILDINGS = {character = true, ["character-corpse"] = true, ["entity-ghost"] = true,
                       corpse = true, ["item-entity"] = true, ["tile-ghost"] = true}
local function nearest_building(force, surface, pos)
  for _, radius in ipairs(rating.NEST_RINGS) do
    local found = try(function()
      return surface.find_entities_filtered{position = pos, radius = radius, force = force,
                                            limit = 50}
    end)
    local best, bd = nil, math.huge
    for _, b in ipairs(found or {}) do
      if b.valid and not NOT_BUILDINGS[b.type] then
        local d = dist(b.position, pos)
        if d < bd then best, bd = b, d end
      end
    end
    if best then return best, bd end
  end
  return nil
end

-- True when watch.lua's pollution pass saw the cloud on spawner `s` within ABSORB_TICKS.
local function touched(surface, s)
  local d = storage.watch
  local t = d and d.home == surface.name and d.touched and d.touched[s.unit_number]
  return t ~= nil and t ~= false and game.tick - t <= rating.ABSORB_TICKS
end

-- One charted spawner: its row for the nests (absorbing, a building found), or nil when not.
local function spawner_row(force, surface, s)
  local pol = try(function() return surface.get_pollution(s.position) end)
  if type(pol) ~= "number" or (pol <= 0 and not touched(surface, s)) then return nil end
  local b, bd = nearest_building(force, surface, s.position)
  if b == nil then return nil end
  return {unit_number = s.unit_number, name = s.name, kind = "spawner",
          position = {x = s.position.x, y = s.position.y}, pollution = pol,
          building = {name = b.name, position = {x = r1(b.position.x), y = r1(b.position.y)},
                      distance = r1(bd)}}
end

-- Clusters absorbing spawner rows into nests, with their charted worms and threat.
local function shape_nests(force, surface, rows, evo)
  local sight = honesty.sight(force, surface)
  local out = {}
  for _, c in ipairs(bases.cluster(rows)) do
    local sx, sy, best, units = 0, 0, nil, {}
    for _, m in ipairs(c.members) do
      sx, sy = sx + m.position.x, sy + m.position.y
      if best == nil or m.building.distance < best.distance then best = m.building end
      units[#units + 1] = m.unit_number
    end
    local n = #c.members
    local place = {x = sx / n, y = sy / n}
    local worms, score = 0, n * (1 + 4 * evo)
    local found = try(function()
      return surface.find_entities_filtered{position = place, radius = bases.WORM_JOIN_TILES,
                                            force = "enemy", type = "turret"}
    end)
    for _, w in ipairs(found or {}) do
      if w.valid and sight.position(w.position) then
        worms = worms + 1
        score = score + bases.worm_weight(w.name)
      end
    end
    out[#out + 1] = {place = {x = r1(place.x), y = r1(place.y)}, spawners = n, worms = worms,
                     threat = {score = r1(score),
                               level = score < 8 and "low" or (score < 25 and "medium" or "high")},
                     distance = best.distance,
                     nearest_building = {name = best.name, position = best.position},
                     units = units, absorbing = true}
  end
  table.sort(out, function(a, b) return a.distance < b.distance end)
  return out
end

-- The nests absorbing pollution among `spawners` (charted): spawner_row's; clustered, nearest
-- first.
function rating.absorbing(force, surface, spawners, evo)
  local rows = {}
  for _, s in ipairs(spawners) do
    if s.valid then
      local r = spawner_row(force, surface, s)
      if r then rows[#rows + 1] = r end
    end
  end
  return shape_nests(force, surface, rows, evo)
end

-- The charted spawners of the surface: watch's known list when it has one, else a search.
local function charted_spawners(force, surface, known)
  local sight = honesty.sight(force, surface)
  local out = {}
  if known ~= nil then
    for _, s in pairs(known) do
      if s.valid and s.surface.index == surface.index and sight.position(s.position) then
        out[#out + 1] = s
      end
    end
  else
    for _, s in ipairs(surface.find_entities_filtered{force = "enemy", type = "unit-spawner"}) do
      if s.valid and sight.position(s.position) then out[#out + 1] = s end
    end
  end
  table.sort(out, function(a, b) return (a.unit_number or 0) < (b.unit_number or 0) end)
  return out
end

local function known_spawners(surface)
  local d = storage.watch
  if d == nil or d.home ~= surface.name or d.spawners == nil then return nil end
  return d.spawners
end

local function bonuses(force, sites_weapons)
  local cats = {}
  for _, g in ipairs(sites_weapons) do
    if g.category then cats[g.category] = true end
  end
  local out = {}
  for c in pairs(cats) do
    local b = bonus_of(force, c)
    out[c] = {damage = r3(b.damage), speed = r3(b.speed)}
  end
  return out
end

-- The read: ap_enemies {defence = true}.
function rating.read(force, surface)
  local spawners = charted_spawners(force, surface, known_spawners(surface))
  local kinds = spawner_kinds(spawners, surface)
  local ev, f, ahead, _, per_hour = evolution(surface, kinds)
  local mix_now = unit_mix(kinds, f)
  local mix_ahead = (per_hour and ahead > f) and unit_mix(kinds, ahead) or nil
  local nests = rating.absorbing(force, surface, spawners, f)
  local places = {}
  for _, n in ipairs(nests) do places[#places + 1] = n end
  for _, s in ipairs(spawners) do places[#places + 1] = {place = s.position} end
  local sites, cats = {}, {}
  local tick = game.tick
  for _, members in ipairs(rating.cluster(turret_rows(force, surface), rating.SITE_LINK)) do
    local site = rate_site(force, surface, members, mix_now, mix_ahead, places, tick)
    site.units = nil
    sites[#sites + 1] = site
    for _, w in ipairs(site.weapons) do
      if w.ammo then cats[#cats + 1] = {category = category_of(prototypes.item[w.ammo])} end
      local ap = try(function() return prototypes.entity[w.turret].attack_parameters end)
      if not w.ammo and ap and ap.ammo_categories then cats[#cats + 1] = {category = ap.ammo_categories[1]} end
    end
  end
  local rank = {outgunned = 0, marginal = 1, holds = 2}
  table.sort(sites, function(a, b)
    if rank[a.verdict] ~= rank[b.verdict] then return rank[a.verdict] < rank[b.verdict] end
    return a.beats < b.beats
  end)
  local out = {evolution = ev, bonuses = bonuses(force, cats), spawners_charted = #spawners,
               sites = {}, sites_total = #sites,
               outgunned = 0, marginal = 0, nests_absorbing = {}}
  for _, s in ipairs(sites) do
    if s.verdict == "outgunned" then out.outgunned = out.outgunned + 1 end
    if s.verdict == "marginal" then out.marginal = out.marginal + 1 end
  end
  for i = 1, math.min(#sites, rating.MAX_SITES) do out.sites[i] = sites[i] end
  for i = 1, math.min(#nests, rating.MAX_NESTS) do
    local n = nests[i]
    out.nests_absorbing[i] = {place = n.place, spawners = n.spawners, worms = n.worms,
                              threat = n.threat, distance = n.distance,
                              nearest_building = n.nearest_building}
  end
  if #nests > rating.MAX_NESTS then out.nests_more = #nests - rating.MAX_NESTS end
  if #mix_now == 0 then out.note = "no spawner prototype sends units: nothing to rate against" end
  return out
end

---------------------------------------------------------------------------- the alerts (pure)

local function site_brief(s)
  return {place = s.place, verdict = s.verdict, in_30_min = s.in_30_min, beats = s.beats,
          vs = s.vs, reason = s.reason, turrets = s.turrets, under_attack = s.under_attack,
          attacks_coming = s.attacks_coming}
end

-- One check's alerts. `st`: the alert state (kept in watch's storage); `snap`: {factor, per_hour,
-- thresholds, sites = [rate_site rows with units], nests = [shape_nests rows]}.
function rating.alerts(st, snap, tick, push)
  st.sites = st.sites or {}
  st.nests = st.nests or {}
  st.tiers = st.tiers or {}
  -- defence_outgunned
  local fire, seen = {}, {}
  for _, s in ipairs(snap.sites or {}) do
    local key = math.huge
    for _, u in ipairs(s.units or {}) do key = math.min(key, u) end
    if key ~= math.huge then
      seen[key] = true
      local x = st.sites[key]
      if x == nil then x = {checks = 0, stage = 0}; st.sites[key] = x end
      local stage = s.verdict == "outgunned" and 2 or
                    ((s.in_30_min and s.in_30_min.verdict == "outgunned") and 1 or 0)
      if stage > 0 then
        x.checks = x.checks + 1
      else
        x.checks = 0
        if s.beats >= rating.REARM_GROUP then x.stage, x.attack = 0, nil end
      end
      if not s.under_attack then x.attack = nil end
      if stage > 0 and x.checks >= rating.CONFIRM_CHECKS then
        local rise = stage > x.stage
        local remind = stage == 2 and x.tick ~= nil and tick - x.tick >= rating.REMIND_TICKS
        local hit = stage == 2 and s.under_attack and not x.attack
        if rise or remind or hit then
          x.stage, x.tick = math.max(stage, x.stage), tick
          if s.under_attack then x.attack = true end
          fire[#fire + 1] = s
        end
      end
    end
  end
  for key in pairs(st.sites) do
    if not seen[key] then st.sites[key] = nil end
  end
  if #fire > 0 then
    table.sort(fire, function(a, b) return a.beats < b.beats end)
    local ev = {event = "defence_outgunned", count = #fire, sites = {},
                evolution = {factor = snap.factor, per_hour = snap.per_hour}}
    for i = 1, math.min(#fire, rating.MAX_ALERT_SITES) do ev.sites[i] = site_brief(fire[i]) end
    if #fire > #ev.sites then ev.more = #fire - #ev.sites end
    push(ev)
  end
  -- evolution_tier
  local f = snap.factor
  for _, t in ipairs(snap.thresholds or {}) do
    local k = tostring(t.at)
    local x = st.tiers[k] or {}
    st.tiers[k] = x
    if st.last_f ~= nil and st.last_f < t.at and f >= t.at and not x.changed then
      x.changed, x.soon = true, true
      push({event = "evolution_tier", stage = "changed", at = t.at, units = t.units,
            factor = f, per_hour = snap.per_hour})
    elseif f < t.at and not x.soon then
      local eta = rating.eta_minutes(f, snap.per_hour, t.at)
      if eta and eta <= rating.TIER_SOON_MINUTES then
        x.soon = true
        push({event = "evolution_tier", stage = "soon", at = t.at, units = t.units, factor = f,
              per_hour = snap.per_hour, eta_minutes = math.floor(eta + 0.5)})
      end
    end
  end
  st.last_f = f
  -- nest_absorbing_pollution
  local now, fresh, confirmed = {}, false, {}
  for _, n in ipairs(snap.nests or {}) do
    local ok = false
    for _, u in ipairs(n.units or {}) do
      now[u] = true
      local x = st.nests[u]
      if x == nil then x = {checks = 0}; st.nests[u] = x end
      x.checks = x.checks + 1
      if x.checks >= rating.CONFIRM_CHECKS then
        ok = true
        if not x.reported then fresh = true end
      end
    end
    if ok then confirmed[#confirmed + 1] = n end
  end
  for u in pairs(st.nests) do
    if not now[u] then st.nests[u] = nil end
  end
  if #confirmed == 0 then
    st.nest_tick = nil
  else
    local remind = st.nest_tick ~= nil and tick - st.nest_tick >= rating.REMIND_TICKS
    if fresh or remind then
      st.nest_tick = tick
      local ev = {event = "nest_absorbing_pollution", count = 0, nests = {}}
      for i, n in ipairs(confirmed) do
        for _, u in ipairs(n.units) do
          local x = st.nests[u]
          if x and x.checks >= rating.CONFIRM_CHECKS then x.reported = true end
        end
        ev.count = ev.count + n.spawners
        if i <= rating.MAX_NESTS then
          ev.nests[i] = {place = n.place, spawners = n.spawners, worms = n.worms,
                         threat = n.threat, distance = n.distance,
                         nearest_building = n.nearest_building}
        end
      end
      if #confirmed > #ev.nests then ev.more = #confirmed - #ev.nests end
      push(ev)
    end
  end
end

---------------------------------------------------------------------------- the check

-- One step per tick; `d` is watch's storage table (d.rating is ours). Every CHECK_TICKS: the
-- evolution sample, the turrets found and clustered (one tick), the spawners looked at
-- (SPAWNERS_PER_TICK a tick), then the sites rated (SITES_PER_TICK a tick), then the alerts.
function rating.check(d, force, surface, push)
  local tick = game.tick
  local st = d.rating
  if st == nil then
    st = {last = tick - rating.CHECK_TICKS + 60, alerts = {}}
    d.rating = st
  end
  local p = st.pass
  if p == nil then
    if tick - st.last < rating.CHECK_TICKS then return end
    st.last = tick
    local spawners = charted_spawners(force, surface, d.spawners)
    local kinds = spawner_kinds(spawners, surface)
    local _, f, ahead, th, per_hour = evolution(surface, kinds)
    local mix_now = unit_mix(kinds, f)
    if #mix_now == 0 then return end
    st.pass = {f = f, per_hour = per_hour, th = th, mix_now = mix_now,
               mix_ahead = (per_hour and ahead > f) and unit_mix(kinds, ahead) or nil,
               spawners = spawners, si = 1, rows = {},
               clusters = rating.cluster(turret_rows(force, surface), rating.SITE_LINK),
               ci = 1, sites = {}}
    return
  end
  if p.si <= #p.spawners then
    local last = math.min(p.si + rating.SPAWNERS_PER_TICK - 1, #p.spawners)
    for i = p.si, last do
      local s = p.spawners[i]
      if s.valid then
        local r = spawner_row(force, surface, s)
        if r then p.rows[#p.rows + 1] = r end
      end
    end
    p.si = last + 1
    if p.si > #p.spawners then
      p.nests = shape_nests(force, surface, p.rows, p.f)
      p.places = {}
      for _, n in ipairs(p.nests) do p.places[#p.places + 1] = n end
      for _, s in ipairs(p.spawners) do
        if s.valid then p.places[#p.places + 1] = {place = s.position} end
      end
    end
    return
  end
  p.nests = p.nests or {}
  p.places = p.places or {}
  local last = math.min(p.ci + rating.SITES_PER_TICK - 1, #p.clusters)
  for i = p.ci, last do
    local members = {}
    for _, m in ipairs(p.clusters[i]) do
      if m.e.valid then members[#members + 1] = m end
    end
    if #members > 0 then
      p.sites[#p.sites + 1] = rate_site(force, surface, members, p.mix_now, p.mix_ahead,
                                        p.places, tick)
    end
  end
  p.ci = last + 1
  if p.ci <= #p.clusters then return end
  st.pass = nil
  rating.alerts(st.alerts, {factor = r3(p.f), per_hour = p.per_hour and r3(p.per_hour) or nil,
                            thresholds = p.th, sites = p.sites, nests = p.nests}, tick, push)
end

return rating
