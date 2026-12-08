-- The honesty module: every check that makes an action a player's action (reach, inventory,
-- placement). Actions call these; they never re-implement a check. Reviewers read this file to
-- audit the whole mod.
--
-- `ctl` is always the run's CHARACTER entity (LuaEntity, type character), never the LuaPlayer:
-- the player's own inventory/reach read nil or "max uint" in map view (remote view), the
-- character's never do. Item counts are the character's MAIN inventory only (not guns, ammo,
-- armor, trash or the cursor).
--
-- ============================================================================== AUDIT LIST
-- Every place the mod changes the world other than through a player-path API, with the reason.
-- Keep this list complete: a new write to game state outside these lines is a review finding.
--
--  1. actions/walk.lua: `character.walking_state = {walking, direction}` every tick, and
--     {walking = false} in stop(). The game's own walking (speed, collision) does the moving;
--     this is the state a player's movement keys set. Held states are reset by the game after one
--     tick, so it is re-asserted every tick (assumption check, item 2).
--  2. actions/mine.lua: `character.selected = target` / `character.update_selected_entity(p)`
--     each tick (what a player's mouse-over does), and `character.mining_state = {mining = true,
--     position}` each tick, {mining = false} in stop(). The game mines at the character's real
--     speed and puts the products in the inventory itself. Mining needs `selected == target` every
--     tick (assumption check, item 3).
--  3. runner.lua / run.lua: `game.tick_paused` (the game pauses while Claude thinks and runs only
--     while an action runs). Not a world change a player makes, but it only stops time.
--  4. PLANNED (Task 4, `place`): the checked fallback when no player is attached (test server) or
--     the player has the map open: `surface.create_entity{name, position, direction, force,
--     raise_built = true, fast_replace, character}` after `can_place` passed, then the items on
--     the ground under the building picked up into the character (via give_items, overflow
--     reported), then `take_items(item, 1)`. Known differences from a player's build
--     (docs/superpowers/specs/2026-12-08-placement-results.md): `script_raised_built` fires
--     instead of `on_pre_build` + `on_built_entity`; no `last_user`; no undo-queue entry; no build
--     sound. With a player in character view the player path (cursor + build_from_cursor) is used.
--  5. take_items / give_items below: move items out of / into the character's main inventory.
--     Used only for what a player's action moves (an item consumed by a build, items picked up);
--     give_items returns what did not fit, it never spills or deletes silently.
--
-- Not world changes: observe.lua (find_entities_filtered, reads), the GUI, the devtools mod
-- (test-only, never active in a player's run).
-- ==============================================================================

local honesty = {}

local function prototype_of(entity_name)
  local ok, p = pcall(function() return prototypes.entity[entity_name] end)
  if ok then return p end
  return nil
end

-- Distance from point p to the nearest point of box (0 inside).
function honesty.box_distance(p, box)
  local lt, rb = box.left_top, box.right_bottom
  local dx = math.max(lt.x - p.x, 0, p.x - rb.x)
  local dy = math.max(lt.y - p.y, 0, p.y - rb.y)
  return math.sqrt(dx * dx + dy * dy)
end

local function sideways(direction)
  local d = defines.direction
  return direction == d.east or direction == d.west
end

-- The prototype's collision box turned to `direction` (north/east/south/west), around (0, 0).
local function rotated_box(box, direction)
  local a, b = box.left_top.x, box.left_top.y
  local c, d = box.right_bottom.x, box.right_bottom.y
  local dir = defines.direction
  if direction == dir.east then      -- (x, y) -> (-y, x)
    return {left_top = {x = -d, y = a}, right_bottom = {x = -b, y = c}}
  elseif direction == dir.south then -- (x, y) -> (-x, -y)
    return {left_top = {x = -c, y = -d}, right_bottom = {x = -a, y = -b}}
  elseif direction == dir.west then  -- (x, y) -> (y, -x)
    return {left_top = {x = b, y = -c}, right_bottom = {x = d, y = -a}}
  end
  return {left_top = {x = a, y = b}, right_bottom = {x = c, y = d}}
end

local function snap_axis(v, size)
  if size % 2 == 0 then return math.floor(v + 0.5) end
  return math.floor(v) + 0.5
end

-- Where the game puts `entity_name` asked at `position` facing `direction` (what create_entity,
-- can_place_entity and a player's cursor do; measured in the placement results): per axis, with
-- the direction-rotated tile size, even size -> floor(v + 0.5) (nearest tile corner), odd size ->
-- floor(v) + 0.5 (centre of the tile containing v).
-- Returns the snapped position and the collision box there, or nil for an unknown entity.
function honesty.snap(entity_name, position, direction)
  local proto = prototype_of(entity_name)
  if proto == nil then return nil end
  direction = direction or defines.direction.north
  local w, h = proto.tile_width, proto.tile_height
  if sideways(direction) then w, h = h, w end
  local pos = {x = snap_axis(position.x, w), y = snap_axis(position.y, h)}
  local box = rotated_box(proto.collision_box, direction)
  box = {left_top = {x = pos.x + box.left_top.x, y = pos.y + box.left_top.y},
         right_bottom = {x = pos.x + box.right_bottom.x, y = pos.y + box.right_bottom.y}}
  return pos, box
end

-- Building reach: the distance from the character to the snapped collision box is at most
-- build_distance. This is what a real player's click allows (built at box 9.57 / 9.61, refused at
-- 10.04) and what character.can_place_entity uses; build_from_cursor called from a script does NOT
-- check it (built at box 19.1), so the mod always checks it itself.
-- Returns ok, distance (nil, nil for an unknown entity).
function honesty.reach_build(ctl, entity_name, position, direction)
  local _, box = honesty.snap(entity_name, position, direction)
  if box == nil then return nil, nil end
  local d = honesty.box_distance(ctl.position, box)
  return d <= ctl.build_distance, d
end

-- Open / insert / take reach: the game's own LuaControl.can_reach_entity ("can a given entity be
-- opened or accessed?"). Measured on 2.1.25 (test server, 2026-12-08): for a chest, furnace and
-- assembler it is exactly "distance from the character to the entity's box <= reach_distance"
-- (box 9.15 / 9.30 reachable, 10.15 / 10.30 not). It is a query, not an action, so unlike
-- build_from_cursor it is not bypassed by being called from a script.
-- Returns ok, distance-to-box.
function honesty.reach_entity(ctl, entity)
  local box = entity.bounding_box or entity.selection_box
  local d = box and honesty.box_distance(ctl.position, box) or nil
  return ctl.can_reach_entity(entity) and true or false, d
end

-- Hand-mining reach (trees, rocks, resources): the game's can_reach_entity (which for trees and
-- rocks is the short resource reach: it refused a tree ~3.3 tiles away while reach_distance was
-- 10), and for resource tiles also the distance to the tile's box <= resource_reach_distance
-- (can_reach_entity alone accepts ore 10 tiles away).
function honesty.reach_mine(ctl, entity)
  if not ctl.can_reach_entity(entity) then return false end
  if entity.type == "resource" then
    local box = entity.bounding_box or entity.selection_box
    return honesty.box_distance(ctl.position, box) <= ctl.resource_reach_distance
  end
  return true
end

local function main_inventory(ctl)
  if ctl == nil or not ctl.valid then return nil end
  local ok, inv = pcall(function() return ctl.get_main_inventory() end)
  if ok then return inv end
  return nil
end

-- How many `name` the character's main inventory holds (0 when it has none).
function honesty.item_count(ctl, name)
  local inv = main_inventory(ctl)
  if inv == nil then return 0 end
  return inv.get_item_count(name)
end

-- True when the character's main inventory holds at least `count` of `name`.
function honesty.has_items(ctl, name, count)
  return honesty.item_count(ctl, name) >= (count or 1)
end

-- Remove up to `count` of `name` from the character's main inventory; returns how many went.
function honesty.take_items(ctl, name, count)
  local inv = main_inventory(ctl)
  if inv == nil or count <= 0 then return 0 end
  return inv.remove{name = name, count = count}
end

-- Put stacks ({name, count, quality?}, ...) into the character's main inventory. Returns the
-- overflow (a list of {name, count, quality?} that did not fit; empty when all fit). Nothing is
-- spilled on the ground: the caller decides what to do with the overflow and reports it.
function honesty.give_items(ctl, stacks)
  local inv = main_inventory(ctl)
  local overflow = {}
  for _, s in ipairs(stacks) do
    local inserted = 0
    if inv ~= nil and s.count > 0 then
      inserted = inv.insert{name = s.name, count = s.count, quality = s.quality}
    end
    if inserted < s.count then
      overflow[#overflow + 1] = {name = s.name, count = s.count - inserted, quality = s.quality}
    end
  end
  return overflow
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

-- Can the character place `item` as `entity_name` at `position` facing `direction`, by a player's
-- rules? The order is the placement decision's (placement results, "Decision (step 3)"):
--   1. snap the position;
--   2. the item in the character's main inventory -> else no_item;
--   3. distance to the snapped collision box <= build_distance -> else out_of_reach;
--   4. surface.can_place_entity with build_check_type MANUAL (never the default ghost_revive,
--      which lets a drill go off ore and an offshore pump onto land) -> else cannot_place.
-- Returns nil, snapped_position when it can; else {error = reason, detail = text}, snapped.
-- An unknown entity is bad_args.
function honesty.can_place(ctl, item, entity_name, position, direction)
  direction = direction or defines.direction.north
  local pos = honesty.snap(entity_name, position, direction)
  if pos == nil then
    return {error = "bad_args", detail = "unknown entity " .. tostring(entity_name)}
  end
  if not honesty.has_items(ctl, item, 1) then
    return {error = "no_item", detail = "no " .. item .. " in the character's inventory"}, pos
  end
  local ok, d = honesty.reach_build(ctl, entity_name, pos, direction)
  if not ok then
    return {error = "out_of_reach",
            detail = string.format("%s at (%s, %s) is %s tiles away; build reach is %s",
                                   entity_name, pos.x, pos.y, round(d), ctl.build_distance)}, pos
  end
  local placeable = ctl.surface.can_place_entity{
    name = entity_name, position = pos, direction = direction, force = ctl.force,
    build_check_type = defines.build_check_type.manual,
  }
  if not placeable then
    return {error = "cannot_place",
            detail = string.format("%s cannot be placed at (%s, %s) facing that way (blocked, "
                                   .. "wrong ground or wrong direction)", entity_name, pos.x,
                                   pos.y)}, pos
  end
  return nil, pos
end

return honesty
