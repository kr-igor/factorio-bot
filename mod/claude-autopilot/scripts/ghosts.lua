-- Ghosts and deconstruction orders, the build orders a player gives with the build cursor and the
-- deconstruction planner (honesty.lua's audit list, item G). Construction robots do the work.
--
-- A ghost is placed where the force's map is charted, at any distance: a player places ghosts in
-- remote view and out of reach, and without the item. The game's own check is `can_place_entity`
-- of the entity with build_check_type manual_ghost (what the cursor's ghost shows; 2.1.25 has no
-- `ghost_place` type; the entity-ghost + inner_name form refuses every belt, measured); the ghost is created with `create_entity{name = "entity-ghost",
-- inner_name, force, player}` (what a player's ghost build creates; with `player` the game sets
-- last_user and the undo entry). A recipe is set on an assembling machine's ghost as the machine's
-- window allows (honesty.machine_recipe: researched, the machine's categories).
--
-- Marks: `order_deconstruction(force, player)` on buildings of the force and on trees and rocks
-- (what the planner marks), in charted chunks, never ghosts (cancel_ghosts) or resources.
--
-- Every function returns plain tables; nothing is raised for a refusal: {error?, reason?, detail}.

local honesty = require("scripts.honesty")
local targets = require("scripts.target")
local module_slots = require("scripts.module_slots")

local ghosts = {}

ghosts.MAX_MARK = 500       -- entities one deconstruct_mark / cancel_mark / cancel_ghosts touches
ghosts.MAX_SIDE = 64        -- tiles per side of such an area

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local DIRECTIONS = {"north", "east", "south", "west"}
function ghosts.direction_name(v)
  for _, d in ipairs(DIRECTIONS) do
    if defines.direction[d] == v then return d end
  end
  return v
end

local function player_of(ctx)
  local p = ctx.player
  if p ~= nil and p.valid then return p end
  return nil
end

-- A platform of the force: its surface is the force's own, seen whole in remote view.
local function own_platform(force, surface)
  local p = try(function() return surface.platform end)
  return p ~= nil and try(function() return p.force == force end) == true
end

-- Every chunk the box touches is charted for the force.
local function box_charted(force, surface, box)
  if own_platform(force, surface) then return true end
  local sight = honesty.sight(force, surface)
  for _, x in ipairs({box.left_top.x, box.right_bottom.x - 0.01}) do
    for _, y in ipairs({box.left_top.y, box.right_bottom.y - 0.01}) do
      if not sight.position({x = x, y = y}) then return false end
    end
  end
  return true
end

local function ghost_at(surface, force, name, pos)
  local list = try(function()
    return surface.find_entities_filtered{position = pos, radius = 0.5, type = "entity-ghost",
                                          force = force}
  end) or {}
  for _, g in pairs(list) do
    if g.valid and g.ghost_name == name then return g end
  end
  return nil
end

-- Place one entity ghost. spec {name, x, y, direction (defines value)?, recipe?}; returns
-- {ghost = {name, position, direction, unit_number, recipe?}, unchanged?, recipe_failed?} or
-- {error, detail} (bad_args) or {reason, detail, position} (blocked). spec.type: an underground
-- belt's end (input / output), as for place. spec.surface: another surface of the force (a space
-- platform's, as in remote view); default the character's.
function ghosts.place(ctx, spec)
  local c = ctx.character
  local force, surface = c.force, spec.surface or c.surface
  local proto = try(function() return prototypes.entity[spec.name] end)
  if proto == nil then return {error = "bad_args", detail = "unknown entity " .. tostring(spec.name)} end
  local items = try(function() return proto.items_to_place_this end)
  if items == nil or #items == 0 then
    return {error = "bad_args", detail = spec.name .. " is not built from an item: no ghost"}
  end
  local direction = spec.direction or defines.direction.north
  local pos, box = honesty.snap(spec.name, {x = spec.x, y = spec.y}, direction)
  if pos == nil then return {error = "bad_args", detail = "unknown entity " .. spec.name} end
  local recipe_why = nil
  if spec.recipe ~= nil then
    local _, why = honesty.machine_recipe(c, {type = proto.type, name = spec.name, prototype = proto},
                                          spec.recipe)
    if why then recipe_why = why.detail end
  end
  if not box_charted(force, surface, box) then
    return {reason = "uncharted", detail = "the ground there is not on your map (not charted)",
            position = pos}
  end
  local g = ghost_at(surface, force, spec.name, pos)
  local unchanged = g ~= nil and g.direction == direction
  if not unchanged then
    local ok = surface.can_place_entity{name = spec.name, position = pos, direction = direction,
                                        force = force,
                                        build_check_type = defines.build_check_type.manual_ghost}
    if not ok then
      return {reason = "cannot_place", detail = spec.name .. " cannot be placed as a ghost there "
              .. "(the game's ghost placement check refused it)", position = pos}
    end
    g = surface.create_entity{name = "entity-ghost", inner_name = spec.name, position = pos,  -- audit: G
                              direction = direction, force = force, player = player_of(ctx),
                              type = spec.type, raise_built = true}
    if g == nil or not g.valid then
      return {reason = "cannot_place", detail = spec.name .. " ghost could not be created there",
              position = pos}
    end
  end
  local out = {ghost = {name = spec.name, position = {x = g.position.x, y = g.position.y},
                        direction = ghosts.direction_name(g.direction),
                        unit_number = g.unit_number}, unchanged = unchanged or nil}
  if recipe_why ~= nil then
    out.recipe_failed = recipe_why
  elseif spec.recipe ~= nil then
    local ok, err = pcall(function() g.set_recipe(spec.recipe) end)  -- audit: G
    local set = ok and try(function() return g.get_recipe() end)
    if ok and set ~= nil and (set.name or set) == spec.recipe then
      out.ghost.recipe = spec.recipe
    else
      out.recipe_failed = ok and "the game did not take the recipe on the ghost" or tostring(err)
    end
  end
  if spec.module_items ~= nil then
    local recipe = out.ghost.recipe and try(function() return prototypes.recipe[out.ghost.recipe] end)
    local want, failed = {}, nil
    for name, n in pairs(spec.module_items) do
      local ok, why = module_slots.allowed(proto, recipe, name)
      if ok then want[name] = n else failed = failed or {}; failed[#failed + 1] = {module = name, detail = why} end
    end
    if next(want) ~= nil then
      local plan = module_slots.insert_plan(proto.type, want)
      local ok, err = pcall(function() g.insert_plan = plan end)  -- audit: G
      if ok then out.modules = want
      else failed = failed or {}; failed[#failed + 1] = {detail = tostring(err)} end
    end
    out.modules_failed = failed
  end
  return out
end

-- Module requests for a built machine of the force (what pasting a blueprint with modules over
-- it does): an item request proxy targeting it, asking for the modules of `want` ({module = n},
-- counting what it holds) it lacks, into its free module slots; construction robots deliver
-- them. Returns {modules = {module = n}} or {reason, detail} (already_requested: a request
-- proxy already targets it; slots_full; module_not_allowed) or {} when nothing is lacking.
function ghosts.request_modules(ctx, e, want)
  local lack = module_slots.lacking(e, want)
  if lack == nil then return {} end
  if try(function() return e.item_request_proxy end) ~= nil then
    return {reason = "already_requested", detail = "a module request already targets it"}
  end
  local inv = module_slots.inventory(e)
  local stacks = {}
  for i = 1, #inv do
    if not inv[i].valid_for_read then stacks[#stacks + 1] = i - 1 end
  end
  local r = try(function() return e.get_recipe() end)
  local ask, n = {}, 0
  for name, k in pairs(lack) do
    local ok, why = module_slots.allowed(e.prototype, r and r.prototype or nil, name)
    if not ok then return {reason = "module_not_allowed", detail = why} end
    ask[name] = k
    n = n + k
  end
  if n > #stacks then
    return {reason = "slots_full", detail = e.name .. " has " .. #stacks .. " free module slots"}
  end
  local plan = module_slots.insert_plan(e.type, ask, stacks)
  local p = e.surface.create_entity{name = "item-request-proxy", position = e.position,  -- audit: G
                                    force = e.force, target = e, modules = plan,
                                    player = player_of(ctx)}
  if p == nil then return {reason = "cannot_place", detail = "the request could not be made"} end
  return {modules = ask}
end

-- Place one tile ghost (a platform's foundation, as the cursor's tile ghost). spec {name, x, y,
-- surface?}; the tile at floor(x), floor(y). Returns {tile = {name, x, y}, unchanged?} or {error,
-- detail} (bad_args) or {reason, detail, position}.
function ghosts.place_tile(ctx, spec)
  local c = ctx.character
  local force, surface = c.force, spec.surface or c.surface
  local proto = try(function() return prototypes.tile[spec.name] end)
  if proto == nil then return {error = "bad_args", detail = "unknown tile " .. tostring(spec.name)} end
  local items = try(function() return proto.items_to_place_this end)
  if items == nil or #items == 0 then
    return {error = "bad_args", detail = spec.name .. " is not built from an item: no ghost"}
  end
  local x, y = math.floor(spec.x), math.floor(spec.y)
  local pos = {x = x + 0.5, y = y + 0.5}
  local box = {left_top = {x = x, y = y}, right_bottom = {x = x + 1, y = y + 1}}
  if not box_charted(force, surface, box) then
    return {reason = "uncharted", detail = "the ground there is not on your map (not charted)",
            position = pos}
  end
  local cur = try(function() return surface.get_tile(x, y).name end)
  if cur == spec.name then return {tile = {name = spec.name, x = x, y = y}, unchanged = true} end
  local ok = try(function()
    return surface.can_place_entity{name = "tile-ghost", inner_name = spec.name, position = pos,
                                    force = force}
  end)
  if not ok then
    return {reason = "cannot_place", detail = spec.name .. " cannot be placed as a ghost there "
            .. "(the game's check refused it: not next to the platform, or something in the way)",
            position = pos}
  end
  local g = surface.create_entity{name = "tile-ghost", inner_name = spec.name, position = pos,  -- audit: G
                                  force = force, player = player_of(ctx), raise_built = true}
  if g == nil or not g.valid then
    return {reason = "cannot_place", detail = spec.name .. " ghost could not be created there",
            position = pos}
  end
  return {tile = {name = spec.name, x = x, y = y}}
end

---------------------------------------------------------------------------- areas

-- args {x1, y1, x2, y2} -> area table; or nil, why.
function ghosts.area_of(args)
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    local v = args[k]
    if type(v) ~= "number" or v ~= v or v == math.huge or v == -math.huge then
      return nil, "x1, y1, x2, y2 (numbers) are required: the area's corners"
    end
  end
  if args.x2 <= args.x1 or args.y2 <= args.y1 then
    return nil, "x2 must be greater than x1 and y2 greater than y1"
  end
  if args.x2 - args.x1 > ghosts.MAX_SIDE or args.y2 - args.y1 > ghosts.MAX_SIDE then
    return nil, "the area is at most " .. ghosts.MAX_SIDE .. " tiles per side: split it"
  end
  return {x1 = args.x1, y1 = args.y1, x2 = args.x2, y2 = args.y2}
end

local function area_filter(a)
  return {left_top = {x = a.x1, y = a.y1}, right_bottom = {x = a.x2, y = a.y2}}
end

local SKIP_TYPES = {resource = true, character = true, corpse = true, ["character-corpse"] = true,
                    ["item-entity"] = true, ["entity-ghost"] = true, ["tile-ghost"] = true,
                    fish = true, ["item-request-proxy"] = true, cliff = true}

-- What the deconstruction planner marks: the force's buildings, trees and rocks (neutral).
local function markable(e, force, sight)
  if not e.valid or SKIP_TYPES[e.type] then return false end
  local ef = e.force and e.force.name
  if ef == force.name then return true end
  if ef == "neutral" and (e.type == "tree" or e.type == "simple-entity") then
    return sight.position(e.position)
  end
  return false
end

local function kind_of(e)
  if e.type == "tree" then return "trees" end
  if e.type == "simple-entity" then return "rocks" end
  return "buildings"
end

-- Entities of the request: {unit_number} or an area {x1..y2}; with `kinds` (set of buildings /
-- trees / rocks) only those. Returns list (capped), total, or nil, why.
local function select_entities(ctx, args, kinds)
  local c = ctx.character
  local force, surface = c.force, args.surface or c.surface
  local sight = honesty.sight(force, surface)
  local list
  if args.unit_number ~= nil then
    local n = args.unit_number
    local e = targets.finite(n) and targets.by_unit_number(c, n) or nil
    if e ~= nil and e.surface ~= surface then e = nil end
    if e == nil then
      return nil, "no entity with unit_number " .. tostring(n)
    end
    list = {e}
  else
    local area, why = ghosts.area_of(args)
    if area == nil then return nil, why end
    list = surface.find_entities_filtered{area = area_filter(area)}
  end
  local out, total = {}, 0
  for _, e in ipairs(list) do
    if markable(e, force, sight) and (kinds == nil or kinds[kind_of(e)]) then
      total = total + 1
      if #out < ghosts.MAX_MARK then out[#out + 1] = e end
    end
  end
  return out, total
end

ghosts.KINDS = {buildings = true, trees = true, rocks = true}

function ghosts.kinds_of(list)
  if list == nil then return nil end
  local set = {}
  for _, k in ipairs(list) do
    if not ghosts.KINDS[k] then return nil, "kinds must be buildings, trees, rocks; got " .. tostring(k) end
    set[k] = true
  end
  return set
end

-- Mark for deconstruction. Returns {marked, by_name, already, total, capped?} or {error, detail}.
function ghosts.mark(ctx, args, kinds)
  local list, total = select_entities(ctx, args, kinds)
  if list == nil then return {error = "bad_args", detail = total} end
  local force, player = ctx.character.force, player_of(ctx)
  local out = {marked = 0, by_name = {}, already = 0, not_markable = 0, found = total}
  for _, e in ipairs(list) do
    if e.to_be_deconstructed() then
      out.already = out.already + 1
    elseif e.order_deconstruction(force, player) then  -- audit: G
      out.marked = out.marked + 1
      out.by_name[e.name] = (out.by_name[e.name] or 0) + 1
    else
      out.not_markable = out.not_markable + 1
    end
  end
  if total > #list then out.capped = total - #list end
  return out
end

-- Cancel deconstruction orders in the request.
function ghosts.unmark(ctx, args, kinds)
  local list, total = select_entities(ctx, args, kinds)
  if list == nil then return {error = "bad_args", detail = total} end
  local force, player = ctx.character.force, player_of(ctx)
  local out = {cancelled = 0, by_name = {}, found = total}
  for _, e in ipairs(list) do
    if e.to_be_deconstructed() then
      e.cancel_deconstruction(force, player)  -- audit: G
      out.cancelled = out.cancelled + 1
      out.by_name[e.name] = (out.by_name[e.name] or 0) + 1
    end
  end
  if total > #list then out.capped = total - #list end
  return out
end

-- Remove the force's ghosts in an area (what the deconstruction planner does to a ghost).
function ghosts.cancel(ctx, args)
  local area, why = ghosts.area_of(args)
  if area == nil then return {error = "bad_args", detail = why} end
  local c = ctx.character
  local surface = args.surface or c.surface
  local sight = honesty.sight(c.force, surface)
  local list = surface.find_entities_filtered{area = area_filter(area), force = c.force,
                                                type = {"entity-ghost", "tile-ghost"}}
  local out = {removed = 0, by_name = {}}
  for _, g in ipairs(list) do
    if g.valid and sight.position(g.position) then
      if out.removed >= ghosts.MAX_MARK then
        out.capped = (out.capped or 0) + 1
      else
        local name = g.ghost_name
        g.destroy()  -- audit: G
        out.removed = out.removed + 1
        out.by_name[name] = (out.by_name[name] or 0) + 1
      end
    end
  end
  return out
end

return ghosts
