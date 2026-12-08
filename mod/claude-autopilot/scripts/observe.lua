-- What Claude can see. This stage: the run's setup, the character's own state, and a scan of the
-- entities around it.

local geom = require("scripts.geom")

local observe = {}

local function copy(t)
  local out = {}
  for k, v in pairs(t) do
    out[k] = type(v) == "table" and copy(v) or v
  end
  return out
end

-- Recorded in the run's setup: what map and which mods the run was played with.
function observe.setup()
  local mods = copy(script.active_mods)
  local nauvis = game.surfaces["nauvis"]
  local mgs = nauvis and nauvis.map_gen_settings or {}
  return {
    seed = mgs.seed,
    map_settings = mgs,
    game_version = mods["base"],
    mod_version = mods["claude-autopilot"],
    active_mods = mods,
  }
end

-- "name", or "name@quality" for items that aren't normal quality.
local function item_key(name, quality)
  if quality == nil or quality == "normal" then return name end
  if type(quality) ~= "string" then quality = quality.name end
  if quality == "normal" then return name end
  return name .. "@" .. quality
end

local function inventory_of(ctl)
  local out = {}
  local inv = ctl.get_main_inventory()
  if inv == nil then return out end
  for _, item in pairs(inv.get_contents()) do
    local key = item_key(item.name, item.quality)
    out[key] = (out[key] or 0) + item.count
  end
  return out
end

local function cursor_of(ctl)
  local stack = ctl.cursor_stack
  if stack == nil or not stack.valid_for_read then return nil end
  return {name = item_key(stack.name, stack.quality), count = stack.count}
end

local function crafting_queue_of(ctl)
  local out = {}
  for _, q in pairs(ctl.crafting_queue or {}) do
    out[#out + 1] = {recipe = q.recipe, count = q.count}
  end
  return out
end

-- The character's own state, with the field names of the protocol table. `player` may be nil (the
-- in-game test server has only a player-less test character); `character` defaults to the
-- player's. Inventory, cursor, crafting queue and reach are LuaControl fields: read on the
-- character when there is one (with a player attached they are the same), else on the player.
function observe.self(player, character)
  if character == nil and player ~= nil then character = player.character end
  local alive = character ~= nil and character.valid
  local ctl = alive and character or player
  local pos = alive and character.position or player.position
  return {
    position = {x = pos.x, y = pos.y},
    health = alive and character.health or 0,
    alive = alive,
    inventory = inventory_of(ctl),
    cursor = cursor_of(ctl),
    crafting_queue = crafting_queue_of(ctl),
    -- mine: trees, rocks and resources are mined by hand only within resource_reach_distance
    -- (2.7, about from the target's edge); reach_distance (10) is for building and opening
    -- things. The game's can_reach_entity refused a tree ~3.3 tiles away while reach_distance
    -- said 10 (end-to-end run, 2026-12-08).
    reach = {
      build = ctl.build_distance,
      mine = ctl.resource_reach_distance,
      resource = ctl.resource_reach_distance,
    },
    tick = game.tick,
  }
end

observe.MAX_RADIUS = 64
observe.MAX_ENTITIES = 200

-- Entities within `radius` tiles of `centre` (a LuaEntity: the character), nearest first, the
-- centre itself left out. radius is clamped to MAX_RADIUS; at most MAX_ENTITIES are listed
-- (`truncated` = true and `total` say when more were found).
function observe.scan(centre, radius)
  if radius > observe.MAX_RADIUS then radius = observe.MAX_RADIUS end
  local p = centre.position
  local found = {}
  for _, e in pairs(centre.surface.find_entities_filtered{position = p, radius = radius}) do
    if e.valid and e ~= centre then
      found[#found + 1] = {e = e, d = geom.distance(p, e.position)}
    end
  end
  table.sort(found, function(a, b) return a.d < b.d end)
  local out = {}
  for i = 1, math.min(#found, observe.MAX_ENTITIES) do
    local e = found[i].e
    local item = {unit_number = e.unit_number, name = e.name, type = e.type,
                  position = {x = e.position.x, y = e.position.y}}
    if e.type == "resource" then item.amount = e.amount end
    out[#out + 1] = item
  end
  return {entities = out, total = #found, truncated = #found > observe.MAX_ENTITIES or nil,
          radius = radius, tick = game.tick}
end

return observe
