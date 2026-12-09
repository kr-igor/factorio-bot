-- insert {unit_number, item, count} and take {unit_number, item?, count?, inventory?}: move items
-- between the character and one of its buildings, as a player's transfer does (a cursor click on
-- the building, ctrl-click in its window). Instant, as for a player: the transfer happens when the
-- command starts (script transfers, honesty.lua's audit list item 8, work while the game is
-- paused), no tick runs: ticks = 0.
--
-- Refused with nothing changed:
--   bad_args (error, no command): no such entity (target.find), not a building of your force,
--     no inventory a player can use; insert: item not a known item name, count not a positive
--     integer; take: unknown inventory, count without item, the entity has no such inventory
--     (a burner drill has no output: say inventory = fuel).
--   blocked / out_of_reach: the building's box farther than reach_distance
--     (honesty.reach_entity: the game's can_reach_entity, as for opening it).
--   insert: blocked / no_item: the character holds fewer than `count` (report.have).
--   insert: blocked / not_accepted: the building took none (the item doesn't go in this building,
--     or the slot it goes in is full / holds another item).
--   take: blocked / no_item: nothing (of `item`) in the chosen inventories (report.have = 0).
--   take: blocked / full: the character's inventory can hold none of it.
--
-- Partial moves are FINISHED, not blocked, and say so: report.short = how many of the request
-- did not move, report.short_reason = not_accepted (insert: the building took only part; the
-- rest stays with the character) / full (take: the character filled up; report.stayed says what
-- is still in the building) / only_had (take: `count` was more than the building held). The rule:
-- blocked <=> nothing moved, so a blocked transfer never changed anything, and a finished one
-- moved at least one item.
--
-- Where insert puts items: the game's own LuaEntity.insert (honesty.insert_into), which chooses
-- the inventory the way a player's insert does: fuel into the fuel slot, ore into a furnace's
-- input, recipe ingredients into an assembler, anything into a chest, ammo its
-- guns fire into a turret's (or vehicle's) ammo slots; capped so that no
-- inventory holds more than its slots x the stack size (a player's click into a furnace's input
-- stops at 50 iron ore; entity.insert alone put 70); what the cap sends back stays with the
-- character and is reported like any other refusal: short_reason (or blocked reason)
-- not_accepted, with report.capped = how many the cap sent back. take: from `inventory`
-- (output | fuel | input | chest | ammo | any; default output when the building has one, else
-- chest, else ammo: a gun turret's magazines).
--
-- Report: {moved = {item = n}, contents = {fuel = {...}, input = {...}, output = {...},
-- chest = {...}, ammo = {...}} (the building after), target = {name, unit_number, position}, short?,
-- short_reason?, stayed?, have?, detail? (blocked), ticks}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")

local transfer = {}

local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true}
local INVENTORIES = {output = true, fuel = true, input = true, chest = true, ammo = true,
                     any = true}
local ANY_ORDER = {"output", "chest", "input", "fuel", "ammo", "trash"}
local MAX_COUNT = 1000000

local function positive_int(v)
  return targets.finite(v) and v >= 1 and v == math.floor(v) and v <= MAX_COUNT
end

local function known_item(name)
  local ok, p = pcall(function() return prototypes.item[name] end)
  return ok and p ~= nil
end

local function contents(entity)
  local out = {}
  for _, e in ipairs(honesty.entity_inventories(entity)) do
    for _, it in pairs(e.inventory.get_contents()) do
      local t = out[e.class] or {}
      t[it.name] = (t[it.name] or 0) + it.count
      out[e.class] = t
    end
  end
  return out
end

local function info(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}}
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

-- The building named by args, checked; or nil, {error, detail}.
local function building(ctx, args)
  local c = ctx.character
  if args.unit_number == nil then
    return nil, {error = "bad_args", detail = "unit_number (from scan or place) is required"}
  end
  local e, why = targets.find(ctx, {unit_number = args.unit_number})
  if e == nil then return nil, {error = "bad_args", detail = why} end
  if NOT_BUILDINGS[e.type] then
    return nil, {error = "bad_args", detail = e.name .. " (type " .. e.type .. ") is not a "
                 .. "building you can put items into or take them from"}
  end
  if e.force ~= c.force then
    return nil, {error = "bad_args", detail = e.name .. " is not your building"}
  end
  if #honesty.entity_inventories(e) == 0 then
    return nil, {error = "bad_args", detail = e.name .. " has no inventory you can use"}
  end
  return e, nil
end

local function out_of_reach(c, e, report)
  local ok, d = honesty.reach_entity(c, e)
  if ok then return nil end
  report.detail = string.format("%s is %s tiles away (to its edge); reach is %s: walk closer",
                                e.name, d and round(d) or "?", c.reach_distance)
  return {status = "blocked", reason = "out_of_reach", report = report}
end

---------------------------------------------------------------------------- insert

local insert = {interrupt_on = {}}

function insert.start(ctx, args)
  local c = ctx.character
  if type(args.item) ~= "string" or args.item == "" or not known_item(args.item) then
    return {error = "bad_args", detail = "item must be a known item name (e.g. coal, iron-ore), "
            .. "got " .. tostring(args.item)}
  end
  if not positive_int(args.count) then
    return {error = "bad_args", detail = "count must be a positive integer"}
  end
  local e, err = building(ctx, args)
  if e == nil then return err end
  local item, count = args.item, args.count
  local report = {moved = {}, target = info(e)}
  local far = out_of_reach(c, e, report)
  if far then report.contents = contents(e) return far end
  local have = honesty.item_count(c, item)
  if have < count then
    report.have, report.contents = have, contents(e)
    report.detail = string.format("you have %d %s, asked to insert %d", have, item, count)
    return {status = "blocked", reason = "no_item", report = report}
  end
  local moved, capped = honesty.insert_into(c, e, item, count)  -- audit: 8
  report.contents = contents(e)
  if capped > 0 then
    report.capped = capped
    report.detail = "the slot holds at most one stack (" .. capped .. " " .. item ..
                    " did not fit and stayed with you)"
  end
  if moved <= 0 then
    report.detail = e.name .. " took no " .. item .. ": it doesn't go into this building, or "
                    .. "the slot it goes in is full or holds another item (see contents)"
    return {status = "blocked", reason = "not_accepted", report = report}
  end
  report.moved[item] = moved
  if moved < count then
    report.short, report.short_reason = count - moved, "not_accepted"
  end
  return {status = "finished", report = report}
end

---------------------------------------------------------------------------- take

local take = {interrupt_on = {}}

local function classes_of(e)
  local have = {}
  for _, inv in ipairs(honesty.entity_inventories(e)) do have[inv.class] = true end
  return have
end

local function class_list(have)
  local out = {}
  for _, k in ipairs(ANY_ORDER) do if have[k] then out[#out + 1] = k end end
  return table.concat(out, ", ")
end

function take.start(ctx, args)
  local c = ctx.character
  local item, count, which = args.item, args.count, args.inventory
  if item ~= nil and (type(item) ~= "string" or item == "" or not known_item(item)) then
    return {error = "bad_args", detail = "item must be a known item name, got " .. tostring(item)}
  end
  if count ~= nil then
    if not positive_int(count) then
      return {error = "bad_args", detail = "count must be a positive integer"}
    end
    if item == nil then return {error = "bad_args", detail = "count needs item"} end
  end
  if which ~= nil and not INVENTORIES[which] then
    return {error = "bad_args", detail = "inventory must be output, fuel, input, chest, ammo "
            .. "or any"}
  end
  local e, err = building(ctx, args)
  if e == nil then return err end
  local have_classes = classes_of(e)
  if which == nil then
    which = honesty.default_take_class(have_classes)
    if which == nil then
      return {error = "bad_args", detail = e.name .. " has no output, chest or ammo; say which "
              .. "inventory: " .. class_list(have_classes)}
    end
  elseif which ~= "any" and not have_classes[which] then
    return {error = "bad_args", detail = e.name .. " has no " .. which .. " inventory (it has "
            .. class_list(have_classes) .. ")"}
  end
  local report = {moved = {}, target = info(e), inventory = which}
  local far = out_of_reach(c, e, report)
  if far then report.contents = contents(e) return far end

  local invs = {}
  for _, k in ipairs(ANY_ORDER) do
    if which == "any" or which == k then
      for _, inv in ipairs(honesty.entity_inventories(e)) do
        if inv.class == k then invs[#invs + 1] = inv.inventory end
      end
    end
  end
  local there = 0
  for _, inv in ipairs(invs) do
    for _, it in pairs(inv.get_contents()) do
      if item == nil or it.name == item then there = there + it.count end
    end
  end
  if there == 0 then
    report.have, report.contents = 0, contents(e)
    report.detail = "no " .. (item or "items") .. " in the " .. which .. " of " .. e.name
    return {status = "blocked", reason = "no_item", report = report}
  end

  local want = count and math.min(count, there) or there
  local left = want
  local stayed = {}
  for _, inv in ipairs(invs) do
    if left <= 0 then break end
    local m, s = honesty.take_from(c, inv, item, count and left or nil)  -- audit: 8
    for k, n in pairs(m) do
      report.moved[k] = (report.moved[k] or 0) + n
      left = left - n
    end
    for k, n in pairs(s) do
      stayed[k] = (stayed[k] or 0) + n
      if count then left = left - n end
    end
  end
  report.contents = contents(e)
  local moved = 0
  for _, n in pairs(report.moved) do moved = moved + n end
  if moved == 0 then
    report.detail = "your inventory is full: no room for " .. (item or "any of it")
    return {status = "blocked", reason = "full", report = report}
  end
  if next(stayed) ~= nil then
    report.stayed = stayed
    report.short, report.short_reason = want - moved, "full"
  elseif count and count > there then
    report.short, report.short_reason, report.have = count - there, "only_had", there
  end
  return {status = "finished", report = report}
end

transfer.insert = insert
transfer.take = take
return transfer
