-- What the character wears and carries: the armor, gun and ammo slots, read only. Shared by
-- observe_self (describe) and actions/equip.lua (the slots, the item kinds, the ammo match).
--
-- Kinds by item prototype type: armor (the armor slot, one), gun (3 gun slots), ammo (3 ammo
-- slots; ammo slot i feeds gun slot i, so ammunition goes in the slot of a gun that fires its
-- category).

local equipment = {}

equipment.SLOTS = 3

-- The slot inventory of kind "armor" | "gun" | "ammo" of the character; nil without one.
function equipment.inventory(ctl, kind)
  local id = ({armor = defines.inventory.character_armor, gun = defines.inventory.character_guns,
               ammo = defines.inventory.character_ammo})[kind]
  if id == nil or ctl == nil or not ctl.valid then return nil end
  local ok, inv = pcall(function() return ctl.get_inventory(id) end)
  if ok then return inv end
  return nil
end

-- "armor" | "gun" | "ammo" for an item name; nil for any other item (or an unknown name).
function equipment.kind_of(name)
  local ok, p = pcall(function() return prototypes.item[name] end)
  if not ok or p == nil then return nil end
  local t = p.type
  if t == "armor" then return "armor" end
  if t == "gun" then return "gun" end
  if t == "ammo" then return "ammo" end
  return nil
end

-- The ammo category name of an ammo item; nil if unknown.
function equipment.ammo_category(name)
  local ok, c = pcall(function() return prototypes.item[name].ammo_category end)
  if not ok or c == nil then return nil end
  if type(c) == "string" then return c end
  return c.name
end

-- Whether the gun item fires ammo of `category`.
function equipment.gun_takes(gun, category)
  local ok, cats = pcall(function() return prototypes.item[gun].attack_parameters.ammo_categories end)
  if not ok or cats == nil then return false end
  for _, c in pairs(cats) do
    if c == category then return true end
  end
  return false
end

local function stack_at(inv, i)
  local ok, s = pcall(function() return inv[i] end)
  if ok and s ~= nil and s.valid_for_read then return s end
  return nil
end
equipment.stack_at = stack_at

local function durability_of(stack)
  local ok, d = pcall(function() return stack.durability end)
  if ok and type(d) == "number" then return math.floor(d * 100 + 0.5) / 100 end
  return nil
end

local function grid_of(stack)
  local ok, g = pcall(function() return stack.grid end)
  if not ok or g == nil then return nil end
  local out = {width = g.width, height = g.height, equipment = {}}
  local used = 0
  for _, e in pairs(g.equipment) do
    out.equipment[e.name] = (out.equipment[e.name] or 0) + 1
    used = used + e.shape.width * e.shape.height
  end
  out.free_cells = g.width * g.height - used
  return out
end

-- {armor = {name, durability?} | nil, guns = [{index, name, ammo = {name, count} | nil}],
-- grid? = {width, height, equipment = {name = n}, free_cells}, spare_ammo? = [{index, name,
-- count}] (ammunition in a slot with no gun)}. Small: at most 3 guns.
function equipment.describe(ctl)
  local out = {guns = {}}
  local armor_inv = equipment.inventory(ctl, "armor")
  local a = armor_inv and stack_at(armor_inv, 1)
  if a then
    out.armor = {name = a.name, durability = durability_of(a)}
    out.grid = grid_of(a)
  end
  local guns, ammo = equipment.inventory(ctl, "gun"), equipment.inventory(ctl, "ammo")
  for i = 1, equipment.SLOTS do
    local g = guns and stack_at(guns, i)
    local m = ammo and stack_at(ammo, i)
    if g then
      out.guns[#out.guns + 1] = {index = i, name = g.name,
                                 ammo = m and {name = m.name, count = m.count} or nil}
    elseif m then
      out.spare_ammo = out.spare_ammo or {}
      out.spare_ammo[#out.spare_ammo + 1] = {index = i, name = m.name, count = m.count}
    end
  end
  return out
end

return equipment
