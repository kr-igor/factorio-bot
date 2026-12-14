-- pave {item, x1, y1, x2, y2}: lay a floor tile (stone-brick, concrete, refined-concrete and their
-- hazard kinds) on every tile of a rectangle (a line is one tile wide), as a player does with the
-- item in the cursor: one tile per game tick, each within build_distance of the character
-- (honesty.reach_tile), walking along the rows (walk.lua's steps) for the ones out of reach.
--
-- Rows are laid in turn, back and forth (nearest end first). A tile is skipped (and counted)
-- when its ground already speeds walking as much (`paved`: the same floor or a better one) or the
-- tile collides with the item's placement condition (`water`); a floor that is replaced (stone
-- path under concrete) comes back to the inventory as its item, as when a player builds over it
-- (`blocked` when it would not fit). The tile laid costs one item from the main inventory.
--
-- Ends: finished; blocked no_item (the item ran out: report.short_of = the tiles left unpaved),
-- out_of_reach (no walk got within reach of a tile), or walk.lua's ends. bad_args: an item that
-- does not place a floor tile that speeds walking, an area over MAX_SIDE tiles per side.
-- Report: {item, laid, skipped = {paved?, water?, blocked?}, short_of?, walked, tiles}.
--
-- Honesty: honesty.lua's audit list, item 29 (set_tiles of one tile, the item taken).

local honesty = require("scripts.honesty")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")

local pave = {interrupt_on = {"damaged"}}

local MAX_SIDE = 64
local WALK_TOLERANCE = 2
local AHEAD = 6   -- tiles further along the row the character walks to, so it lays as it goes

local function round(v) return math.floor(v * 100 + 0.5) / 100 end

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note,
          force = ctx.force}
end

-- The floor tile an item places, or nil and why.
local function floor_of(item)
  local p = get(function() return prototypes.item[item] end)
  if p == nil then return nil, "unknown item " .. tostring(item) end
  local r = get(function() return p.place_as_tile_result end)
  local tile = r and get(function() return r.result end)
  local speed = tile and get(function() return tile.walking_speed_modifier end) or 0
  if tile == nil or speed <= 1 then
    return nil, item .. " does not lay a floor that speeds walking (stone-brick, concrete, " ..
                "refined-concrete, their hazard kinds)"
  end
  local layers = {}
  for name in pairs(get(function() return r.condition.layers end) or {}) do layers[name] = true end
  return {tile = tile.name, speed = speed, condition = layers}
end

-- Why the tile at (x, y) is skipped ("paved", "water"), or nil.
local function skip_reason(surface, floor, x, y)
  local t = surface.get_tile(x, y)
  local proto = get(function() return t.prototype end)
  local speed = proto and get(function() return proto.walking_speed_modifier end) or 1
  if t.name == floor.tile or speed >= floor.speed then return "paved" end
  for name in pairs(get(function() return proto.collision_mask.layers end) or {}) do
    if floor.condition[name] then return "water" end
  end
  return nil
end

-- The items a player gets back when building over the tile at (x, y): its mineable products.
local function returned(surface, x, y)
  local t = surface.get_tile(x, y)
  local mp = get(function() return t.prototype.mineable_properties end)
  if mp == nil or not mp.minable then return {} end
  local out = {}
  for _, p in ipairs(mp.products or {}) do
    if p.type == nil or p.type == "item" then
      out[#out + 1] = {name = p.name, count = p.amount or p.amount_min or 1}
    end
  end
  return out
end

local function tile_box(p)
  return {left_top = {x = p.x, y = p.y}, right_bottom = {x = p.x + 1, y = p.y + 1}}
end

local function in_reach(c, p)
  return honesty.box_distance(c.position, tile_box(p)) <= c.build_distance
end

function pave.start(ctx, args)
  local slot, c = ctx.slot, ctx.character
  if type(args.item) ~= "string" then
    return {error = "bad_args", detail = "item (stone-brick, concrete, refined-concrete, ...) is required"}
  end
  for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
    if not targets.finite(args[k]) then
      return {error = "bad_args", detail = "x1, y1, x2, y2 must be numbers"}
    end
  end
  local floor, why = floor_of(args.item)
  if floor == nil then return {error = "bad_args", detail = why} end
  local x1, y1 = math.floor(math.min(args.x1, args.x2)), math.floor(math.min(args.y1, args.y2))
  local x2, y2 = math.ceil(math.max(args.x1, args.x2)), math.ceil(math.max(args.y1, args.y2))
  if x2 == x1 then x2 = x1 + 1 end
  if y2 == y1 then y2 = y1 + 1 end
  if x2 - x1 > MAX_SIDE or y2 - y1 > MAX_SIDE then
    return {error = "bad_args", detail = "the area is at most " .. MAX_SIDE .. " tiles per side"}
  end
  -- rows along the longer side, back and forth, starting at the corner nearest the character
  local along_x = (x2 - x1) >= (y2 - y1)
  local tiles = {}
  local pos = c.position
  local rows_rev = along_x and (math.abs(pos.y - y2) < math.abs(pos.y - y1))
                   or (not along_x and math.abs(pos.x - x2) < math.abs(pos.x - x1))
  local first_rev = along_x and (math.abs(pos.x - x2) < math.abs(pos.x - x1))
                    or (not along_x and math.abs(pos.y - y2) < math.abs(pos.y - y1))
  local a1, a2 = along_x and x1 or y1, along_x and x2 - 1 or y2 - 1
  local b1, b2 = along_x and y1 or x1, along_x and y2 - 1 or x2 - 1
  local row = 0
  for b = rows_rev and b2 or b1, rows_rev and b1 or b2, rows_rev and -1 or 1 do
    local rev = (row % 2 == 1) ~= first_rev
    for a = rev and a2 or a1, rev and a1 or a2, rev and -1 or 1 do
      tiles[#tiles + 1] = along_x and {x = a, y = b} or {x = b, y = a}
    end
    row = row + 1
  end
  slot.item, slot.floor, slot.tiles, slot.next = args.item, floor, tiles, 1
  slot.laid, slot.skipped, slot.walked = 0, {}, 0
  return nil
end

local function close_walk(ctx)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w.slot)
  local rep = get(function() return walk.report(wctx) end)
  pcall(walk.stop, wctx)
  slot.walked = slot.walked + ((rep and rep.distance_walked) or 0)
  slot.walk = nil
end

local function skip(slot, why)
  slot.skipped[why] = (slot.skipped[why] or 0) + 1
  slot.next = slot.next + 1
end

-- The tiles left that need paving (for short_of).
local function left_to_pave(ctx)
  local slot, s = ctx.slot, ctx.character.surface
  local n = 0
  for i = slot.next, #slot.tiles do
    local p = slot.tiles[i]
    if skip_reason(s, slot.floor, p.x, p.y) == nil then n = n + 1 end
  end
  return n
end

-- Skip what needs nothing; then lay the next tile when it is in reach. Returns "done", "laid",
-- "far" (the next tile is out of reach) or a result (blocked no_item).
local function lay_one(ctx)
  local slot, c = ctx.slot, ctx.character
  local s = c.surface
  while slot.next <= #slot.tiles do
    local p = slot.tiles[slot.next]
    local why = skip_reason(s, slot.floor, p.x, p.y)
    if why == nil then break end
    skip(slot, why)
  end
  if slot.next > #slot.tiles then return "done" end
  local p = slot.tiles[slot.next]
  if not in_reach(c, p) then return "far" end
  if honesty.item_count(c, slot.item) < 1 then
    slot.short_of = left_to_pave(ctx)
    return {status = "blocked", reason = "no_item"}
  end
  local back = returned(s, p.x, p.y)
  if #back > 0 and not honesty.fits(c, back) then
    skip(slot, "blocked")
    return "laid"
  end
  s.set_tiles({{name = slot.floor.tile, position = {p.x, p.y}}}, true,  -- audit: 29
              "abort_on_collision", true, true, ctx.player)
  if s.get_tile(p.x, p.y).name ~= slot.floor.tile then
    skip(slot, "blocked")
    return "laid"
  end
  honesty.take_items(c, slot.item, 1)  -- audit: 29
  if #back > 0 then honesty.give_items(c, back) end  -- audit: 29
  slot.laid = slot.laid + 1
  slot.next = slot.next + 1
  slot.walked_for = nil
  return "laid"
end

-- Walk toward the next tile (a little further along the list, so the next ones come in reach
-- too). nil (walking) or a result.
local function start_walk(ctx)
  local slot = ctx.slot
  if slot.walked_for == slot.next then return {status = "blocked", reason = "out_of_reach"} end
  slot.walked_for = slot.next
  local p = slot.tiles[slot.next]
  local ahead = slot.tiles[math.min(#slot.tiles, slot.next + AHEAD)]
  local goal = {x = (p.x + ahead.x) / 2 + 0.5, y = (p.y + ahead.y) / 2 + 0.5}
  local ws = {}
  slot.walk = {slot = ws}
  local res = walk.start(sub(ctx, ws), {x = goal.x, y = goal.y, tolerance = WALK_TOLERANCE})
  if res and res.status then
    close_walk(ctx)
    if res.status ~= "finished" then return res end
  end
  return nil
end

-- One tick: lay a tile if one is in reach (also while walking), else walk (on).
local function step(ctx, walk_res)
  local slot = ctx.slot
  local r = lay_one(ctx)
  if type(r) == "table" then return r end
  if r == "done" then return {status = "finished"} end
  if slot.walk then
    if walk_res == nil then return nil end  -- walking on
    close_walk(ctx)
    if walk_res.status ~= "finished" and r == "far" then return walk_res end
  end
  if r == "far" then return start_walk(ctx) end
  return nil
end

function pave.tick(ctx)
  local slot = ctx.slot
  local res = nil
  if slot.walk then res = walk.tick(sub(ctx, slot.walk.slot)) end
  return step(ctx, res)
end

function pave.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  close_walk(ctx)
  if res.status ~= "finished" then return res end
  return nil
end

function pave.report(ctx)
  local slot = ctx.slot
  if slot.tiles == nil then return {} end
  local walked = slot.walked
  if slot.walk then
    local rep = get(function() return walk.report(sub(ctx, slot.walk.slot)) end)
    walked = walked + ((rep and rep.distance_walked) or 0)
  end
  return {item = slot.item, tiles = #slot.tiles, laid = slot.laid, skipped = slot.skipped,
          short_of = slot.short_of, walked = round(walked)}
end

function pave.stop(ctx)
  if ctx.slot.walk then close_walk(ctx) end
end

return pave
