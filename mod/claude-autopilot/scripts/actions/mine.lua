-- mine {unit_number} | {x, y, name}, count?: mine a tree, rock or resource by hand, or the
-- character's own corpse (character-corpse: the game moves the items it holds into the
-- character, as when a player mines their corpse), or any other neutral entity whose prototype
-- the player can mine (the crash site's wrecks: simple-entity-with-owner and containers of the
-- neutral force; the game's mining time, products and, for a wreck that holds items, its
-- contents, as a player mining it gets). Enemy entities are refused; the force's own go to pickup.
--
-- Trees and rocks have no unit_number in 2.x (only entities with an owner do), so they are named
-- by position and name, as scan reports them; the nearest entity of that name within 0.5 tiles
-- of (x, y) is the target. Buildings are picked up with `pickup` (bad_args here).
--
-- Every tick, while the target stays in reach (honesty.reach_mine, checked before anything is set:
-- out of reach ends `blocked`/`out_of_reach` and changes nothing):
--   * select exactly the target: assign `selected`, else try update_selected_entity at the
--     target's position and at points inside its selection box. update_selected_entity can pick
--     an overlapping neighbour, and mining without the target selected makes no progress
--     (assumption check, item 3); no point selects it -> blocked / cannot_select;
--   * re-assert mining_state {mining = true, position}.
-- The game does the mining at the character's real speed; progress carries over between
-- commands on the same entity.
--
-- Ends: trees/rocks finished when the target itself is gone (interrupted / target_gone if it
-- vanished without anything gained; a target that gives nothing, e.g. a small wreck, is finished
-- when it is gone while the character's mining progress on it was above 0); resources finished when `count` of the product was gained
-- (blocked / depleted if the tile ran out first); blocked / no_progress when mining progress and
-- the inventory haven't changed for 120 ticks (e.g. inventory full, or the game refuses).
-- Report: {gained = {item = count}, target = {name, position}, ticks}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")

local mine = {interrupt_on = {"damaged"}}

local MINABLE = {tree = true, ["simple-entity"] = true, resource = true,
                 ["character-corpse"] = true}
local NO_PROGRESS_TICKS = 120
local finite = targets.finite

-- A neutral entity other than a tree, rock, resource or corpse that the player can mine by hand
-- (its prototype's mineable_properties.minable): the crash site's wrecks.
local function neutral_minable(target)
  local ok, v = pcall(function()
    local mp = target.prototype.mineable_properties
    return target.force ~= nil and target.force.name == "neutral" and mp ~= nil and
           mp.minable == true and target.minable ~= false
  end)
  return ok and v == true
end

local function product_names(target)
  local names = {}
  if target.type == "character-corpse" then  -- what it holds
    local id = defines.inventory and defines.inventory.character_corpse
    local inv = id and target.get_inventory(id)
    for _, it in pairs(inv and inv.get_contents() or {}) do names[#names + 1] = it.name end
    return names
  end
  local seen = {}
  local mp = target.prototype.mineable_properties
  for _, p in pairs(mp and mp.products or {}) do
    if (p.type == nil or p.type == "item") and not seen[p.name] then
      seen[p.name] = true
      names[#names + 1] = p.name
    end
  end
  if not MINABLE[target.type] then  -- a wreck that holds items: mining moves them to the player
    pcall(function()
      for i = 1, target.get_max_inventory_index() do
        local inv = target.get_inventory(i)
        for _, it in pairs(inv and inv.get_contents() or {}) do
          if not seen[it.name] then
            seen[it.name] = true
            names[#names + 1] = it.name
          end
        end
      end
    end)
  end
  return names
end

local function counts(c, names)
  local out = {}
  for _, n in ipairs(names) do out[n] = c.get_item_count(n) end
  return out
end

local function gained(ctx)
  local slot, c = ctx.slot, ctx.character
  local out = {}
  if not (c and c.valid) then return slot.last_gained or out end
  for name, before in pairs(slot.before) do
    local d = c.get_item_count(name) - before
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

function mine.start(ctx, args)
  local target, why = targets.find(ctx, args)
  if target == nil then return {error = "bad_args", detail = why} end
  if not MINABLE[target.type] and not neutral_minable(target) then
    return {error = "bad_args", detail = "cannot mine " .. target.name .. " (type " .. target.type ..
            "): only trees, rocks, resources, your corpse and neutral wrecks (pick up buildings " ..
            "with pickup)"}
  end
  local slot = ctx.slot
  local count = args.count
  if target.type == "resource" then
    if not finite(count) or count < 1 or count ~= math.floor(count) then
      return {error = "bad_args", detail = "count (a positive integer) is required for resources"}
    end
  elseif count ~= nil and count ~= 1 then
    return {error = "bad_args", detail = "count must be 1 (or left out) for trees, rocks, wrecks "
            .. "and corpses"}
  end
  slot.target = target
  slot.resource = target.type == "resource"
  slot.count = count or 1
  slot.target_info = {name = target.name, position = {x = target.position.x, y = target.position.y}}
  local products = product_names(target)
  slot.product = products[1]
  slot.gives_nothing = #products == 0
  slot.before = counts(ctx.character, products)
  if not honesty.reach_mine(ctx.character, target) then
    return {status = "blocked", reason = "out_of_reach"}
  end
end

function mine.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local target = slot.target
  local got = gained(ctx)
  if slot.resource then
    if (got[slot.product] or 0) >= slot.count then return {status = "finished"} end
    if not target.valid then return {status = "blocked", reason = "depleted"} end
  elseif not target.valid then
    if total(got) > 0 then return {status = "finished"} end
    if slot.gives_nothing and (slot.last_progress or 0) > 0 then return {status = "finished"} end
    return {status = "interrupted", reason = "target_gone"}
  end
  if not honesty.reach_mine(c, target) then return {status = "blocked", reason = "out_of_reach"} end
  if not targets.select(c, target) then return {status = "blocked", reason = "cannot_select"} end
  slot.mining = true
  c.mining_state = {mining = true, position = target.position}  -- audit: 2

  local mp, n = targets.mining_progress(c), total(got)
  if slot.last_progress == nil or mp ~= slot.last_progress or n ~= slot.last_total then
    slot.last_progress, slot.last_total, slot.progress_tick = mp, n, game.tick
  elseif game.tick - slot.progress_tick >= NO_PROGRESS_TICKS then
    return {status = "blocked", reason = "no_progress"}
  end
  return nil
end

function mine.report(ctx)
  return {gained = gained(ctx), target = ctx.slot.target_info}
end

function mine.stop(ctx)
  local c = ctx.character
  if c and c.valid and ctx.slot.mining then
    c.mining_state = {mining = false}  -- audit: 2
  end
end

return mine
