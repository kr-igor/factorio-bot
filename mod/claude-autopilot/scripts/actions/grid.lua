-- grid_insert {equipment, x?, y?} and grid_remove {equipment, x?, y?}: put equipment into the
-- worn armor's equipment grid from the main inventory, and take it out again, as in the armor
-- window (personal roboport, solar panels, batteries, shields, exoskeletons, night vision,
-- personal laser defence, fusion reactors). Instant, all at the command's start (honesty.lua's
-- audit item 25): no tick runs.
--
-- grid_insert: `equipment` is an item name whose item places as equipment (place_as_equipment_
--   result); one goes from the main inventory into the grid at cell (x, y) (the equipment's top
--   left cell; default: the first place the game finds, as shift-clicking an item onto the grid).
--   blocked: no_item (none in the main inventory), not_equipment, no_grid (no armor worn, or its
--   armor has no grid), no_room (it fits nowhere / not at x, y; nothing changed).
--   Report: {equipped = {name, item, x, y}, grid}.
-- grid_remove: `equipment` is an equipment name or its item name; the one at (x, y), else the
--   first of that name, goes back to the main inventory (as the item). blocked: not_found,
--   no_grid, inventory_full. Report: {removed = {name, item, x, y}, grid}.
-- grid = {width, height, equipment = {name = n}, free_cells, shield?, max_shield?, battery?}.

local equipment = require("scripts.equipment")

local M = {}

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function blocked(reason, detail, report)
  report = report or {}
  report.detail = detail
  return {status = "blocked", reason = reason, report = report}
end

local function armor_grid(c)
  local inv = equipment.inventory(c, "armor")
  local a = inv and equipment.stack_at(inv, 1)
  if a == nil then return nil, "you wear no armor" end
  local g = try(function() return a.grid end)
  if g == nil then return nil, a.name .. " has no equipment grid" end
  return g
end

local function item_for(name)
  local r = try(function() return prototypes.equipment[name].take_result.name end)
  return r or name
end

local function coord(args, k)
  local v = args[k]
  return v ~= nil and v == math.floor(v) and v >= 0 and v < 1000
end

local function validate(args)
  if type(args.equipment) ~= "string" or args.equipment == "" then
    return "equipment must be an item or equipment name (e.g. solar-panel-equipment)"
  end
  if (args.x ~= nil or args.y ~= nil) and not (coord(args, "x") and coord(args, "y")) then
    return "x and y must both be whole grid cells (0 is the grid's left / top)"
  end
  return nil
end

local insert = {interrupt_on = {}}
local remove = {interrupt_on = {}}

function insert.start(ctx, args)
  local c = ctx.character
  local bad = validate(args)
  if bad then return {error = "bad_args", detail = bad} end
  local item = args.equipment
  local ename = try(function() return prototypes.item[item].place_as_equipment_result.name end)
  if ename == nil then
    return blocked("not_equipment", item .. " is not an item that goes into an equipment grid")
  end
  local grid, why = armor_grid(c)
  if grid == nil then return blocked("no_grid", why) end
  local main = try(function() return c.get_main_inventory() end)
  local stack = main and main.find_item_stack(item)
  if stack == nil then return blocked("no_item", "you have no " .. item, {have = 0}) end
  local quality = try(function() return stack.quality.name end)
  local spec = {name = ename, quality = quality}
  if args.x ~= nil then spec.position = {x = args.x, y = args.y} end
  local placed = grid.put(spec)  -- audit: 25
  if placed == nil then
    return blocked("no_room", spec.position and ("it does not fit at " .. args.x .. ", " .. args.y)
                   or "there is no free place in the grid for it")
  end
  local removed = main.remove{name = item, count = 1, quality = quality}  -- audit: 25
  if removed < 1 then
    grid.take{equipment = placed}  -- audit: 25
    return blocked("no_item", "the " .. item .. " could not be taken from your inventory")
  end
  local pos = try(function() return placed.position end)
  return {status = "finished", report = {
    equipped = {name = ename, item = item, x = pos and pos.x, y = pos and pos.y},
    grid = equipment.grid_of(armor_grid(c))}}
end

local function find(grid, name, args)
  local best = nil
  for _, e in pairs(grid.equipment) do
    if e.valid and (e.name == name or item_for(e.name) == name) then
      local p = e.position
      if args.x ~= nil then
        if p.x == args.x and p.y == args.y then return e end
      elseif best == nil or p.y < best.position.y
             or (p.y == best.position.y and p.x < best.position.x) then
        best = e
      end
    end
  end
  if args.x ~= nil then return nil end
  return best
end

function remove.start(ctx, args)
  local c = ctx.character
  local bad = validate(args)
  if bad then return {error = "bad_args", detail = bad} end
  local grid, why = armor_grid(c)
  if grid == nil then return blocked("no_grid", why) end
  local e = find(grid, args.equipment, args)
  if e == nil then return blocked("not_found", "no " .. args.equipment .. " in the grid"
                                  .. (args.x and (" at " .. args.x .. ", " .. args.y) or "")) end
  local main = try(function() return c.get_main_inventory() end)
  local ename, pos = e.name, e.position
  local item = item_for(ename)
  if main == nil or main.get_insertable_count(item) < 1 then
    return blocked("inventory_full", "no room in your inventory for the " .. item)
  end
  local took = grid.take{equipment = e}  -- audit: 25
  if took == nil then return blocked("not_found", "the game would not take it out") end
  main.insert{name = took.name or item, count = took.count or 1, quality = took.quality}  -- audit: 25
  return {status = "finished", report = {
    removed = {name = ename, item = took.name or item, x = pos.x, y = pos.y},
    grid = equipment.grid_of(armor_grid(c))}}
end

M.actions = {grid_insert = insert, grid_remove = remove}
return M
