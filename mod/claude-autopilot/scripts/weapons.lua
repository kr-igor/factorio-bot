-- Weapon damage, shared by the defence rating (rating.lua: turrets against biters) and the
-- character's own fighting (combat.lua: which gun slot to fire). Pure parts (resistances, a
-- trigger's damage, a weapon's damage per second) and the game reads they need (the force's
-- bonuses, an ammo's category, the mod-data rows data-final-fixes.lua writes, since the runtime
-- API does not show a projectile's or sticker's damage). Requires no other script, so any
-- module may require it.
local weapons = {}

weapons.MAX_DEPTH = 3
weapons.MOD_DATA = "autopilot-weapon-damage"

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function list(v)
  if v == nil then return {} end
  if v.type ~= nil then return {v} end
  return v
end

---------------------------------------------------------------------------- damage (pure)

-- The game's resistance: one damage effect of `amount` against {decrease, percent} (or nil).
function weapons.after_resist(amount, r)
  if r == nil then return amount end
  local dec, pct = r.decrease or 0, r.percent or 0
  local left
  if amount > dec then left = amount - dec else left = 1 / (2 + dec - amount) end
  return left * (1 - pct)
end

-- Adds `row` (a mod-data entry) and what it creates to dmg (per hit) and dot ({type =
-- {amount, interval}}).
local function add_named(row, times, named, dmg, dot, depth)
  if row == nil or depth > weapons.MAX_DEPTH then return end
  for t, a in pairs(row.damage or {}) do dmg[t] = (dmg[t] or 0) + a * times end
  for t, a in pairs(row.per_tick or {}) do dot[t] = {amount = a, interval = row.interval or 1} end
  for _, c in ipairs(row.creates or {}) do add_named(named[c], 1, named, dmg, dot, depth + 1) end
end

-- A runtime trigger (an AmmoType's action): damage per hit {type = amount} and damage over time
-- {type = {amount, interval}}; `named` the mod-data rows by entity name.
function weapons.trigger_damage(action, named)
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
function weapons.weapon(ap, at, named, bonus)
  bonus = bonus or {}
  local cd = (ap.cooldown or 60) * ((at and at.cooldown_modifier) or 1)
  local dmg, dot = weapons.trigger_damage(at and at.action, named)
  return {per_s = 60 / math.max(cd, 1) * (1 + (bonus.speed or 0)), dmg = dmg, dot = dot,
          mult = (ap.damage_modifier or 1) * (1 + (bonus.damage or 0)) *
                 (1 + (bonus.turret or 0)) * (bonus.fluid or 1),
          range = (ap.range or 0) * ((at and at.range_modifier) or 1)}
end

-- Damage of one hit of `w` against resistances `res`, and the raw (unresisted) damage.
function weapons.hit(w, res)
  local eff, raw = 0, 0
  for t, a in pairs(w.dmg) do
    eff = eff + weapons.after_resist(a * w.mult, res and res[t])
    raw = raw + a * w.mult
  end
  return eff, raw
end

-- Damage per second of weapon `w` against a target with resistances `res`.
function weapons.dps(w, res)
  local d = w.per_s * weapons.hit(w, res)
  for t, x in pairs(w.dot) do
    d = d + weapons.after_resist(x.amount * w.mult, res and res[t]) * 60 / math.max(x.interval, 1)
  end
  return d
end

---------------------------------------------------------------------------- the game

local named_cache = nil
function weapons.named()
  if named_cache == nil then
    named_cache = try(function() return prototypes.mod_data[weapons.MOD_DATA].data end) or {}
  end
  return named_cache
end

function weapons.bonus_of(force, category, turret)
  return {damage = try(function() return force.get_ammo_damage_modifier(category) end) or 0,
          speed = try(function() return force.get_gun_speed_modifier(category) end) or 0,
          turret = turret and (try(function() return force.get_turret_attack_modifier(turret) end) or 0) or 0}
end

function weapons.category_of(ammo_proto)
  local c = try(function() return ammo_proto.ammo_category end)
  if c ~= nil and type(c) ~= "string" then c = try(function() return c.name end) end
  return c
end

-- Damage per second of a gun the character holds, with `ammo`, against no resistance (the
-- force's ammo damage and gun speed bonuses in); 0 when it cannot be read.
function weapons.handheld_dps(gun, ammo, force)
  local d = try(function()
    local ap = prototypes.item[gun].attack_parameters
    local item = prototypes.item[ammo]
    local at = try(function() return item.get_ammo_type("player") end) or
               try(function() return item.get_ammo_type() end)
    return weapons.dps(weapons.weapon(ap, at, weapons.named(),
                                    weapons.bonus_of(force, weapons.category_of(item), nil)),
                      nil)
  end)
  return type(d) == "number" and d or 0
end

return weapons
