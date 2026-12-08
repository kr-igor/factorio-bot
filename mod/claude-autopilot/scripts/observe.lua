-- What Claude can see. This stage: the run's setup and the character's own state.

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

local function inventory_of(player)
  local out = {}
  local inv = player.get_main_inventory()
  if inv == nil then return out end
  for _, item in pairs(inv.get_contents()) do
    local key = item_key(item.name, item.quality)
    out[key] = (out[key] or 0) + item.count
  end
  return out
end

local function cursor_of(player)
  local stack = player.cursor_stack
  if stack == nil or not stack.valid_for_read then return nil end
  return {name = item_key(stack.name, stack.quality), count = stack.count}
end

local function crafting_queue_of(player)
  local out = {}
  for _, q in pairs(player.crafting_queue or {}) do
    out[#out + 1] = {recipe = q.recipe, count = q.count}
  end
  return out
end

-- The run's player and their character, with the field names of the protocol table.
function observe.self(player)
  local c = player.character
  local alive = c ~= nil and c.valid
  local pos = alive and c.position or player.position
  return {
    position = {x = pos.x, y = pos.y},
    health = alive and c.health or 0,
    alive = alive,
    inventory = inventory_of(player),
    cursor = cursor_of(player),
    crafting_queue = crafting_queue_of(player),
    reach = {
      build = player.build_distance,
      mine = player.reach_distance,
      resource = player.resource_reach_distance,
    },
    tick = game.tick,
  }
end

return observe
