-- equip {item, count?} and unequip {slot, index?}: put armor, a gun or ammunition on, and take it
-- off, as clicks in the inventory screen. Instant, as for a player: all at the command's start
-- (the audit list's item 21), no tick runs.
--
-- equip: the item comes from the character's main inventory.
--   armor -> the armor slot; a gun -> the first free gun slot; ammunition -> the ammo slot whose
--   index holds a gun that fires its category (a slot already holding that ammo first, then an
--   empty one, then one holding other ammunition). What was in the slot goes back to the main
--   inventory (the swap a click makes).
--   Armor moves with the game's own stack calls (transfer_stack into an empty slot, swap_stack
--   with an occupied one): the whole item moves, its equipment grid included.
--   A gun (one) and ammunition (`count`, default one stack, or what the slot can still take) go
--   in through set_stack on the slot with the same number removed from main (a main stack can
--   hold several guns; a slot holds one); a different ammunition in the slot is first moved to
--   main (nothing changes when it does not fit).
-- Refused with nothing changed:
--   bad_args (error): item not a known item name, count not a positive integer.
--   blocked / no_item: the item is not in the main inventory (report.have).
--   blocked / not_equippable: not armor, a gun or ammunition.
--   blocked / no_gun_for_ammo: no equipped gun fires this ammunition (equip the gun first).
--   blocked / slots_full: a gun, and every gun slot holds a gun (unequip one); ammunition: the
--     slot already holds a full stack of it.
--   blocked / inventory_full: the item the slot gives up does not fit in the main inventory.
-- Report: {equipped = {slot, index, item, count}, returned? = {item, count}, ticks}.
--
-- unequip: armor | gun | ammo (index 1..3, default the first slot that holds something) back to
-- the main inventory (transfer_stack into an empty stack: an armor keeps its grid). blocked /
-- empty_slot (nothing there), inventory_full (no room). Report: {returned = {item, count}}.

local equipment = require("scripts.equipment")

local equip = {interrupt_on = {}}
local unequip = {interrupt_on = {}}

local MAX_COUNT = 1000000

local function main_of(c)
  local ok, inv = pcall(function() return c.get_main_inventory() end)
  if ok then return inv end
  return nil
end

local function stack_size(name)
  local ok, n = pcall(function() return prototypes.item[name].stack_size end)
  if ok and type(n) == "number" then return n end
  return 1
end

local function quality_of(stack)
  local ok, q = pcall(function() return stack.quality end)
  if not ok or q == nil then return nil end
  if type(q) == "string" then return q end
  local ok2, name = pcall(function() return q.name end)
  if ok2 then return name end
  return nil
end

local function blocked(reason, detail, report)
  report = report or {}
  report.detail = detail
  return {status = "blocked", reason = reason, report = report}
end

-- Which ammo slot an ammunition goes in; nil, reason when no equipped gun fires it.
local function ammo_slot(c, item)
  local category = equipment.ammo_category(item)
  local guns, ammo = equipment.inventory(c, "gun"), equipment.inventory(c, "ammo")
  if category == nil or guns == nil or ammo == nil then return nil end
  local best, rank = nil, 4
  for i = 1, equipment.SLOTS do
    local g = equipment.stack_at(guns, i)
    if g ~= nil and equipment.gun_takes(g.name, category) then
      local m = equipment.stack_at(ammo, i)
      local r = (m == nil and 2) or (m.name == item and 1) or 3
      if r < rank then best, rank = i, r end
    end
  end
  return best
end

function equip.start(ctx, args)
  local c = ctx.character
  local item, count = args.item, args.count
  if type(item) ~= "string" or item == "" or not pcall(function() return prototypes.item[item].name end) then
    return {error = "bad_args", detail = "item must be a known item name (e.g. heavy-armor, "
            .. "firearm-magazine), got " .. tostring(item)}
  end
  if count ~= nil and (type(count) ~= "number" or count < 1 or count ~= math.floor(count)
                       or count > MAX_COUNT) then
    return {error = "bad_args", detail = "count must be a positive integer"}
  end
  local main = main_of(c)
  if main == nil then return {error = "bad_args", detail = "no inventory"} end
  local have = main.get_item_count(item)
  if have <= 0 then
    return blocked("no_item", "you have no " .. item .. " in your inventory",
                   {have = 0})
  end
  local kind = equipment.kind_of(item)
  if kind == nil then
    return blocked("not_equippable", item .. " is not armor, a gun or ammunition")
  end
  local src = main.find_item_stack(item)
  if src == nil then return blocked("no_item", "no " .. item .. " stack", {have = have}) end

  if kind == "armor" then
    -- stack size 1: the whole item moves, its grid with it
    local inv = equipment.inventory(c, "armor")
    local dest = inv[1]
    local old = equipment.stack_at(inv, 1)
    local returned
    if old then
      returned = {item = old.name, count = old.count}
      dest.swap_stack(src)  -- audit: 21
    else
      dest.transfer_stack(src)  -- audit: 21
    end
    return {status = "finished", report = {
      equipped = {slot = "armor", index = 1, item = item, count = 1}, returned = returned,
      ticks = 0}}
  end

  local inv, index, n
  if kind == "gun" then
    inv = equipment.inventory(c, "gun")
    for i = 1, equipment.SLOTS do
      if equipment.stack_at(inv, i) == nil then index = i break end
    end
    if index == nil then
      return blocked("slots_full", "all " .. equipment.SLOTS .. " gun slots hold a gun: "
                     .. "unequip one first")
    end
    n = 1  -- a gun slot holds one gun (the main stack may hold several)
  else
    index = ammo_slot(c, item)
    if index == nil then
      return blocked("no_gun_for_ammo", "no gun you wear fires " .. item .. " (ammo category "
                     .. tostring(equipment.ammo_category(item)) .. "): equip a gun that takes it")
    end
    inv = equipment.inventory(c, "ammo")
  end
  local old = equipment.stack_at(inv, index)
  local size = stack_size(item)
  local room = size - ((old and old.name == item) and old.count or 0)
  if room <= 0 then
    return blocked("slots_full", "ammo slot " .. index .. " already holds a full stack of " .. item)
  end
  n = n or math.min(count or size, have, room)
  local quality = quality_of(src)
  local returned
  if old and old.name ~= item then
    -- the other ammunition goes to main first; room for it is checked after the new ammunition
    -- has left main, and everything is put back when it does not fit
    local oname, ocount, oq = old.name, old.count, quality_of(old)
    main.remove{name = item, count = n, quality = quality}  -- audit: 21
    local put = main.insert{name = oname, count = ocount, quality = oq}  -- audit: 21
    if put < ocount then
      if put > 0 then main.remove{name = oname, count = put, quality = oq} end  -- audit: 21
      main.insert{name = item, count = n, quality = quality}  -- audit: 21
      return blocked("inventory_full", "no room in your inventory for the " .. oname
                     .. " in that ammo slot")
    end
    returned = {item = oname, count = ocount}
    inv[index].set_stack{name = item, count = n, quality = quality}  -- audit: 21
  else
    local had = old and old.count or 0
    main.remove{name = item, count = n, quality = quality}  -- audit: 21
    inv[index].set_stack{name = item, count = had + n, quality = quality}  -- audit: 21
  end
  return {status = "finished", report = {
    equipped = {slot = kind, index = index, item = item, count = n}, returned = returned,
    ticks = 0}}
end

function unequip.start(ctx, args)
  local c = ctx.character
  local kind = args.slot
  if kind ~= "armor" and kind ~= "gun" and kind ~= "ammo" then
    return {error = "bad_args", detail = "slot must be armor, gun or ammo, got " .. tostring(kind)}
  end
  local index = args.index
  if index ~= nil and (type(index) ~= "number" or index ~= math.floor(index) or index < 1
                       or index > equipment.SLOTS) then
    return {error = "bad_args", detail = "index must be 1.." .. equipment.SLOTS}
  end
  local inv = equipment.inventory(c, kind)
  local main = main_of(c)
  if inv == nil or main == nil then return {error = "bad_args", detail = "no inventory"} end
  if kind == "armor" then index = 1 end
  if index == nil then
    for i = 1, equipment.SLOTS do
      if equipment.stack_at(inv, i) then index = i break end
    end
  end
  local old = index and equipment.stack_at(inv, index)
  if old == nil then
    return blocked("empty_slot", "nothing in " .. kind .. " slot " .. tostring(index or 1))
  end
  local name, count = old.name, old.count
  if kind == "ammo" then
    if main.get_insertable_count(name) < count then
      return blocked("inventory_full", "no room in your inventory for " .. count .. " " .. name)
    end
    main.insert{name = name, count = count, quality = quality_of(old)}  -- audit: 21
    inv[index].clear()  -- audit: 21
  else
    local dest = main.find_empty_stack(name)
    if dest == nil then
      return blocked("inventory_full", "no free slot in your inventory for the " .. name)
    end
    dest.transfer_stack(inv[index])  -- audit: 21
  end
  return {status = "finished", report = {returned = {item = name, count = count}, ticks = 0}}
end

equip.unequip = unequip
return equip
