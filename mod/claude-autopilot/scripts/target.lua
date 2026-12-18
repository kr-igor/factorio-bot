-- Finding and selecting the entity an action works on (mine, pickup). Reads only; selecting is
-- what a player's mouse-over does (honesty.lua's audit list, item 2).

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")
local surfaces = require("scripts.surfaces")

local target = {}

-- fractions of the selection box tried after its centre
local OFFSETS = {
  {0.25, 0.25}, {0.75, 0.25}, {0.25, 0.75}, {0.75, 0.75},
  {0.5, 0.1}, {0.5, 0.9}, {0.1, 0.5}, {0.9, 0.5},
  {0.1, 0.1}, {0.9, 0.1}, {0.1, 0.9}, {0.9, 0.9},
}

function target.finite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end
local finite = target.finite

-- How far from the character an entity named by unit_number is looked for when the game can't
-- look it up directly (scan's largest radius).
local SEARCH_RADIUS = 64

-- The entity with unit number `n`. game.get_entity_by_unit_number only finds prototypes with the
-- get-by-unit-number flag (2.1.25: nil for a stone furnace), so otherwise the entities around the
-- character are searched.
function target.by_unit_number(c, n)
  local ok, e = pcall(function() return game.get_entity_by_unit_number(n) end)
  if ok and e ~= nil and e.valid then return e end
  for _, f in pairs(c.surface.find_entities_filtered{position = c.position,
                                                     radius = SEARCH_RADIUS}) do
    if f.valid and f.unit_number == n then return f end
  end
  return nil
end

-- The character's force's own entity with unit number `n` anywhere on the character's surface (a
-- player's map shows every building of theirs), or nil. Searched only when the lookups above miss
-- (live run 2026-12-16: about 300 calls refused for a building more than 64 tiles away).
function target.own_by_unit_number(c, n)
  if c.force == nil then return nil end
  local ok, found = pcall(function()
    return c.surface.find_entities_filtered{force = c.force}
  end)
  if not ok then return nil end
  for _, f in pairs(found) do
    if f.valid and f.unit_number == n then return f end
  end
  return nil
end

-- The refusal for a unit_number nothing answers to; reads give it also for an entity the force
-- can't see, so the two can't be told apart.
function target.not_found(n)
  return "no entity with unit_number " .. tostring(n) .. " within " .. SEARCH_RADIUS ..
         " tiles of you, and no building of yours with it on this surface"
end

-- args {unit_number} or {x, y, name}: the entity, or nil and why (bad_args). By unit_number: any
-- entity within SEARCH_RADIUS, or one of the force's own anywhere on the surface (actions check
-- reach, reads check sight). By position, the nearest entity of that name within 0.5 tiles of
-- (x, y).
function target.find(ctx, args)
  if args.unit_number ~= nil then
    if args.x ~= nil or args.y ~= nil or args.name ~= nil then
      return nil, "give unit_number, or x, y and name, not both"
    end
    local n = args.unit_number
    if not finite(n) or n <= 0 or n ~= math.floor(n) then
      return nil, "unit_number must be a positive integer"
    end
    local e = target.by_unit_number(ctx.character, n)
      or target.own_by_unit_number(ctx.character, n)
    if e == nil then return nil, target.not_found(n) end
    return e
  end
  if not (finite(args.x) and finite(args.y)) or type(args.name) ~= "string" or args.name == "" then
    return nil, "give unit_number, or x and y (numbers) and name"
  end
  local pos = {x = args.x, y = args.y}
  local best, best_d = nil, nil
  local found_ok, found = pcall(function()
    return ctx.character.surface.find_entities_filtered{position = pos, radius = 0.5,
                                                         name = args.name}
  end)
  if not found_ok then
    -- the game raises on an unknown name: say so, with the names that contain it
    local near = {}
    pcall(function()
      for n in pairs(prototypes.entity) do
        if #near < 6 and string.find(n, args.name, 1, true) then near[#near + 1] = n end
      end
    end)
    table.sort(near)
    return nil, "unknown entity name '" .. args.name .. "'"
      .. (#near > 0 and (" (names containing it: " .. table.concat(near, ", ") .. ")") or "")
  end
  for _, e in pairs(found) do
    local d = geom.distance(pos, e.position)
    if best_d == nil or d < best_d then best, best_d = e, d end
  end
  if best == nil then
    return nil, "no " .. args.name .. " within 0.5 tiles of (" .. args.x .. ", " .. args.y .. ")"
  end
  return best
end

-- Make the character's selection exactly `entity`; false if no point does. Assigning `selected`
-- first, else update_selected_entity at the entity's position and at points inside its selection
-- box (it can pick an overlapping neighbour; mining without the target selected makes no
-- progress: assumption check, item 3).
function target.select(c, entity)
  pcall(function() c.selected = entity end)  -- audit: 2
  if c.selected == entity then return true end
  local candidates = {entity.position}
  local box = entity.selection_box
  if box then
    local lt, rb = box.left_top, box.right_bottom
    local w, h = rb.x - lt.x, rb.y - lt.y
    candidates[#candidates + 1] = {x = lt.x + w / 2, y = lt.y + h / 2}
    for _, f in ipairs(OFFSETS) do
      candidates[#candidates + 1] = {x = lt.x + w * f[1], y = lt.y + h * f[2]}
    end
  end
  for _, p in ipairs(candidates) do
    c.update_selected_entity(p)  -- audit: 2
    if c.selected == entity then return true end
  end
  return false
end

function target.mining_progress(c)
  local ok, mp = pcall(function() return c.mining_progress end)
  return (ok and mp) or 0
end

local function remote_brief(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}}
end

-- Find a force-owned building by unit_number, optionally on `surface_ref` (resolved through
-- surfaces.lookup; nil -> the character's surface). Returns entity, nil or nil, why (bad_args).
function target.find_remote(ctx, unit_number, surface_ref, type_filter)
  if unit_number == nil then return nil, "unit_number (from scan or place) is required" end
  if not finite(unit_number) or unit_number <= 0 or unit_number ~= math.floor(unit_number) then
    return nil, "unit_number must be a positive integer"
  end
  local c = ctx.character
  local surface = c.surface
  if surface_ref ~= nil then
    local s, why = surfaces.lookup(c.force, surface_ref, c)
    if s == nil then return nil, why end
    surface = s
  end
  local e = target.by_unit_number(c, unit_number)
  if e ~= nil and surface_ref ~= nil and e.surface ~= surface then e = nil end
  if e == nil then
    local ok, list = pcall(function()
      if type_filter ~= nil then
        return surface.find_entities_filtered{force = c.force, type = type_filter}
      end
      return surface.find_entities_filtered{force = c.force}
    end)
    if ok and list ~= nil then
      for _, cand in pairs(list) do
        if cand.valid and cand.unit_number == unit_number then e = cand; break end
      end
    end
  end
  if e == nil then
    if surface_ref ~= nil then
      return nil, "no building of yours with unit_number " .. tostring(unit_number) .. " on " ..
                  tostring(surface.name)
    end
    return nil, target.not_found(unit_number)
  end
  if e.force ~= c.force then return nil, e.name .. " is not your building" end
  return e, nil
end

-- Reach check with optional remote-view fallback (`remote` true: any charted chunk on any surface
-- of the force). Returns nil, is_remote or blocked_result, false.
function target.reach_or_sight(ctx, e, remote)
  local c = ctx.character
  if e.surface == c.surface then
    local ok, d = honesty.reach_entity(c, e)
    if ok then return nil, false end
    if not remote then
      return {status = "blocked", reason = "out_of_reach",
              report = {detail = string.format("%s is %s tiles away (to its edge); reach is %s: "
                                               .. "walk closer", e.name,
                                               d and (math.floor(d * 100 + 0.5) / 100) or "?",
                                               c.reach_distance), target = remote_brief(e)}}, false
    end
  elseif not remote then
    return {status = "blocked", reason = "out_of_reach",
            report = {detail = e.name .. " is on " .. tostring(e.surface.name) .. ": walk closer",
                      target = remote_brief(e)}}, false
  end
  if honesty.sight(c.force, e.surface).position(e.position) then
    return nil, true
  end
  return {status = "blocked", reason = "uncharted",
          report = {detail = e.name .. " stands in a chunk your map has not charted: its window "
                           .. "does not open from remote view", target = remote_brief(e)}}, false
end

return target
