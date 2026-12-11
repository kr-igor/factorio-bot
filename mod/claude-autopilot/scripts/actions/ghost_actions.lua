-- The build and deconstruction orders of a player's cursor and planner, given from anywhere on the
-- charted map (scripts/ghosts.lua holds the checks and the world calls; honesty.lua's audit item G):
--
--   place_ghost {name, x, y, direction?, recipe?}   one entity ghost; instant, no reach, no item.
--       Report {ghost = {name, position, direction, unit_number, recipe?}, unchanged?,
--       recipe_failed?}. Blocked: cannot_place (the game's ghost check), uncharted, recipe_unavailable.
--   deconstruct_mark {x1, y1, x2, y2 | unit_number | x, y, kinds? = [buildings, trees, rocks]}
--       Marks the force's buildings, trees and rocks for deconstruction. Report {marked, by_name,
--       already, not_markable, found, capped?}; nothing found -> blocked / nothing_to_mark.
--   cancel_mark {same}   cancels those orders. Report {cancelled, by_name, found, capped?}.
--   cancel_ghosts {x1, y1, x2, y2}   removes the force's ghosts in the area. Report {removed,
--       by_name, capped?}.
-- Areas are at most 64 tiles per side; at most 500 entities per call. Every one takes surface?
-- (a surface name, a platform name or index of a surface the force has buildings on; default the
-- character's).

local ghosts = require("scripts.ghosts")
local targets = require("scripts.target")
local surfaces = require("scripts.surfaces")

-- args.surface (a surface name, a platform name or index) -> args as a copy with the LuaSurface in
-- `surface` (the character's own: none), or nil, the refusal. Ghosts and marks are orders from
-- anywhere on the map (remote view), on any surface the force has buildings on.
local function with_surface(ctx, args)
  if args.surface == nil then return args end
  local s, why = surfaces.lookup(ctx.character.force, args.surface, ctx.character)
  if s == nil then return nil, why end
  local out = {}
  for k, v in pairs(args) do out[k] = v end
  out.surface = s
  return out
end

local DIRECTIONS = {north = true, east = true, south = true, west = true}

local function finish(slot, report)
  slot.report = report
  return {status = "finished"}
end

local function refuse(slot, report)
  if report.error then return {error = report.error, detail = report.detail} end
  slot.report = {detail = report.detail, position = report.position}
  return {status = "blocked", reason = report.reason}
end

-- args with x, y but no area: that point's tile (a single tree or rock).
local function with_area(args)
  if args.unit_number ~= nil or args.x1 ~= nil then return args end
  if targets.finite(args.x) and targets.finite(args.y) then
    return {x1 = args.x - 0.5, y1 = args.y - 0.5, x2 = args.x + 0.5, y2 = args.y + 0.5,
            kinds = args.kinds}
  end
  return args
end

local function module()
  return {interrupt_on = {}, tick = function() return {status = "finished"} end,
          report = function(ctx) return ctx.slot.report or {} end, stop = function() end}
end

local place_ghost = module()
function place_ghost.start(ctx, args)
  local why_surface
  args, why_surface = with_surface(ctx, args)
  if args == nil then return {error = "bad_args", detail = why_surface} end
  if type(args.name) ~= "string" or args.name == "" then
    return {error = "bad_args", detail = "name (an entity name, e.g. assembling-machine-2) is required"}
  end
  if not (targets.finite(args.x) and targets.finite(args.y)) then
    return {error = "bad_args", detail = "x and y (numbers) are required"}
  end
  local direction
  if args.direction ~= nil then
    if not DIRECTIONS[args.direction] then
      return {error = "bad_args", detail = "direction must be north, east, south or west"}
    end
    direction = defines.direction[args.direction]
  end
  if args.recipe ~= nil and type(args.recipe) ~= "string" then
    return {error = "bad_args", detail = "recipe must be a recipe name"}
  end
  local r = ghosts.place(ctx, {name = args.name, x = args.x, y = args.y, direction = direction,
                               recipe = args.recipe, surface = args.surface})
  if r.error or r.reason then return refuse(ctx.slot, r) end
  return finish(ctx.slot, r)
end

local function marker(fn_name, empty_reason)
  local m = module()
  function m.start(ctx, args)
    local why_surface
    args, why_surface = with_surface(ctx, args)
    if args == nil then return {error = "bad_args", detail = why_surface} end
    local kinds, why = ghosts.kinds_of(args.kinds)
    if why then return {error = "bad_args", detail = why} end
    local r = ghosts[fn_name](ctx, with_area(args), kinds)
    if r.error then return {error = r.error, detail = r.detail} end
    if (r.marked or r.cancelled or 0) == 0 and (r.already or 0) == 0 then
      ctx.slot.report = r
      r.detail = "nothing there to " .. empty_reason .. " (found " .. tostring(r.found) .. ")"
      return {status = "blocked", reason = "nothing_to_mark"}
    end
    return finish(ctx.slot, r)
  end
  return m
end

local cancel_ghosts = module()
function cancel_ghosts.start(ctx, args)
  local why_surface
  args, why_surface = with_surface(ctx, args)
  if args == nil then return {error = "bad_args", detail = why_surface} end
  local r = ghosts.cancel(ctx, args)
  if r.error then return {error = r.error, detail = r.detail} end
  return finish(ctx.slot, r)
end

return {
  place_ghost = place_ghost,
  deconstruct_mark = marker("mark", "mark"),
  cancel_mark = marker("unmark", "cancel"),
  cancel_ghosts = cancel_ghosts,
}
