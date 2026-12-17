-- configure {unit_number, recipe?, rotate? = "cw" | "ccw"}: set an assembling machine's recipe
-- and / or turn a building, as a player does in the machine's window and with R / shift+R.
-- Instant, as for a player.
--
-- Refused with nothing changed:
--   bad_args (error, no command): neither recipe nor rotate; rotate not cw / ccw; no such entity
--     (target.find); not a building of your force; recipe on a machine that takes none
--     (honesty.machine_recipe: furnaces choose their recipe from their input, drills / inserters /
--     chests have none, a fixed recipe); unknown recipe; rotate on a building the game says can't
--     turn (entity.rotatable false).
--   blocked / out_of_reach: the building's box farther than reach_distance (honesty.reach_entity).
--   blocked / recipe_unavailable: not researched yet, hidden, or not in the machine's crafting
--     categories (set_recipe itself does not check this; the mod does).
--   blocked / inventory_full: the machine's ingredients and products, which a recipe change hands
--     back, would not fit in your inventory (report.slots_needed / slots_free).
--   blocked / cannot_rotate: the game refused the turn (an assembler without fluid boxes, a
--     furnace: rotatable says true but rotate returns false, measured 2.1.25).
--
-- Order: every check first; then the turn (if asked; refused -> blocked, nothing changed); then
-- the recipe. The recipe change (honesty.lua's audit list, item 9): entity.set_recipe returns the
-- items it removed from the machine (measured: [{name, quality, count}] of its output and of the
-- input the new recipe doesn't use; ingredients it also uses stay in the machine);
-- they go into the character (honesty.give_items); what still does not fit is spilled at the
-- character's feet and reported (report.spilled), never deleted. The same recipe again changes
-- nothing (report.unchanged).
-- Timing: with no player (the test server) everything happens when the command starts: ticks = 0.
-- When the run's player is attached and a turn is asked, the turn uses rotate{by_player} (the
-- game then raises on_player_rotated_entity as for a player) and, like place's player path, runs in
-- the command's first tick (player-path calls are not trusted while paused): ticks = 1; the checks
-- are made again in that tick.
-- Report: {entity = {name, unit_number, position, recipe, direction}, returned = {item = n},
-- spilled?, unchanged?, rotated?, ticks}; when blocked: {target, detail, ...}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")

local configure = {interrupt_on = {}}

local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true}
local ROTATIONS = {cw = false, ccw = true} -- -> reverse

local DIRECTIONS = {"north", "east", "south", "west"}
local DIR_INDEX = {north = 0, east = 1, south = 2, west = 3}
local function direction_name(v)
  for _, d in ipairs(DIRECTIONS) do
    if defines.direction[d] == v then return d end
  end
  return v
end

local function recipe_name(e)
  local ok, r = pcall(function() return e.get_recipe() end)
  if ok and r ~= nil then return r.name end
  return nil
end

local function brief(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}, recipe = recipe_name(e),
          direction = direction_name(e.direction)}
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function quality_name(q)
  if type(q) == "table" or type(q) == "userdata" then return q.name end
  return q or "normal"
end

-- args checked; the entity, or nil and {error, detail}.
local function parse(ctx, args)
  if args.recipe == nil and args.rotate == nil and args.direction == nil then
    return nil, {error = "bad_args", detail = "give recipe (for an assembling machine) and / or "
                 .. "rotate (cw or ccw) or direction (north, east, south or west)"}
  end
  if args.rotate ~= nil and args.direction ~= nil then
    return nil, {error = "bad_args", detail = "give rotate OR direction, not both"}
  end
  if args.recipe ~= nil and (type(args.recipe) ~= "string" or args.recipe == "") then
    return nil, {error = "bad_args", detail = "recipe must be a recipe name, e.g. iron-gear-wheel"}
  end
  if args.rotate ~= nil and ROTATIONS[args.rotate] == nil then
    return nil, {error = "bad_args", detail = "rotate must be cw or ccw, got "
                 .. tostring(args.rotate)}
  end
  if args.direction ~= nil and DIR_INDEX[args.direction] == nil then
    return nil, {error = "bad_args", detail = "direction must be north, east, south or west, "
                 .. "got " .. tostring(args.direction)}
  end
  if args.unit_number == nil then
    return nil, {error = "bad_args", detail = "unit_number (from scan or place) is required"}
  end
  local e, why = targets.find(ctx, {unit_number = args.unit_number})
  if e == nil then return nil, {error = "bad_args", detail = why} end
  if NOT_BUILDINGS[e.type] then
    return nil, {error = "bad_args", detail = e.name .. " (type " .. e.type .. ") is not a "
                 .. "building"}
  end
  if e.force ~= ctx.character.force then
    return nil, {error = "bad_args", detail = e.name .. " is not your building"}
  end
  if args.recipe ~= nil then
    local _, err = honesty.machine_recipe(ctx.character, e, args.recipe)
    if err and err.error == "bad_args" then return nil, err end
  end
  if (args.rotate ~= nil or args.direction ~= nil) and not e.rotatable then
    return nil, {error = "bad_args", detail = e.name .. " cannot be rotated"}
  end
  return e, nil
end

-- The blocking checks (reach, recipe available, room for what comes back): a blocked result or
-- nil. Fills slot.report.
local function check(ctx, e)
  local c, slot = ctx.character, ctx.slot
  local q = slot.req
  local report = slot.report
  report.target = {name = e.name, unit_number = e.unit_number,
                   position = {x = e.position.x, y = e.position.y}}
  local ok, d = honesty.reach_entity(c, e)
  if not ok then
    report.detail = string.format("%s is %s tiles away (to its edge); reach is %s: walk closer",
                                  e.name, d and round(d) or "?", c.reach_distance)
    return {status = "blocked", reason = "out_of_reach"}
  end
  if q.recipe ~= nil then
    local _, err = honesty.machine_recipe(c, e, q.recipe)
    if err then
      report.detail = err.detail
      return {status = "blocked", reason = err.error}
    end
    if recipe_name(e) ~= q.recipe then
      local recipe = honesty.machine_recipe(c, e, q.recipe)
      local fits, room = honesty.fits(c, honesty.recipe_change_items(e, recipe))
      if not fits then
        report.slots_needed, report.slots_free = room.slots_needed, room.slots_free
        report.detail = "changing the recipe hands back the machine's ingredients and products; "
                        .. "they need " .. room.slots_needed .. " free slots, you have "
                        .. room.slots_free
        return {status = "blocked", reason = "inventory_full"}
      end
    end
  end
  return nil
end

local function by_player(ctx)
  local p = ctx.player
  if p ~= nil and p.valid and p.character == ctx.character then return p end
  return nil
end

-- Turn, then set the recipe. The finished / blocked result.
local function apply(ctx, e)
  local c, slot = ctx.character, ctx.slot
  local q, report = slot.req, slot.report
  local dir_unchanged = false
  if q.rotate ~= nil then
    local before = e.direction
    local p = by_player(ctx)
    local ok, turned = pcall(function()
      return e.rotate{reverse = ROTATIONS[q.rotate], by_player = p}  -- audit: 10
    end)
    if not ok or not turned or e.direction == before then
      report.entity = brief(e)
      report.detail = e.name .. " cannot be turned" .. (ok and "" or (": " .. tostring(turned)))
      return {status = "blocked", reason = "cannot_rotate"}
    end
    report.rotated = q.rotate
  elseif q.direction ~= nil then
    local target = defines.direction[q.direction]
    if e.direction == target then
      dir_unchanged = true
    else
      local cur_idx = DIR_INDEX[direction_name(e.direction)]
      local diff = cur_idx ~= nil and ((DIR_INDEX[q.direction] - cur_idx) % 4) or 1
      local rev = diff == 3
      local steps = rev and 1 or diff
      local p = by_player(ctx)
      for _ = 1, steps do
        local before = e.direction
        local ok, turned = pcall(function()
          return e.rotate{reverse = rev, by_player = p}  -- audit: 10
        end)
        if not ok or not turned or e.direction == before then
          report.entity = brief(e)
          report.detail = e.name .. " cannot be turned" ..
                          (ok and "" or (": " .. tostring(turned)))
          return {status = "blocked", reason = "cannot_rotate"}
        end
        if e.direction == target then break end
      end
      if e.direction ~= target then
        report.entity = brief(e)
        report.detail = string.format("%s turned to %s, not %s", e.name,
                                      tostring(direction_name(e.direction)), q.direction)
        return {status = "blocked", reason = "cannot_rotate"}
      end
      report["direction"] = q.direction
    end
  end
  report.returned = {}
  if q.recipe ~= nil then
    if recipe_name(e) == q.recipe then
      if q.rotate == nil and (q.direction == nil or dir_unchanged) then
        report.unchanged = true
      end
    else
      local back = e.set_recipe(q.recipe) or {}  -- audit: 9
      local stacks = {}
      for _, s in pairs(back) do
        if s.count and s.count > 0 then
          stacks[#stacks + 1] = {name = s.name, count = s.count, quality = quality_name(s.quality)}
          report.returned[s.name] = (report.returned[s.name] or 0) + s.count
        end
      end
      local overflow = honesty.give_items(c, stacks)  -- audit: 9
      if #overflow > 0 then
        report.spilled = honesty.spill(c, overflow)  -- audit: 9
        report.detail = "your inventory filled up: the rest was dropped at your feet"
      end
    end
  elseif dir_unchanged then
    report.unchanged = true
  end
  report.entity = brief(e)
  return {status = "finished"}
end

function configure.start(ctx, args)
  local e, err = parse(ctx, args)
  if e == nil then return err end
  local slot = ctx.slot
  slot.req = {recipe = args.recipe, rotate = args.rotate, direction = args.direction,
              unit_number = e.unit_number}
  slot.report = {}
  slot.entity = e
  local refused = check(ctx, e)
  if refused then return refused end
  local needs_turn = args.rotate ~= nil or
                     (args.direction ~= nil and e.direction ~= defines.direction[args.direction])
  if needs_turn and by_player(ctx) ~= nil then
    slot.pending = true
    return nil
  end
  return apply(ctx, e)
end

-- With a player attached and a turn asked: the checks again (a tick has passed), then the change.
function configure.tick(ctx)
  local slot = ctx.slot
  if not slot.pending then return {status = "finished"} end
  slot.pending = false
  local e = slot.entity
  if e == nil or not e.valid then
    slot.report.detail = "the building is gone"
    return {status = "blocked", reason = "cannot_rotate"}
  end
  local refused = check(ctx, e)
  if refused then return refused end
  return apply(ctx, e)
end

function configure.report(ctx)
  return ctx.slot.report or {}
end

function configure.stop(ctx)
end

return configure
