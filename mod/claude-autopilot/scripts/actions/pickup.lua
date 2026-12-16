-- pickup {unit_number} | {x, y, name}: pick up (mine) one of your buildings by hand, as a player
-- holding the mine key over it does: at the building's real mining time and the character's
-- mining speed (a stone furnace, mining time 0.2 s at mining speed 0.5: 24 ticks of progress).
-- The game itself puts the building's item and everything inside it (fuel, input, output) into
-- the character's inventory.
--
-- Refused before anything changes:
--   no such entity, a tree / rock / resource (use mine), not a building of your force, not
--   minable                                                     -> bad_args (error, no command)
--   collision box farther than reach_distance (honesty.reach_pickup; the game won't mine it
--   either)                                                     -> blocked / out_of_reach
--   the building's item and contents don't fit in the inventory together (honesty.fits; a
--   player's pick-up would move what fits and leave the building) -> blocked / inventory_full,
--   with slots_needed / slots_free.
-- Every tick, as mine does (actions/mine.lua): the building still in reach, selected exactly
-- (else blocked / cannot_select), mining_state {mining = true, position} re-asserted.
-- Ends: finished when the building is gone and something was gained; interrupted / target_gone
-- when it vanished without anything gained; blocked / inventory_full or no_progress when mining
-- progress and the inventory haven't changed for 120 ticks.
-- Report: {gained = {item = count}, target = {name, position, unit_number}, ticks}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")

local pickup = {interrupt_on = {"damaged"}}

local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true}
local NO_PROGRESS_TICKS = 120

local function contents(c)
  local out = {}
  local inv = c.get_main_inventory()
  for _, it in pairs(inv and inv.get_contents() or {}) do
    out[it.name] = (out[it.name] or 0) + it.count
  end
  return out
end

local function gained(ctx)
  local slot, c = ctx.slot, ctx.character
  if not (c and c.valid) or slot.before == nil then return slot.last_gained or {} end
  local out = {}
  for name, n in pairs(contents(c)) do
    local d = n - (slot.before[name] or 0)
    if d > 0 then out[name] = d end
  end
  slot.last_gained = out
  return out
end

local function total(t)
  local n = 0
  for _, v in pairs(t) do n = n + v end
  return n
end

local function minable(e)
  local ok, m = pcall(function()
    local mp = e.prototype.mineable_properties
    return e.minable and mp ~= nil and mp.minable
  end)
  return ok and m
end

-- Why the character can't pick `target` up at all (not a building, not its force's, not
-- minable), or nil. Shared with pickup_many, which checks its whole list before anything moves.
function pickup.refusal(c, target)
  if NOT_BUILDINGS[target.type] then
    return "cannot pick up " .. target.name .. " (type " .. target.type ..
           "): only buildings (mine trees, rocks and resources with mine)"
  end
  if target.force ~= c.force then
    local neutral = target.force ~= nil and target.force.name == "neutral"
    return target.name .. " is not your building" ..
           (neutral and " (a neutral wreck is mined with mine)" or "")
  end
  if not minable(target) then return target.name .. " cannot be picked up" end
  return nil
end

function pickup.start(ctx, args)
  local c, slot = ctx.character, ctx.slot
  local target, why = targets.find(ctx, args)
  if target == nil then return {error = "bad_args", detail = why} end
  local refused = pickup.refusal(c, target)
  if refused then return {error = "bad_args", detail = refused} end
  slot.target = target
  slot.target_info = {name = target.name, unit_number = target.unit_number,
                      position = {x = target.position.x, y = target.position.y}}
  if not honesty.reach_pickup(c, target) then
    return {status = "blocked", reason = "out_of_reach"}
  end
  local fits, room = honesty.fits(c, honesty.pickup_items(target))
  if not fits then
    slot.room = room
    return {status = "blocked", reason = "inventory_full"}
  end
  slot.before = contents(c)
end

function pickup.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local target = slot.target
  local got = gained(ctx)
  if not target.valid then
    if total(got) > 0 then return {status = "finished"} end
    return {status = "interrupted", reason = "target_gone"}
  end
  if not honesty.reach_pickup(c, target) then
    return {status = "blocked", reason = "out_of_reach"}
  end
  if not targets.select(c, target) then return {status = "blocked", reason = "cannot_select"} end
  slot.mining = true
  c.mining_state = {mining = true, position = target.position}  -- audit: 7

  local mp, n = targets.mining_progress(c), total(got)
  if slot.last_progress == nil or mp ~= slot.last_progress or n ~= slot.last_total then
    slot.last_progress, slot.last_total, slot.progress_tick = mp, n, game.tick
  elseif game.tick - slot.progress_tick >= NO_PROGRESS_TICKS then
    local fits, room = honesty.fits(c, honesty.pickup_items(target))
    if not fits then
      slot.room = room
      return {status = "blocked", reason = "inventory_full"}
    end
    return {status = "blocked", reason = "no_progress"}
  end
  return nil
end

function pickup.report(ctx)
  local slot = ctx.slot
  local r = {gained = gained(ctx), target = slot.target_info}
  if slot.room then
    r.slots_needed, r.slots_free = slot.room.slots_needed, slot.room.slots_free
  end
  return r
end

function pickup.stop(ctx)
  local c = ctx.character
  if c and c.valid and ctx.slot.mining then
    c.mining_state = {mining = false}  -- audit: 7
  end
end

return pickup
