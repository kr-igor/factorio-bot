-- The character's gun, as a player holds the shoot key (honesty.lua audit item 25): shared by the
-- shoot and attack_base actions (actions/combat.lua) and the automatic self-defence (runner.lua
-- calls combat.defend during every other command and between commands).
--
-- Firing is `character.shooting_state = {state = shooting_enemies, position}` (the shoot-enemy
-- key aimed at the target) written every tick the character should fire, and
-- `selected_gun_index` to the gun that has ammo it takes.
-- The game does the rest: range, reloading from the ammo slot, ammo use, damage. Targets are only
-- the enemy force's entities the character can see (honesty.sight or within bases.SIGHT_TILES).
--
-- Self-defence: an enemy's hit on the character (note_hit, from runner.on_damaged), or a visible
-- enemy unit (biter, spitter) within the gun's range (looked for every RETARGET_TICKS), opens a
-- DEFEND_TICKS window; while it is open the character fires at the target choose() picks,
-- re-chosen every RETARGET_TICKS: the units in range first (the ones that chase and bite: the
-- attacker if it is one, else the nearest), worms and turrets in range only when no unit is;
-- never a spawner. It never walks: a walk, a craft, a wait goes on as it was (a walk does not end
-- stuck while the gun fires: walk.lua asks fighting()). A live run's character with a pistol
-- fired 9 rounds in a 1213-tick chase and died: the nearest enemy within range + 2 was a worm
-- just out of range, so no target was chosen and the biters in range were never shot. The tally (kills, ammo_used) goes into the command's report as `defended`;
-- between commands, into a `defended` game event when the fight is over.

local honesty = require("scripts.honesty")
local bases = require("scripts.bases")
local equipment = require("scripts.equipment")
local weapons = require("scripts.weapons")

local combat = {}

combat.DEFEND_TICKS = 300
combat.RETARGET_TICKS = 10
combat.MIN_HEALTH_FRAC = 0.35     -- below this, an enemy hit interrupts a command as before
combat.DEFAULT_RANGE = 18
combat.RANGE_MARGIN = 1
combat.ENEMY_TYPES = {"unit", "turret", "spider-unit", "unit-spawner", "segmented-unit"}
combat.MOBILE_TYPES = {"unit", "spider-unit", "segmented-unit"}
combat.FIXED_TYPES = {"turret", "ammo-turret", "electric-turret", "fluid-turret"}

local push = nil
function combat.set_push(fn) push = fn end

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function dist(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

local function data()
  local d = storage.combat
  if d == nil then
    d = {tally = {kills = 0, ammo_used = 0, damage_taken = 0}}
    storage.combat = d
  end
  return d
end

function combat.reset() storage.combat = nil end

---------------------------------------------------------------------------- the gun

local function magazine_size(name)
  local n = try(function() return prototypes.item[name].magazine_size end)
  if type(n) == "number" and n > 0 then return n end
  return 1
end

-- Rounds in an ammo slot stack: the full magazines plus what the loaded one still holds.
local function rounds(stack)
  local mag = magazine_size(stack.name)
  local loaded = try(function() return stack.ammo end)
  if type(loaded) ~= "number" or mag == 1 then return stack.count * mag end
  return (stack.count - 1) * mag + loaded
end

-- Rounds the character holds in all its ammo slots.
function combat.ammo_total(c)
  local inv = equipment.inventory(c, "ammo")
  if inv == nil then return 0 end
  local n = 0
  for i = 1, equipment.SLOTS do
    local s = equipment.stack_at(inv, i)
    if s then n = n + rounds(s) end
  end
  return n
end

local function gun_range(gun)
  local ap = try(function() return prototypes.item[gun].attack_parameters end)
  local r = ap and try(function() return ap.range end)
  if type(r) == "number" and r > 0 then return r end
  return combat.DEFAULT_RANGE
end

-- A gun slot's damage per second (weapons.handheld_dps), cached by gun, ammo and force for
-- DPS_CACHE_TICKS (research bonuses change it).
local dps_cache, dps_tick = {}, -math.huge
combat.DPS_CACHE_TICKS = 600
local function slot_dps(c, gun, ammo)
  local tick = game.tick
  if tick - dps_tick > combat.DPS_CACHE_TICKS then dps_cache, dps_tick = {}, tick end
  local force = c.force
  local key = gun .. "|" .. ammo .. "|" .. tostring(force and force.name)
  local d = dps_cache[key]
  if d == nil then
    d = weapons.handheld_dps(gun, ammo, force)
    dps_cache[key] = d
  end
  return d
end

-- The gun to fire: the slot with ammo it takes that does the most damage per second (the
-- selected one on a tie, else the first); the game's selected slot alone kept a pistol firing
-- with a loaded submachine gun beside it. {index, gun, ammo, range} | nil.
function combat.gun(c)
  local guns, ammo = equipment.inventory(c, "gun"), equipment.inventory(c, "ammo")
  if guns == nil or ammo == nil then return nil end
  local function usable(i)
    local g, m = equipment.stack_at(guns, i), equipment.stack_at(ammo, i)
    if g == nil or m == nil or m.count < 1 then return nil end
    local cat = equipment.ammo_category(m.name)
    if cat == nil or not equipment.gun_takes(g.name, cat) then return nil end
    return {index = i, gun = g.name, ammo = m.name, range = gun_range(g.name)}
  end
  local sel = try(function() return c.selected_gun_index end)
  local best, bd = nil, -1
  for i = 1, equipment.SLOTS do
    local u = usable(i)
    if u then
      local d = slot_dps(c, u.gun, u.ammo)
      if d > bd or (d == bd and i == sel) then best, bd = u, d end
    end
  end
  return best
end

-- Whether the character wears a gun at all (with or without ammo), for the refusal reason.
function combat.has_gun(c)
  local guns = equipment.inventory(c, "gun")
  if guns == nil then return false end
  for i = 1, equipment.SLOTS do
    if equipment.stack_at(guns, i) then return true end
  end
  return false
end

-- Radius of an enemy as the gun sees it (half its larger box side).
local function radius_of(e)
  local b = try(function() return e.bounding_box end)
  if b == nil then return 0.5 end
  local w = (b.right_bottom.x - b.left_top.x)
  local h = (b.right_bottom.y - b.left_top.y)
  return math.max(w, h) / 2
end

-- Distance from the character to the edge of `e`.
function combat.gap(c, e)
  return math.max(0, dist(c.position, e.position) - radius_of(e))
end

function combat.in_range(c, e, gun)
  return combat.gap(c, e) <= gun.range - combat.RANGE_MARGIN
end

-- Fire at `target` this tick: the shoot-enemy key (Space: `shooting_enemies` at the target's
-- position; the game aims at the enemy nearest that position: measured on 2.1.25, a spawner aimed
-- at was hit with a worm nearer the character), and selected_gun_index to the usable gun first.
-- No selection: with a player attached, `selected` follows that player's cursor, so the shoot
-- key with the mouse over the target (shooting_selected, which fires only while the target is
-- selected) may never see it: the likely reason a live run's defence fired 9 rounds in a
-- 1213-tick chase, while the player-less test server's killed every biter. Callers pick the
-- target in order (units first), so the position names the one meant.
function combat.fire(c, gun, target)
  local sel = try(function() return c.selected_gun_index end)
  if sel ~= gun.index then
    c.selected_gun_index = gun.index  -- audit: 25
  end
  c.shooting_state = {state = defines.shooting.shooting_enemies,  -- audit: 25
                      position = {x = target.position.x, y = target.position.y}}
end

function combat.cease(c)
  if c and c.valid then
    c.shooting_state = {state = defines.shooting.not_shooting}  -- audit: 25
  end
end

-- An enemy the character can see and may shoot: the enemy force's, on its surface, visible.
function combat.shootable(c, e)
  if e == nil or not e.valid or e.surface ~= c.surface then return false end
  local force = e.force
  local name = force and (type(force) == "string" and force or force.name)
  if name ~= "enemy" then return false end
  local seen = dist(c.position, e.position) <= bases.SIGHT_TILES
  if not seen then seen = honesty.sight(c.force, c.surface).position(e.position) end
  return seen == true
end

-- The nearest visible enemy of the given types within `within` tiles of the character.
function combat.nearest(c, types, within)
  local list = try(function()
    return c.surface.find_entities_filtered{position = c.position, radius = within,
                                            force = "enemy", type = types}
  end)
  local best, bd = nil, math.huge
  for _, e in ipairs(list or {}) do
    if e.valid and combat.shootable(c, e) then
      local d = dist(c.position, e.position)
      if d < bd or (d == bd and (e.unit_number or 0) < (best.unit_number or 0)) then
        best, bd = e, d
      end
    end
  end
  return best
end

-- The nearest visible enemy of `types` the gun reaches; the attacker when it is one of them.
local function in_reach(c, gun, types, attacker)
  if attacker ~= nil and attacker.valid then
    local t = attacker.type
    for _, ty in ipairs(types) do
      if t == ty and combat.shootable(c, attacker) and combat.in_range(c, attacker, gun) then
        return attacker
      end
    end
  end
  local list = try(function()
    return c.surface.find_entities_filtered{position = c.position, radius = gun.range + 4,
                                            force = "enemy", type = types}
  end)
  local best, bd = nil, math.huge
  for _, e in ipairs(list or {}) do
    if e.valid and combat.shootable(c, e) and combat.in_range(c, e, gun) then
      local d = dist(c.position, e.position)
      if d < bd or (d == bd and (e.unit_number or 0) < (best.unit_number or 0)) then
        best, bd = e, d
      end
    end
  end
  return best
end

-- The self-defence's target: a unit in range (the attacker first), else a worm or turret in
-- range (the attacker first); nil when none is.
function combat.choose(c, gun, attacker)
  return in_reach(c, gun, combat.MOBILE_TYPES, attacker) or
         in_reach(c, gun, combat.FIXED_TYPES, attacker)
end

-- True when an enemy hit the character (or a visible biter came within the gun's range) at or
-- after `tick`: the self-defence's window opened then (actions/repair.lua stops for it).
function combat.hit_since(tick)
  local d = storage.combat
  return d ~= nil and d.hit_tick ~= nil and d.hit_tick >= tick
end

-- True while the self-defence holds the shoot key.
function combat.fighting()
  local d = storage.combat
  return d ~= nil and d.firing == true
end

function combat.health_frac(c)
  local r = try(function() return c.get_health_ratio() end)
  if type(r) == "number" then return r end
  return 1
end

---------------------------------------------------------------------------- self-defence

-- runner.on_damaged: the character was hit. Returns true when the hit is an enemy's and the
-- character can answer it (gun, ammo, health above MIN_HEALTH_FRAC), so a command goes on.
function combat.note_hit(c, ev)
  local cause = ev.cause
  local name = nil
  if cause ~= nil and try(function() return cause.valid end) then
    local f = try(function() return cause.force end)
    name = f and (type(f) == "string" and f or f.name)
  end
  local from_enemy = name == "enemy"
  if ev.force ~= nil then
    local fn = type(ev.force) == "string" and ev.force or try(function() return ev.force.name end)
    if fn == "enemy" then from_enemy = true end
  end
  if not from_enemy then return false end
  local d = data()
  d.hit_tick = game.tick
  d.attacker = (cause ~= nil and try(function() return cause.valid end)) and cause or nil
  return combat.gun(c) ~= nil and combat.health_frac(c) >= combat.MIN_HEALTH_FRAC
end

-- One tick of self-defence. `tally` collects {kills, ammo_used, damage_taken} (the command's, or
-- the idle one). Returns true while it is fighting.
function combat.defend(c, tally)
  local d = data()
  local tick = game.tick
  if (d.hit_tick == nil or tick - d.hit_tick > combat.DEFEND_TICKS) and
     tick - (d.looked or -math.huge) >= combat.RETARGET_TICKS then
    -- a biter closing in opens the window as its bite would, before it bites
    d.looked = tick
    local gun = combat.gun(c)
    if gun ~= nil and in_reach(c, gun, combat.MOBILE_TYPES, nil) ~= nil then d.hit_tick = tick end
  end
  if d.hit_tick == nil or tick - d.hit_tick > combat.DEFEND_TICKS then
    if d.firing then combat.cease(c) end
    d.firing, d.target, d.last_total, d.last_hp = false, nil, nil, nil
    return false
  end
  -- what the slots lost since the last tick of this fight (the first tick sets the baseline)
  local total = combat.ammo_total(c)
  if d.last_total ~= nil and total < d.last_total then
    tally.ammo_used = tally.ammo_used + (d.last_total - total)
  end
  d.last_total = total
  local hp = try(function() return c.health end)
  if type(hp) == "number" then
    if d.last_hp and hp < d.last_hp then tally.damage_taken = tally.damage_taken + (d.last_hp - hp) end
    d.last_hp = hp
  end
  local t = d.target
  if t ~= nil and not t.valid then
    if d.fired_at then tally.kills = tally.kills + 1 end
    t, d.target, d.fired_at = nil, nil, false
  end
  local gun = combat.gun(c)
  if gun == nil then
    if d.firing then combat.cease(c); d.firing = false end
    return false
  end
  if t == nil or tick - (d.retarget or 0) >= combat.RETARGET_TICKS then
    d.retarget = tick
    local a = d.attacker
    if a ~= nil and not a.valid then a = nil end
    t = combat.choose(c, gun, a)
    if t ~= nil then d.hit_tick = math.max(d.hit_tick, tick - combat.DEFEND_TICKS + combat.RETARGET_TICKS * 2) end
    if t ~= d.target then d.fired_at = false end
    d.target = t
  end
  if t == nil or not combat.in_range(c, t, gun) then
    if d.firing then combat.cease(c); d.firing = false end
    return false
  end
  d.firing, d.fired_at = true, true
  combat.fire(c, gun, t)
  return true
end

-- A command ends: let go of the shoot key when the self-defence was holding it.
function combat.halt(c)
  local d = storage.combat
  if d ~= nil and d.firing and c and c.valid then
    combat.cease(c)
    d.firing, d.target, d.last_total = false, nil, nil
  end
end

-- The tally a command keeps: {kills, ammo_used, damage_taken}; nil values stay out of reports.
function combat.new_tally() return {kills = 0, ammo_used = 0, damage_taken = 0} end

function combat.report_tally(t)
  if t == nil or (t.kills == 0 and t.ammo_used == 0 and t.damage_taken == 0) then return nil end
  return {kills = t.kills, ammo_used = math.floor(t.ammo_used + 0.5),
          damage_taken = r1(t.damage_taken)}
end

-- Between commands (or while one is yielded): the same defence with its own tally, and a
-- `defended` game event when the fight is over.
function combat.idle_defend(c)
  local d = data()
  d.idle = d.idle or combat.new_tally()
  local fighting = combat.defend(c, d.idle)
  if not fighting and d.hit_tick ~= nil and game.tick - d.hit_tick > combat.DEFEND_TICKS then
    local rep = combat.report_tally(d.idle)
    d.idle = nil
    d.hit_tick = nil
    if rep and push then
      rep.event = "defended"
      push(rep)
    end
  end
  return fighting
end

return combat
