-- place {item, x, y, direction?, entity?, type?, through_enemies?}: build one item from the character's inventory,
-- as a player's click does: instant (the player path needs one game tick, see Timing below).
--
-- type ("input" | "output", underground belts only): which end of a pair it is. `direction` is the
-- way items travel for both ends (measured 2.1.25 with create_entity{type}: an input and an output
-- both facing east pair when the output is east of the input; built output first, they pair too,
-- so the order does not matter). The cursor can't choose the end (build_from_cursor has no type;
-- a player's build picks it from what is already there), so an underground belt with a type
-- always takes the checked fallback below (create_entity{type}). Without a type the game
-- decides: on the player path by what is there, on the fallback create_entity makes an input.
--
-- Checks first, in the placement decision's order (honesty.can_place;
-- 2026-12-08-placement-results.md (docs/archive, git history), "Decision (step 3)"): snap the position,
-- the item in the character's main inventory (no_item), box distance <= build_distance
-- (out_of_reach: also on the player path, where build_from_cursor does not check reach), the
-- game's manual placement check (cannot_place). Then the known worms and enemy turrets
-- (danger.in_range: charted, their prototype's range as the game measures it; a live run lost 7
-- gun turrets of a turret creep to small worms that outranged them): within reach of any ->
-- blocked / in_worm_range, report.worms = [{name, kind, position, range, distance,
-- safe_distance}] (the nearest MAX_WORMS); `through_enemies = true` builds anyway, with
-- report.warning. A refusal changes nothing and consumes nothing.
--
-- Then one of two paths, reported as `path`:
--   player    the run's player is attached to this character and in character view
--             (controller_type character): the item's stack goes from the inventory into the
--             player's cursor, can_build_from_cursor (else cannot_place), build_from_cursor, and
--             the cursor is put back exactly as it was (what it held, and a cursor ghost). The
--             game consumes the item, fast-replaces, picks up items on the ground, fires
--             on_built_entity, sets last_user and the undo entry itself.
--   fallback  no player (the test server), the map is open (remote view: the player's own
--             inventory reads nil), or the cursor holds something that can't be put back exactly
--             (a blueprint or other item with data; or it couldn't be emptied), or an
--             underground belt with a type:
--             surface.create_entity{raise_built = true, fast_replace when an entity of the same
--             fast_replaceable_group is at the spot, character = c} (the replaced entity's item
--             goes back to the character, as for a player); nil -> cannot_place with nothing
--             consumed; then 1 item is removed, and items on the ground under the building are
--             picked up into the character (what doesn't fit stays on the ground, reported).
--             Differences from a player's build: honesty.lua's audit list.
-- Timing: the checks run when the command starts (a refusal is instant, nothing changes). The
-- player path builds in the command's first tick, because can_build_from_cursor and
-- build_from_cursor refuse while game.tick_paused is true (measured on the player's client) and the
-- game is paused until the command is accepted: ticks = 1. The fallback builds at once: ticks = 0.
-- Either way the entity is looked up at the snapped position afterwards; not there -> blocked /
-- cannot_place.
-- Report: {entity = {name, position, direction, unit_number, type? (underground belts)}, path,
-- path_reason?, picked_up?, left_on_ground?, replaced?, cursor_restored? (player path), ticks =
-- 0, warning?}; when blocked: {detail, position, worms? (in_worm_range)}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")
local events = require("scripts.events")
local danger = require("scripts.danger")

local place = {interrupt_on = {}}

local rails = require("scripts.rails")

local DIRECTIONS = {"north", "east", "south", "west"}
local MAX_WORMS = 3

-- A direction name's value: the four compass directions for most entities; rails, rail signals and
-- rolling stock take all sixteen (rails.lua).
local function direction_of(name, sixteen)
  if sixteen then return rails.direction_value(name) end
  for _, d in ipairs(DIRECTIONS) do
    if d == name then return defines.direction[d] end
  end
  return nil
end

local function direction_name(v)
  return rails.direction_name(v)
end

local function lookup(kind, name)
  local ok, p = pcall(function() return prototypes[kind][name] end)
  if ok then return p end
  return nil
end

local function places(entity_proto, item)
  local ok, list = pcall(function() return entity_proto.items_to_place_this end)
  for _, it in pairs(ok and list or {}) do
    if it.name == item then return true end
  end
  return false
end

-- args -> item, entity name, direction; or nil, why (bad_args).
local function parse(args)
  local item = args.item
  if type(item) ~= "string" or item == "" then
    return nil, "item (an item name from your inventory, e.g. stone-furnace) is required"
  end
  if not (targets.finite(args.x) and targets.finite(args.y)) then
    return nil, "x and y (numbers) are required"
  end
  if args.through_enemies ~= nil and type(args.through_enemies) ~= "boolean" then
    return nil, "through_enemies must be true or false"
  end
  if args.type ~= nil and args.type ~= "input" and args.type ~= "output" then
    return nil, "type must be input or output (an underground belt's end), got " ..
                tostring(args.type)
  end
  local item_proto = lookup("item", item)
  if item_proto == nil then return nil, "unknown item " .. item end
  local result = item_proto.place_result
  if result == nil then return nil, item .. " cannot be placed (it is not a building)" end
  local entity = result.name
  if args.entity ~= nil and args.entity ~= entity then
    local proto = type(args.entity) == "string" and lookup("entity", args.entity) or nil
    if proto == nil then return nil, "unknown entity " .. tostring(args.entity) end
    if not places(proto, item) then
      return nil, item .. " does not place " .. args.entity .. " (it places " .. entity .. ")"
    end
    entity = args.entity
  end
  if args.type ~= nil then
    local proto = lookup("entity", entity)
    if proto == nil or proto.type ~= "underground-belt" then
      return nil, "type (input / output) is for underground belts, not " .. entity
    end
  end
  local sixteen = rails.takes_sixteen(entity)
  local direction = defines.direction.north
  if args.direction ~= nil then
    direction = type(args.direction) == "string" and direction_of(args.direction, sixteen) or nil
    if direction == nil then
      return nil, "direction must be " .. (sixteen and "one of the 16 names (north, "
                  .. "northnortheast, northeast, ... northnorthwest)" or "north, east, south or "
                  .. "west") .. ", got " .. tostring(args.direction)
    end
  end
  return item, entity, direction, entity ~= result.name
end

local function brief(e)
  local facing, orientation = direction_name(e.direction), nil
  if rails.is_stock(e.name) then
    -- rolling stock has an orientation (0-1), not a direction: the way it faces on its rail
    local ok, o = pcall(function() return e.orientation end)
    if ok and type(o) == "number" then
      facing, orientation = direction_name(math.floor(o * 16 + 0.5) % 16), o
    end
  end
  local out = {name = e.name, position = {x = e.position.x, y = e.position.y},
               direction = facing, unit_number = e.unit_number, orientation = orientation}
  if e.type == "underground-belt" then
    local ok, t = pcall(function() return e.belt_to_ground_type end)
    if ok then out.type = t end
  end
  return out
end

-- An inserter's two ends, read from the tiles it picks up from and drops onto (built things the
-- player sees there; ghosts, inserters and the inserter itself left out): report.takes_from /
-- drops_into = {name, unit_number} or "nothing". One end empty while the other has something:
-- report.warning (it may be reversed: an inserter faces the side it picks up from).
local OPPOSITE = {north = "south", south = "north", east = "west", west = "east"}
local BELTS = {["transport-belt"] = true, ["underground-belt"] = true, splitter = true}

local function end_at(e, pos)
  local belt = nil
  for _, x in ipairs(e.surface.find_entities_filtered{position = pos, force = e.force}) do
    if x.valid and x ~= e and x.type ~= "entity-ghost" and x.type ~= "inserter" then
      if not BELTS[x.type] then return {name = x.name, unit_number = x.unit_number} end
      belt = belt or {name = x.name, unit_number = x.unit_number}
    end
  end
  return belt or "nothing"
end

local function inserter_ends(e, report)
  local ok = pcall(function()
    report.takes_from = end_at(e, e.pickup_position)
    report.drops_into = end_at(e, e.drop_position)
  end)
  if not ok then return end
  local from_none, into_none = report.takes_from == "nothing", report.drops_into == "nothing"
  if from_none ~= into_none then
    local side = from_none and "takes from nothing" or "drops onto the ground"
    report.warning = (report.warning and report.warning .. "; " or "") .. "this inserter " ..
                     side .. ": to move items the other way, face it " ..
                     tostring(OPPOSITE[direction_name(e.direction)] or "the other way") ..
                     " (an inserter faces the side it picks up from)"
  end
end

local function empty(t)
  return next(t) == nil
end

---------------------------------------------------------------------------- the player path

-- Why the player path can't be used, or nil when it can.
local function player_path_refusal(ctx)
  local p = ctx.player
  if p == nil or not p.valid then return "no player is attached (test character)" end
  if p.character ~= ctx.character then return "the player is not this character" end
  if p.controller_type ~= defines.controllers.character then
    return "the player is not in character view (map or other view open)"
  end
  if p.cursor_stack == nil then return "the player has no cursor" end
  return nil
end

local function quality_name(q)
  if type(q) == "table" or type(q) == "userdata" then return q.name end
  return q or "normal"
end

-- What the cursor holds, to put back afterwards: {} when empty, {name, count, quality}; nil and
-- why when it holds something find_item_stack can't bring back exactly (an item with data).
local function cursor_contents(p)
  local cs = p.cursor_stack
  if not cs.valid_for_read then return {} end
  local ok, data = pcall(function() return cs.item end)
  if ok and data ~= nil then
    return nil, "the cursor holds an item with data (" .. cs.name .. ")"
  end
  return {name = cs.name, count = cs.count, quality = quality_name(cs.quality)}
end

local function cursor_ghost(p)
  local ok, g = pcall(function() return p.cursor_ghost end)
  if ok then return g end
  return nil
end

-- Bring the cursor back to `prior`: clear it into the inventory, then move exactly prior.count of
-- prior's item from the inventory into it (several stacks if need be), and the cursor ghost.
-- True when the cursor holds what it held before.
local function restore_cursor(p, inv, prior, ghost)
  p.clear_cursor()  -- audit: P
  local cs = p.cursor_stack
  if prior.name then
    for _ = 1, 20 do
      local have = cs.valid_for_read and cs.count or 0
      if have >= prior.count then break end
      local st = inv.find_item_stack{name = prior.name, quality = prior.quality}
      if st == nil then break end
      cs.transfer_stack(st, prior.count - have)  -- audit: P
      local now = cs.valid_for_read and cs.count or 0
      if now <= have then break end
    end
  end
  if ghost ~= nil then pcall(function() p.cursor_ghost = ghost end) end  -- audit: P
  if prior.name == nil then return not cs.valid_for_read end
  return cs.valid_for_read and cs.name == prior.name and cs.count == prior.count and
         quality_name(cs.quality) == prior.quality
end

-- The player's build. Returns {built = bool, cursor_restored}, or nil and why to use the fallback
-- (nothing changed then).
local function build_as_player(ctx, item, name, pos, direction)
  local p, c = ctx.player, ctx.character
  local prior, why = cursor_contents(p)
  if prior == nil then return nil, why end
  local ghost = cursor_ghost(p)
  local cs = p.cursor_stack
  if prior.name then
    p.clear_cursor()  -- audit: P
    if cs.valid_for_read then
      return nil, "the cursor could not be emptied into the inventory (inventory full)"
    end
  end
  local inv = c.get_main_inventory()
  local stack = inv.find_item_stack(item)
  local built = false
  if stack ~= nil then
    cs.transfer_stack(stack)  -- audit: P
    if p.can_build_from_cursor{position = pos, direction = direction} then
      local ok, err = pcall(function()
        -- the build's on_built_entity is not repeated as a game event (events.lua)
        events.own_build(function()
          p.build_from_cursor{position = pos, direction = direction}  -- audit: P
        end)
      end)
      if not ok then log("[claude-autopilot] build_from_cursor failed: " .. tostring(err)) end
      built = ok
    end
  end
  local restored = restore_cursor(p, inv, prior, ghost)
  return {built = built, cursor_restored = restored}
end

---------------------------------------------------------------------------- the action

local function blocked(slot, reason, detail)
  slot.report.detail = detail
  return {status = "blocked", reason = reason}
end

-- Ground items under the building before the build: {entity, count}.
local function ground_before(c, box)
  local out = {}
  for _, e in ipairs(honesty.ground_items(c, box)) do
    out[#out + 1] = {entity = e, name = e.stack.name, count = e.stack.count}
  end
  return out
end

-- What left the ground since `before` (the player path: the game picked it up).
local function ground_taken(before)
  local taken = {}
  for _, g in ipairs(before) do
    local now = (g.entity.valid and g.entity.stack.valid_for_read) and g.entity.stack.count or 0
    if now < g.count then taken[g.name] = (taken[g.name] or 0) + (g.count - now) end
  end
  return taken
end

-- The honesty checks on the request in slot.req; a blocked result, or nil (slot.pos set).
local function check(ctx)
  local c, slot = ctx.character, ctx.slot
  local q = slot.req
  local refused, pos = honesty.can_place(c, q.item, q.name, {x = q.x, y = q.y}, q.direction)
  if pos then slot.report.position = {x = pos.x, y = pos.y} end
  slot.pos = pos
  if refused then return refused end
  return nil
end

-- The known worms and enemy turrets whose attack reaches the building at slot.pos: a blocked
-- result (in_worm_range), or nil (none, or `through`: report.warning names them).
local function worm_check(ctx, through)
  local c, slot = ctx.character, ctx.slot
  local q = slot.req
  local _, box = honesty.snap(q.name, slot.pos, q.direction)
  if box == nil then return nil end
  local list = danger.in_range(c.force, c.surface, slot.pos, box)
  if #list == 0 then return nil end
  local w = list[1]
  local shown = {}
  for i = 1, math.min(#list, MAX_WORMS) do shown[i] = list[i] end
  slot.report.worms = shown
  local what = string.format("%s at (%s, %s), range %s, %s tiles away", w.name, w.position.x,
                             w.position.y, w.range, w.distance)
  if #list > 1 then what = what .. string.format(" (and %d more)", #list - 1) end
  if through then
    slot.report.warning = q.name .. " stands within reach of " .. what .. ": it will be shot at"
    return nil
  end
  return blocked(slot, "in_worm_range", string.format(
    "%s at (%s, %s) would stand within reach of %s, and be destroyed: place it at least %s tiles "
    .. "from it (centre to centre), or kill it first; through_enemies: true builds anyway",
    q.name, slot.pos.x, slot.pos.y, what, w.safe_distance))
end

-- Build what slot.req asks for at slot.pos: the player path when `player_ok` and it is available
-- now, else the fallback. The finished / blocked result.
local function build(ctx, player_ok)
  local c, slot = ctx.character, ctx.slot
  local item, name, direction, pos = slot.req.item, slot.req.name, slot.req.direction, slot.pos
  local ug_type = slot.req.type
  local _, box = honesty.snap(name, pos, direction)
  local old = honesty.fast_replace_target(c, name, pos, direction)
  local old_brief = old and brief(old) or nil
  local surface = c.surface
  local report = slot.report

  local path_refusal = player_ok and player_path_refusal(ctx) or slot.path_refusal
  local entity
  if path_refusal == nil then
    local before = ground_before(c, box)
    local res, why = build_as_player(ctx, item, name, pos, direction)
    if res then
      report.path = "player"
      report.cursor_restored = res.cursor_restored
      if not res.built then
        return blocked(slot, "cannot_place", name .. " cannot be built there (the game refused "
                       .. "it from the cursor)")
      end
      entity = surface.find_entity(name, pos)
      local taken = ground_taken(before)
      if not empty(taken) then report.picked_up = taken end
    else
      path_refusal = why
    end
  end

  if report.path == nil then
    report.path = "fallback"
    report.path_reason = path_refusal
    entity = events.own_build(function()
      return surface.create_entity{name = name, position = pos, direction = direction,  -- audit: 4
                                   force = c.force, raise_built = true, type = ug_type,
                                   fast_replace = old ~= nil, character = c}
    end)
    if entity == nil then
      return blocked(slot, "cannot_place", name .. " could not be created there")
    end
    honesty.take_items(c, item, 1)  -- audit: 4
    local picked, left = honesty.pick_up_ground_items(c, box)  -- audit: 4
    if not empty(picked) then report.picked_up = picked end
    if not empty(left) then report.left_on_ground = left end
  end

  -- an old entity still there unchanged means nothing was built
  local unchanged = old ~= nil and old.valid and entity == old and
                    direction_name(entity.direction) == old_brief.direction
  if entity == nil or not entity.valid or entity.name ~= name or unchanged then
    return blocked(slot, "cannot_place", name .. " is not at (" .. pos.x .. ", " .. pos.y ..
                   ") after the build")
  end
  report.entity = brief(entity)
  if ug_type ~= nil and report.entity.type ~= ug_type then
    return blocked(slot, "cannot_place", name .. " was built as an " ..
                   tostring(report.entity.type) .. ", not the " .. ug_type .. " asked for")
  end
  if entity.type == "underground-belt" and ug_type == nil then
    local got = tostring(report.entity.type)
    local other_end = got == "input" and "output" or "input"
    report.note = string.format("type was omitted so the cursor chose %s; pass type=\"%s\" "
                                .. "(or type=\"%s\") on underground-belt placements to control "
                                .. "the end", got, got, other_end)
  end
  if old_brief then report.replaced = old_brief end
  if entity.type == "inserter" then inserter_ends(entity, report) end
  return {status = "finished"}
end

-- The checks run here, so a refusal is instant and changes nothing. The player path builds in the
-- command's first tick (can_build_from_cursor / build_from_cursor refuse while the game is
-- paused, and it is paused until the runner accepts the command); nothing is touched before
-- then, so an interrupt in between leaves the cursor and inventory as they were. The fallback
-- (create_entity works while paused) builds here, at once, with ticks 0.
function place.start(ctx, args)
  local item, name, direction, other = parse(args)
  if item == nil then return {error = "bad_args", detail = name} end
  local slot = ctx.slot
  slot.report = {item = item}
  slot.req = {item = item, name = name, direction = direction, x = args.x, y = args.y,
              type = args.type}
  local refused = check(ctx)
  if refused and refused.error == "bad_args" then return refused end
  if refused then return blocked(slot, refused.error, refused.detail) end
  local worms = worm_check(ctx, args.through_enemies == true)
  if worms then return worms end
  slot.path_refusal = player_path_refusal(ctx)
  if slot.path_refusal == nil and args.type ~= nil then
    slot.path_refusal = "an underground belt's input / output can't be chosen from the cursor"
  end
  if slot.path_refusal == nil and other then
    slot.path_refusal = "the cursor builds the item's own entity, not " .. name
  end
  if slot.path_refusal == nil and rails.is_rail(name) then
    slot.path_refusal = "a rail piece is built one at a time, as the rail planner's item places it"
  end
  if slot.path_refusal == nil then
    slot.pending = true
    return nil
  end
  return build(ctx, false)
end

-- The player path's build, on the first running tick: the checks again (a tick has passed), then
-- the build; it falls back if the player path is no longer available (the map was opened).
function place.tick(ctx)
  local slot = ctx.slot
  if not slot.pending then return {status = "finished"} end
  slot.pending = false
  local refused = check(ctx)
  if refused then return blocked(slot, refused.error, refused.detail) end
  return build(ctx, true)
end

function place.report(ctx)
  return ctx.slot.report or {}
end

function place.stop(ctx)
end

return place
