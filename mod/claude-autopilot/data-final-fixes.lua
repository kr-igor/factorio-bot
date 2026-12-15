-- The damage of the entities weapons deliver (beams, streams, projectiles, stickers, fires), read
-- from the prototypes once all mods are loaded and kept as mod-data for the defence rating
-- (scripts/rating.lua): the runtime API shows an ammo's or turret's own trigger, but not the
-- action of a beam, stream or projectile it creates. A player sees the same numbers in tooltips.
--
-- autopilot-weapon-damage.data[name] = {damage = {type = amount} (one hit, every damage effect of
-- the entity's actions, repeat_count included; area effects counted once: one target),
-- creates = [entity names its actions create (a projectile's sticker)], per_tick = {type =
-- amount} (a sticker's or fire's damage_per_tick), interval? (ticks between two of those)}.

local TYPES = {"beam", "stream", "projectile", "artillery-projectile", "sticker", "fire"}
local MAX_DEPTH = 4

local function list(v)
  if v == nil then return {} end
  if v.type ~= nil then return {v} end
  return v
end

-- Adds a trigger's damage (into `dmg`) and the entities it creates (into `creates`).
local function walk(trigger, dmg, creates, depth)
  if depth > MAX_DEPTH then return end
  for _, item in ipairs(list(trigger)) do
    local times = item.repeat_count or 1
    for _, delivery in ipairs(list(item.action_delivery)) do
      for _, eff in ipairs(list(delivery.target_effects)) do
        if eff.type == "damage" and eff.damage and eff.damage.amount then
          local t = eff.damage.type or "physical"
          dmg[t] = (dmg[t] or 0) + eff.damage.amount * (eff.repeat_count or 1) * times
        elseif eff.type == "create-sticker" and eff.sticker then
          creates[#creates + 1] = eff.sticker
        elseif eff.type == "create-fire" and eff.entity_name then
          creates[#creates + 1] = eff.entity_name
        elseif eff.type == "nested-result" and eff.action then
          walk(eff.action, dmg, creates, depth + 1)
        end
      end
      for _, key in ipairs({"beam", "stream", "projectile"}) do
        if type(delivery[key]) == "string" then creates[#creates + 1] = delivery[key] end
      end
    end
  end
end

local out = {}
for _, t in ipairs(TYPES) do
  for name, proto in pairs(data.raw[t] or {}) do
    local dmg, creates = {}, {}
    for _, key in ipairs({"action", "initial_action", "final_action"}) do
      if proto[key] then walk(proto[key], dmg, creates, 1) end
    end
    local row = {}
    if next(dmg) then row.damage = dmg end
    if #creates > 0 then row.creates = creates end
    local pt = proto.damage_per_tick
    if pt and pt.amount and pt.amount > 0 then
      row.per_tick = {[pt.type or "fire"] = pt.amount}
      row.interval = proto.damage_interval
    end
    if next(row) then out[name] = row end
  end
end

data:extend({{type = "mod-data", name = "autopilot-weapon-damage", data = out}})
