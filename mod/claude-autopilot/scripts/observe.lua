-- What Claude can see: the run's setup, the character's own state, a scan of the entities around
-- it, the force's research, one entity in detail (ap_entity), prototype data (ap_data), the
-- force's production statistics (ap_production), and at scale: an area's buildings at a glance
-- (ap_area_status), the electric networks (ap_power), the pollution overlay (ap_pollution), the
-- machines' production counters (ap_finished) and, for the planning tools, the terrain
-- (ap_tiles). Reads only.
--
-- Claude sees only what its map shows (honesty.lua, "what the map shows"): every observation that
-- reveals world content other than the force's own buildings keeps only what stands in chunks the
-- run's force has charted, and counts what it left out only as uncharted_chunks.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")
local crafting = require("scripts.crafting")
local equipment = require("scripts.equipment")
local building_settings = require("scripts.actions.settings")
local contamination = require("scripts.contamination")
local damaged = require("scripts.damaged")
local module_slots = require("scripts.module_slots")
local space_travel = require("scripts.actions.space_travel")
local MODULE_TYPES = {}
for _, t in ipairs(module_slots.TYPES) do MODULE_TYPES[t] = true end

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
    -- the game's speed (1 = normal; the test server may run faster, set up by devtools'
    -- dev_speed) and the tick the run starts at: recorded in the run's setup
    game_speed = game.speed,
    tick = game.tick,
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

-- The queue (scripts/crafting.lua's describe: recipe, count, prerequisite, the head's progress,
-- ticks_left per entry at the character's crafting speed). On the character when there is one;
-- a player without one shows the plain entries.
local function crafting_queue_of(ctl, is_character)
  if is_character then
    return (crafting.describe(ctl))
  end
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
  -- surface: named off Nauvis only (the companion's default), so a Nauvis look stays as short
  local got, sname = pcall(function() return ctl.surface.name end)
  if not got then sname = nil end
  return {
    position = {x = pos.x, y = pos.y},
    surface = sname ~= "nauvis" and sname or nil,
    -- in a platform's hub ({where = "hub", platform = {index, name, state, location}}) or in
    -- a rocket's / cargo pod's flight ({where = "pod", pod_state}); nil on the ground
    space = alive and space_travel.describe(character) or nil,
    health = alive and character.health or 0,
    alive = alive,
    inventory = inventory_of(ctl),
    cursor = cursor_of(ctl),
    crafting_queue = crafting_queue_of(ctl, alive),
    equipment = alive and equipment.describe(character) or nil,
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

-- The character is dead (runner.dead): what a player sees then. alive = false, dead =
-- {ticks_to_respawn (game ticks; they pass only while a command such as wait runs),
-- respawn_position, corpses = [{name, position, surface, tick_of_death, items, distance (from
-- the respawn point)}]}: a player sees their corpse on the map; it holds what the character
-- carried, and mining it gives the items back. position: the player's (where they died), or the
-- respawn point when there is no player (the test server).
function observe.dead_self(player, dead, corpses, respawn)
  local pos = respawn
  if player ~= nil and player.valid then
    local ok, p = pcall(function() return player.position end)
    if ok and p then pos = p end
  end
  for _, c in ipairs(corpses) do
    c.distance = math.floor(geom.distance(respawn, c.position) * 10 + 0.5) / 10
  end
  return {
    alive = false,
    health = 0,
    position = {x = pos.x, y = pos.y},
    dead = {ticks_to_respawn = dead.ticks_to_respawn, respawn_position = respawn,
            corpses = corpses},
    inventory = {},
    crafting_queue = {},
    tick = game.tick,
  }
end

observe.MAX_RADIUS = 64
observe.PER_TYPE_CAP = 30   -- non-resource entities listed per type
observe.NEAREST_N = 10      -- trees / rocks listed (the rest only counted)
observe.MAX_PATCHES = 20    -- resource patches listed
observe.MAX_BYTES = 8000    -- the JSON reply stays under ~8 KB
observe.MAX_TYPES = 32      -- entries in a scan's `types` filter
-- Left out unless `types` asks for them: stumps and other corpses, items lying on the ground.
observe.HIDDEN_TYPES = {corpse = true, ["item-entity"] = true}

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function pos_of(p) return {x = r2(p.x), y = r2(p.y)} end

local known_types = nil

-- The entity types the game knows (for validating `types`); nil when it can't tell.
function observe.known_entity_types()
  if known_types == nil then
    local ok, protos = pcall(function() return prototypes.entity end)
    if not ok or protos == nil then return nil end
    known_types = {}
    for _, p in pairs(protos) do known_types[p.type] = true end
  end
  return known_types
end

-- Resource tiles -> patches: tiles of one resource name connected through edges or corners.
local function patches_of(tiles_by_name, dist)
  local patches = {}
  for name, tiles in pairs(tiles_by_name) do
    local seen = {}
    for key, t in pairs(tiles) do
      if not seen[key] then
        seen[key] = true
        local patch = {name = name, tiles = 0, amount = 0, minx = t.tx, miny = t.ty,
                       maxx = t.tx, maxy = t.ty, nearest_d = nil, nearest = nil}
        local stack = {t}
        while #stack > 0 do
          local cur = table.remove(stack)
          patch.tiles = patch.tiles + 1
          patch.amount = patch.amount + (cur.amount or 0)  -- audit: R
          if cur.tx < patch.minx then patch.minx = cur.tx end
          if cur.ty < patch.miny then patch.miny = cur.ty end
          if cur.tx > patch.maxx then patch.maxx = cur.tx end
          if cur.ty > patch.maxy then patch.maxy = cur.ty end
          if patch.nearest_d == nil or cur.d < patch.nearest_d then
            patch.nearest_d, patch.nearest = cur.d, cur.position
          end
          for dx = -1, 1 do
            for dy = -1, 1 do
              local k = (cur.tx + dx) .. "," .. (cur.ty + dy)
              local n = tiles[k]
              if n and not seen[k] then
                seen[k] = true
                stack[#stack + 1] = n
              end
            end
          end
        end
        patches[#patches + 1] = patch
      end
    end
  end
  table.sort(patches, function(a, b) return a.nearest_d < b.nearest_d end)
  local out = {}
  for _, p in ipairs(patches) do
    out[#out + 1] = {
      name = p.name, tiles = p.tiles, amount = p.amount,
      bbox = {left_top = {x = p.minx, y = p.miny},
              right_bottom = {x = p.maxx + 1, y = p.maxy + 1}},
      nearest = {position = pos_of(p.nearest), distance = r1(p.nearest_d)},
    }
    dist[out[#out]] = p.nearest_d
  end
  return out
end

local function nearest_list(found, n, dist)
  table.sort(found, function(a, b) return a.d < b.d end)
  local out = {}
  for i = 1, math.min(#found, n) do
    local e = found[i].e
    out[#out + 1] = {name = e.name, position = pos_of(e.position), distance = r1(found[i].d)}
    dist[out[#out]] = found[i].d
  end
  return {count = #found, nearest = out}
end

local function json_size(t)
  return #helpers.table_to_json(t)
end

-- Drop the farthest items across the scan's lists until the JSON fits in MAX_BYTES.
-- dist: list item -> its unrounded distance (the farthest goes first).
local function fit(out, dist)
  local size = json_size(out)
  if size <= observe.MAX_BYTES then return end
  out.truncated = true
  local lists = {}
  for _, l in ipairs({out.entities, out.resources, out.trees and out.trees.nearest,
                      out.rocks and out.rocks.nearest}) do
    if l then lists[#lists + 1] = l end
  end
  size = json_size(out)
  while size > observe.MAX_BYTES do
    local items = 0
    for _, l in ipairs(lists) do items = items + #l end
    if items == 0 then return end
    local per_item = size / items
    local n = math.max(1, math.ceil((size - observe.MAX_BYTES) / per_item))
    for _ = 1, n do
      local far, far_d = nil, -1
      for _, l in ipairs(lists) do
        local last = l[#l]
        if last and dist[last] > far_d then far, far_d = l, dist[last] end
      end
      if far == nil then break end
      far[#far] = nil
    end
    size = json_size(out)
  end
end

-- What is within `radius` tiles of `centre` (a LuaEntity: the character), the centre left out.
-- `types` (optional list of entity types) limits the scan to those types, and is the way to ask
-- for corpses (stumps) and items on the ground, which are otherwise left out.
--   resources: patches {name, tiles, amount, bbox (tile edges), nearest {position, distance}},
--              nearest first (only the part of a patch within the radius is counted);
--   entities:  everything else, nearest first, at most PER_TYPE_CAP per type
--              ({unit_number?, name, type, position, distance}); entity_counts has the total
--              found per type, so a capped type shows how many there are;
--   trees / rocks (simple-entity): {count, nearest = up to NEAREST_N {name, position, distance}}.
-- radius is clamped to MAX_RADIUS. The JSON stays under MAX_BYTES: the farthest items are dropped
-- and `truncated` = true says so. Only what the character's force can see (honesty.sight: its own
-- buildings, anything else in a charted chunk); uncharted_chunks (when not 0) counts the chunks
-- touching the circle that are not charted.
function observe.scan(centre, radius, types)
  if radius > observe.MAX_RADIUS then radius = observe.MAX_RADIUS end
  local p = centre.position
  local sight = honesty.sight(centre.force, centre.surface)
  local filter = {position = p, radius = radius}
  local wanted = nil
  if types then
    filter.type = types
    wanted = {}
    for _, t in ipairs(types) do wanted[t] = true end
  end
  local tiles_by_name, trees, rocks, by_type, counts = {}, {}, {}, {}, {}
  local dist = {}
  for _, e in pairs(centre.surface.find_entities_filtered(filter)) do
    if e.valid and e ~= centre and sight.entity(e) then
      local t = e.type
      local d = geom.distance(p, e.position)
      if t == "resource" then
        local tiles = tiles_by_name[e.name]
        if tiles == nil then tiles = {}; tiles_by_name[e.name] = tiles end
        local tx, ty = math.floor(e.position.x), math.floor(e.position.y)
        tiles[tx .. "," .. ty] = {tx = tx, ty = ty, amount = e.amount, d = d,
                                  position = {x = e.position.x, y = e.position.y}}
      elseif t == "tree" then
        trees[#trees + 1] = {e = e, d = d}
      elseif t == "simple-entity" then
        rocks[#rocks + 1] = {e = e, d = d}
      elseif wanted or not observe.HIDDEN_TYPES[t] then
        local l = by_type[t]
        if l == nil then l = {}; by_type[t] = l end
        l[#l + 1] = {e = e, d = d}
        counts[t] = (counts[t] or 0) + 1
      end
    end
  end

  local entities = {}
  for _, l in pairs(by_type) do
    table.sort(l, function(a, b) return a.d < b.d end)
    for i = 1, math.min(#l, observe.PER_TYPE_CAP) do entities[#entities + 1] = l[i] end
  end
  table.sort(entities, function(a, b) return a.d < b.d end)
  for i, f in ipairs(entities) do
    local e = f.e
    entities[i] = {unit_number = e.unit_number, name = e.name, type = e.type,
                   position = pos_of(e.position), distance = r1(f.d)}
    dist[entities[i]] = f.d
  end

  local out = {radius = radius, tick = game.tick, position = pos_of(p),
               entities = entities, entity_counts = counts}
  if wanted == nil or wanted.resource then
    local patches = patches_of(tiles_by_name, dist)
    if #patches > observe.MAX_PATCHES then
      out.resource_patches_total = #patches
      for i = #patches, observe.MAX_PATCHES + 1, -1 do patches[i] = nil end
    end
    out.resources = patches
  end
  if wanted == nil or wanted.tree then out.trees = nearest_list(trees, observe.NEAREST_N, dist) end
  if wanted == nil or wanted["simple-entity"] then
    out.rocks = nearest_list(rocks, observe.NEAREST_N, dist)
  end
  if types then out.types = types end
  local C = honesty.CHUNK
  local hidden = honesty.charted_area(centre.force, centre.surface,
    {x1 = p.x - radius, y1 = p.y - radius, x2 = p.x + radius, y2 = p.y + radius},
    function(cx, cy)  -- the chunk's square touches the circle
      local box = {left_top = {x = cx * C, y = cy * C},
                   right_bottom = {x = cx * C + C, y = cy * C + C}}
      return honesty.box_distance(p, box) <= radius
    end, sight).uncharted
  if hidden > 0 then out.uncharted_chunks = hidden end

  fit(out, dist)
  return out
end

---------------------------------------------------------------------------- research

observe.MAX_AVAILABLE = 40 -- technologies listed as researchable now (the rest only counted)

local function tech_cost(tech)
  local tr = honesty.research_trigger(tech)
  if tr ~= nil then return nil, honesty.trigger_text(tr) end
  local packs = {}
  for _, ing in pairs(tech.research_unit_ingredients or {}) do packs[ing.name] = ing.amount end
  local ok, count = pcall(function() return tech.research_unit_count end)
  return {packs = packs, count = ok and count or nil,
          seconds_per_unit = r2((tech.research_unit_energy or 0) / 60)}, nil
end

local function tech_brief(tech)
  local cost, trigger = tech_cost(tech)
  return {name = tech.name, cost = cost, trigger = trigger}
end

-- One technology in detail for `force`: cost or trigger, researched, enabled, prerequisites (with
-- researched flags), the recipes it unlocks. nil, why for an unknown name.
function observe.technology(force, name)
  local ok, t = pcall(function() return force.technologies[name] end)
  if not ok or t == nil then return nil, "unknown technology " .. tostring(name) end
  local d = tech_brief(t)
  d.researched = t.researched  -- audit: R
  d.enabled = t.enabled  -- audit: R
  d.prerequisites = {}
  local names = {}
  for pname in pairs(t.prerequisites or {}) do names[#names + 1] = pname end
  table.sort(names)
  for _, pname in ipairs(names) do
    d.prerequisites[#d.prerequisites + 1] = {name = pname,
                                             researched = t.prerequisites[pname].researched}
  end
  d.unlocks = {}
  local oke, effects = pcall(function() return t.prototype.effects end)
  for _, e in pairs(oke and effects or {}) do
    if e.type == "unlock-recipe" and e.recipe then d.unlocks[#d.unlocks + 1] = e.recipe end
  end
  return d
end

-- What a player sees in the technology screen, kept small: the current research and its progress
-- (0..1), the queue, and the technologies researchable now (enabled, not hidden, not researched,
-- every prerequisite researched; trigger technologies say what completes them instead of a cost),
-- sorted by name, at most MAX_AVAILABLE (available_total counts all). With `name`: that
-- technology in detail too (researched, prerequisites with researched flags, cost or trigger, the
-- recipes it unlocks). nil, why for an unknown name.
function observe.research(force, name)
  local out = {queue = {}, available = {}}
  local cur = force.current_research
  if cur ~= nil then
    out.current = cur.name
    local ok, p = pcall(function() return force.research_progress end)
    out.progress = ok and p and r2(p) or 0
  end
  local okq, q = pcall(function() return force.research_queue end)
  for _, t in pairs(okq and q or {}) do out.queue[#out.queue + 1] = t.name end
  local avail, researched = {}, 0
  for tname, t in pairs(force.technologies) do
    if t.researched then
      researched = researched + 1
    elseif t.enabled then
      local okh, hidden = pcall(function() return t.prototype.hidden end)
      local ready = not (okh and hidden == true)
      for _, p in pairs(t.prerequisites or {}) do
        if not p.researched then ready = false end
      end
      if ready then avail[#avail + 1] = tname end
    end
  end
  table.sort(avail)
  out.available_total = #avail
  out.researched_count = researched
  for i = 1, math.min(#avail, observe.MAX_AVAILABLE) do
    out.available[i] = tech_brief(force.technologies[avail[i]])
  end
  if name ~= nil then
    local d, why = observe.technology(force, name)
    if d == nil then return nil, why end
    out.technology = d
  end
  out.tick = game.tick
  return out
end

---------------------------------------------------------------------------- entity detail

-- pcall'd read: nil when the field doesn't exist for this entity / prototype.
local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

-- A name from a string, a prototype ({name = "coal"}) or an ID-with-quality pair ({name =
-- LuaItemPrototype, quality = ...}: LuaBurner.currently_burning on 2.1.25, measured).
local function name_of(v)
  if v == nil then return nil end
  if type(v) == "string" then return v end
  local n = get(function() return v.name end)
  if type(n) == "string" then return n end
  if n ~= nil then
    local nn = get(function() return n.name end)
    if type(nn) == "string" then return nn end
  end
  return nil
end

local direction_names = nil
local function direction_name(v)
  if v == nil then return nil end
  if direction_names == nil then
    direction_names = {}
    for k, n in pairs(defines.direction) do direction_names[n] = k end
  end
  return direction_names[v] or v
end

local status_names = nil
function observe.status_name(v)
  if v == nil then return nil end
  if status_names == nil then
    status_names = {}
    for k, n in pairs(defines.entity_status or {}) do status_names[n] = k end
  end
  return status_names[v] or tostring(v)
end

-- {class = {item = count}}: the building's inventories by the classes insert / take use (fuel,
-- input, output, chest, ammo, trash).
function observe.contents(entity)
  local out = {}
  for _, e in ipairs(honesty.entity_inventories(entity)) do
    for _, it in pairs(e.inventory.get_contents()) do
      local t = out[e.class] or {}
      local key = item_key(it.name, it.quality)
      t[key] = (t[key] or 0) + it.count
      out[e.class] = t
    end
  end
  return out
end

local function brief(e)
  if e == nil or not e.valid then return nil end
  return {name = e.name, unit_number = e.unit_number, position = pos_of(e.position)}
end

-- What a player sees hovering over / opening `entity` (the character's force only gets
-- inventories: a player can't open another force's buildings). Every field is read only when the
-- entity has it; absent fields are left out. Small: no lists longer than the entity's own
-- inventories / fluid boxes.
function observe.entity(character, e)
  local out = {name = e.name, type = e.type, unit_number = e.unit_number,
               position = pos_of(e.position),
               distance = r1(geom.distance(character.position, e.position)),
               tick = game.tick}
  local ours = e.force == character.force
  if not ours then out.force = name_of(e.force) end
  out.direction = direction_name(get(function() return e.direction end))  -- audit: R
  out.health = get(function() return e.health end)  -- audit: R
  out.max_health = get(function() return e.max_health end)
  -- (not `status`: the companion's results use that key for the call's own outcome)
  out.entity_status = observe.status_name(get(function() return e.status end))
  local recipe = get(function() return e.get_recipe() end)
  if recipe ~= nil then out.recipe = recipe.name end
  if out.recipe == nil and e.type == "furnace" then
    out.previous_recipe = name_of(get(function() return e.previous_recipe end))
  end
  local cp = get(function() return e.crafting_progress end)
  if cp ~= nil then out.crafting_progress = r2(cp) end  -- audit: R
  out.products_finished = get(function() return e.products_finished end)
  if e.type == "mining-drill" then
    out.mining_progress = r2(get(function() return e.mining_progress end) or 0)  -- audit: R
    local mt = get(function() return e.mining_target end)
    if mt ~= nil and mt.valid then
      out.mining_target = {name = mt.name, position = pos_of(mt.position), amount = mt.amount}
    end
  end
  local drop = get(function() return e.drop_position end)
  if drop ~= nil then
    out.drop_position = pos_of(drop)
    out.drop_target = brief(get(function() return e.drop_target end))
  end
  if e.type == "inserter" then
    local pick = get(function() return e.pickup_position end)
    if pick ~= nil then out.pickup_position = pos_of(pick) end
    out.pickup_target = brief(get(function() return e.pickup_target end))
    local held = get(function() return e.held_stack end)
    if held ~= nil and held.valid_for_read then out.held = {[held.name] = held.count} end
  end
  local burner = get(function() return e.burner end)
  if burner ~= nil then
    out.burner = {burning = name_of(get(function() return burner.currently_burning end)),
                  remaining_mj = r2((get(function() return burner.remaining_burning_fuel end)
                                     or 0) / 1e6)}
  end
  local energy = get(function() return e.energy end)
  if energy ~= nil then out.energy_kj = r1(energy / 1000) end
  local fluids = get(function() return e.get_fluid_contents() end)
  if fluids ~= nil and next(fluids) ~= nil then
    out.fluids = {}
    for k, v in pairs(fluids) do out.fluids[k] = r1(v) end
  end
  if e.type == "transport-belt" or e.type == "underground-belt" or e.type == "splitter" then
    local items = {}
    local n = get(function() return e.get_max_transport_line_index() end) or 0
    for i = 1, n do
      local line = get(function() return e.get_transport_line(i) end)
      for _, it in pairs(line and get(function() return line.get_contents() end) or {}) do
        items[it.name] = (items[it.name] or 0) + it.count
      end
    end
    out.on_belt = items
  end
  if ours then
    out.inventories = observe.contents(e)
    out.settings = get(function() return building_settings.read(e) end)
  end
  return out
end

---------------------------------------------------------------------------- game data

observe.MAX_MADE_IN = 12
observe.MAX_MADE_BY = 8

local function sorted_keys(t)
  local out = {}
  for k, v in pairs(t or {}) do
    if type(k) == "string" and v then out[#out + 1] = k
    elseif type(v) == "string" then out[#out + 1] = v end
  end
  table.sort(out)
  return out
end

-- Module facts (the machine window's and Factoriopedia's): a recipe's productivity flag (true
-- only: the absent field is false), a machine's allowed effects, a module's effects.
local function allows_productivity(p)
  local eff = get(function() return p.allowed_effects end)
  if eff ~= nil and eff.productivity == true then return true end
  return nil
end

local function allowed_effects(p)
  local eff = get(function() return p.allowed_effects end)
  if eff == nil then return nil end
  return sorted_keys(eff)
end

local function module_facts(p, out)
  local fx = {}
  for k, v in pairs(get(function() return p.module_effects end) or {}) do
    if type(v) == "number" and v ~= 0 then fx[k] = math.floor(v * 1000 + 0.5) / 1000 end
  end
  out.module_effects = fx
  out.module_category = get(function() return p.category end)
  out.module_tier = get(function() return p.tier end)
end

local function amounts(list)
  local out = {}
  for _, p in pairs(list or {}) do
    local a = {type = p.type, name = p.name, amount = p.amount}
    if p.amount == nil then a.amount_min, a.amount_max = p.amount_min, p.amount_max end
    if p.probability ~= nil and p.probability < 1 then a.probability = p.probability end
    out[#out + 1] = a
  end
  return out
end

local function hidden(p)
  return get(function() return p.hidden end) == true
end

-- Machines (not hidden) whose crafting categories include one of `cats`, and the character.
local function made_in(cats)
  local names, seen = {}, {}
  for _, cat in ipairs(cats) do
    local found = get(function()
      return prototypes.get_entity_filtered{{filter = "crafting-category",
                                             crafting_category = cat}}
    end) or {}
    for name, p in pairs(found) do
      if not seen[name] and not hidden(p) then
        seen[name] = true
        names[#names + 1] = name
      end
    end
  end
  table.sort(names)
  local out = {}
  for i = 1, math.min(#names, observe.MAX_MADE_IN) do out[i] = names[i] end
  return out
end

-- A recipe as a player reads it in the crafting menu / Factoriopedia; nil, why when unknown.
function observe.recipe_data(force, character, name)
  local p = get(function() return prototypes.recipe[name] end)
  if p == nil then return nil, "unknown recipe " .. tostring(name) end
  local cats = {}
  for _, c in pairs(get(function() return p.categories end) or {}) do cats[#cats + 1] = c end
  local fr = get(function() return force.recipes[name] end)
  local hand = false
  local ccats = character and get(function() return character.prototype.crafting_categories end)
                or {}
  for _, c in ipairs(cats) do if ccats[c] then hand = true end end
  if get(function() return p.hidden_from_player_crafting end) == true or hidden(p) then
    hand = false
  end
  return {name = name, kind = "recipe", seconds = p.energy, categories = cats,
          ingredients = amounts(p.ingredients), products = amounts(p.products),
          enabled = fr ~= nil and fr.enabled == true, hand_craftable = hand,
          hidden = hidden(p) or nil, made_in = made_in(cats),
          allow_productivity = allows_productivity(p)}
end

-- An item's player-relevant fields; nil, why when unknown.
function observe.item_data(name)
  local p = get(function() return prototypes.item[name] end)
  if p == nil then return nil, "unknown item " .. tostring(name) end
  local out = {name = name, kind = "item", type = p.type, stack_size = p.stack_size,
               place_result = name_of(get(function() return p.place_result end)),
               subgroup = name_of(get(function() return p.subgroup end)),
               group = name_of(get(function() return p.group end))}
  if p.type == "module" then module_facts(p, out) end
  local fv = get(function() return p.fuel_value end) or 0
  if fv > 0 then
    out.fuel_value_mj = r2(fv / 1e6)
    out.fuel_categories = get(function() return p.fuel_categories end)
    out.burnt_result = name_of(get(function() return p.burnt_result end))
  end
  local by = get(function()
    return prototypes.get_recipe_filtered{{filter = "has-product-item",
                                           elem_filters = {{filter = "name", name = name}}}}
  end) or {}
  local names = {}
  for rname, r in pairs(by) do
    if not hidden(r) then names[#names + 1] = rname end
  end
  table.sort(names)
  out.made_by = {}
  for i = 1, math.min(#names, observe.MAX_MADE_BY) do out.made_by[i] = names[i] end
  return out
end

local function box_of(b)
  if b == nil then return nil end
  return {left_top = pos_of(b.left_top), right_bottom = pos_of(b.right_bottom)}
end

local function energy_source(p)
  if get(function() return p.burner_prototype end) then return "burner" end
  if get(function() return p.electric_energy_source_prototype end) then return "electric" end
  if get(function() return p.heat_energy_source_prototype end) then return "heat" end
  if get(function() return p.fluid_energy_source_prototype end) then return "fluid" end
  if get(function() return p.void_energy_source_prototype end) then return "void" end
  return nil
end

-- The longest underground run: underground belts (max_underground_distance) and pipe-to-ground
-- (its underground pipe connection's max_underground_distance; 2.1.25: 10).
local function underground_distance(p)
  if p.type == "underground-belt" then
    return get(function() return p.max_underground_distance end)
  end
  if p.type ~= "pipe-to-ground" then return nil end
  local best = nil
  for _, fb in pairs(get(function() return p.fluidbox_prototypes end) or {}) do
    for _, pc in pairs(fb.pipe_connections or {}) do
      if pc.connection_type == "underground" and pc.max_underground_distance then
        best = math.max(best or 0, pc.max_underground_distance)
      end
    end
  end
  return best
end

-- A drill's drop or an inserter's pickup / drop vector, relative to the entity's centre, for each
-- direction the entity can face. The prototype gives it facing north; facing east, south, west
-- it turns clockwise by 90 degrees each step. Measured on 2.1.25 (test server): a burner drill
-- at (24, 24) drops at (23.65, 22.7) north, (25.3, 23.65) east, (24.35, 25.3) south, (22.7,
-- 24.35) west; an inserter at (3.5, 4.5) facing north picks up at (3.5, 3.5) and drops at
-- (3.5, 5.7), facing east picks up at (6.5, 4.5) and drops at (4.3, 4.5): an inserter's
-- direction is the side it picks up from.
local function offsets_by_direction(v)
  if v == nil then return nil end
  local x, y = v.x or v[1], v.y or v[2]
  if x == nil or y == nil then return nil end
  local function p(a, b) return {x = (a == 0) and 0 or a, y = (b == 0) and 0 or b} end
  return {north = p(x, y), east = p(-y, x), south = p(-x, -y), west = p(y, -x)}
end

-- An entity (building) prototype's player-relevant fields; nil, why when unknown.
function observe.entity_data(name)
  local p = get(function() return prototypes.entity[name] end)
  if p == nil then return nil, "unknown entity " .. tostring(name) end
  local out = {name = name, kind = "entity", type = p.type,
               size = {p.tile_width, p.tile_height},
               collision_box = box_of(p.collision_box),
               max_health = get(function() return p.get_max_health() end)
                            or get(function() return p.max_health end),
               energy_source = energy_source(p)}
  local cats = get(function() return p.crafting_categories end)
  if cats ~= nil then
    out.crafting_categories = sorted_keys(cats)
    out.crafting_speed = get(function() return p.get_crafting_speed() end)
  end
  local ms = get(function() return p.mining_speed end)
  if ms ~= nil then
    out.mining_speed = ms
    out.resource_categories = sorted_keys(get(function() return p.resource_categories end))
    out.mining_area_radius = get(function() return p.mining_drill_radius end)
    out.drop_offset = offsets_by_direction(get(function() return p.vector_to_place_result end))
  end
  if p.type == "inserter" then
    out.drop_offset = offsets_by_direction(get(function() return p.inserter_drop_position end))
    out.pickup_offset =
      offsets_by_direction(get(function() return p.inserter_pickup_position end))
  end
  if out.energy_source == "burner" then
    out.fuel_categories = sorted_keys(get(function() return p.burner_prototype.fuel_categories end))
  end
  local eu = get(function() return p.energy_usage end)
  if eu ~= nil and eu > 0 then out.energy_usage_kw = r1(eu * 60 / 1000) end
  local mods = get(function() return p.module_inventory_size end)
  if mods ~= nil and mods > 0 then
    out.module_slots = mods
    out.allowed_effects = allowed_effects(p)
  end
  out.max_underground_distance = underground_distance(p)
  if p.type == "electric-pole" then
    out.wire_reach = get(function() return p.get_max_wire_distance() end)
    out.supply_area_distance = get(function() return p.get_supply_area_distance() end)
  end
  local bs = get(function() return p.belt_speed end)
  if bs ~= nil then out.belt_items_per_s = r2(bs * 480) end
  local items = {}
  for _, it in pairs(get(function() return p.items_to_place_this end) or {}) do
    items[#items + 1] = name_of(it)
  end
  if #items > 0 then out.placed_by = items end
  return out
end

-- ap_data: exactly one of recipe / item / entity / technology.
function observe.data(force, character, args)
  local which, n = nil, 0
  for _, k in ipairs({"recipe", "item", "entity", "technology"}) do
    if args[k] ~= nil then which, n = k, n + 1 end
  end
  if n ~= 1 then return nil, "give exactly one of recipe, item, entity, technology (a name)" end
  local name = args[which]
  if type(name) ~= "string" or name == "" then return nil, which .. " must be a name" end
  local out, why
  if which == "recipe" then out, why = observe.recipe_data(force, character, name)
  elseif which == "item" then out, why = observe.item_data(name)
  elseif which == "entity" then out, why = observe.entity_data(name)
  else
    out, why = observe.technology(force, name)
    if out then out.kind = "technology" end
  end
  if out == nil then return nil, why end
  out.tick = game.tick
  return out
end

---------------------------------------------------------------------------- production

observe.MAX_PRODUCTION_NAMES = 20
-- seconds -> defines.flow_precision_index name (the production window's 1 m / 10 m / 1 h tabs)
observe.PRECISION = {[60] = "one_minute", [600] = "ten_minutes", [3600] = "one_hour"}

-- Production and consumption of `items` (and `fluids`) by the character's force on its surface,
-- as the production statistics window (P) shows: per minute averaged over the last `seconds`
-- (60 / 600 / 3600), how many in that window, and totals since the map started.
-- LuaFlowStatistics (force.get_item_production_statistics(surface)) on 2.1.25, measured: 10
-- plates smelted within the last minute read get_flow_count{name, category = "input"
-- (produced) | "output" (consumed), precision_index} = 10 (one_minute), 1 (ten_minutes), 0.1667
-- (one_hour): items PER MINUTE averaged over the window; with count = true it is the number in
-- the window (10 for all three); get_input_count / get_output_count are the totals.
function observe.production(character, items, fluids, seconds, on_surface)
  local force, surface = character.force, on_surface or character.surface
  local idx = defines.flow_precision_index[observe.PRECISION[seconds]]
  local function read(stats, name)
    local function flow(cat, count)
      return get(function()
        return stats.get_flow_count{name = name, category = cat, precision_index = idx,
                                    count = count}
      end) or 0
    end
    return {produced_per_min = r2(flow("input", false)),
            consumed_per_min = r2(flow("output", false)),
            produced = r2(flow("input", true)), consumed = r2(flow("output", true)),
            produced_total = get(function() return stats.get_input_count(name) end) or 0,
            consumed_total = get(function() return stats.get_output_count(name) end) or 0}
  end
  local out = {seconds = seconds, surface = surface.name, tick = game.tick}
  if items and #items > 0 then
    local stats = force.get_item_production_statistics(surface)
    out.items = {}
    for _, n in ipairs(items) do out.items[n] = read(stats, n) end
  end
  if fluids and #fluids > 0 then
    local stats = force.get_fluid_production_statistics(surface)
    out.fluids = {}
    for _, n in ipairs(fluids) do out.fluids[n] = read(stats, n) end
  end
  return out
end

---------------------------------------------------------------------------- prototype dump

-- ap_dump {what = "prototypes", part?}: the player-relevant facts of every recipe, item, placeable
-- entity and technology, for the companion's planning tools (GameData) and the committed snapshot
-- (companion/tests/data/game-2.1.25.json). Hidden recipes (2.1.25 + Space Age: the 321 recycling
-- recipes of 662) and hidden items are left out; entities are the ones an item places, and the
-- character. Records go
-- in a fixed order (recipes, items, entities, technologies, each by name) and are packed into
-- parts of at most DUMP_PART_BYTES of JSON (a 3 MB reply came through RCON whole on 2.1.25,
-- measured; parts keep each reply, and the tick it is built in, small). Reads prototypes and the
-- force's recipe / technology flags only.
observe.DUMP_PART_BYTES = 100000

local DIR_KEYS = {"north", "east", "south", "west"}

local function xy(v)
  if v == nil then return nil end
  return {x = v.x or v[1], y = v.y or v[2]}
end

local function list_of(t)
  local out = {}
  for _, v in pairs(t or {}) do out[#out + 1] = v end
  return out
end

local function dump_recipe(force, hand_cats, p)
  local cats = list_of(get(function() return p.categories end))
  table.sort(cats)
  local hand = false
  for _, c in ipairs(cats) do if hand_cats[c] then hand = true end end
  if get(function() return p.hidden_from_player_crafting end) == true then hand = false end
  local fr = get(function() return force.recipes[p.name] end)
  return {name = p.name, seconds = p.energy, categories = cats,
          ingredients = amounts(p.ingredients), products = amounts(p.products),
          enabled = fr ~= nil and fr.enabled == true, hand_craftable = hand,
          allow_productivity = allows_productivity(p)}
end

local function dump_item(p)
  local out = {name = p.name, type = p.type, stack_size = p.stack_size,
               place_result = name_of(get(function() return p.place_result end))}
  if p.type == "module" then module_facts(p, out) end
  local fv = get(function() return p.fuel_value end) or 0
  if fv > 0 then
    out.fuel_value_mj = fv / 1e6
    out.fuel_categories = list_of(get(function() return p.fuel_categories end))
    out.burnt_result = name_of(get(function() return p.burnt_result end))
  end
  return out
end

-- The emissions per minute of an entity at full load: what its energy source emits per joule
-- times its maximum energy use, plus any flat emissions_per_second. 2.1.25: assembling machine 2
-- 3, electric mining drill 10, boiler 30, stone furnace 2 (pollution).
local function emissions_per_minute(p, max_usage)
  local out = {}
  local src = get(function() return p.electric_energy_source_prototype end)
             or get(function() return p.burner_prototype end)
  local epj = src and get(function() return src.emissions_per_joule end) or {}
  for k, v in pairs(epj) do
    if v > 0 then out[k] = (out[k] or 0) + v * (max_usage or 0) * 3600 end
  end
  for k, v in pairs(get(function() return p.emissions_per_second end) or {}) do
    if v > 0 then out[k] = (out[k] or 0) + v * 60 end
  end
  if next(out) == nil then return nil end
  return out
end

local function dump_fluid_boxes(p)
  local out = {}
  for _, fb in pairs(get(function() return p.fluidbox_prototypes end) or {}) do
    local conns = {}
    for _, pc in pairs(fb.pipe_connections or {}) do
      local per_dir = {}
      for i, pos in pairs(pc.positions or {}) do
        if DIR_KEYS[i] then per_dir[DIR_KEYS[i]] = xy(pos) end
      end
      conns[#conns + 1] = {type = pc.connection_type, flow = pc.flow_direction,
                           direction = direction_name(pc.direction), positions = per_dir,
                           max_underground_distance = pc.max_underground_distance}
    end
    out[#out + 1] = {production_type = fb.production_type,
                     filter = name_of(get(function() return fb.filter end)),
                     connections = conns}
  end
  if #out == 0 then return nil end
  return out
end

local function kw(j_per_tick)
  if j_per_tick == nil or j_per_tick <= 0 then return nil end
  return j_per_tick * 60 / 1000
end

local function dump_entity(p)
  local out = {name = p.name, type = p.type, size = {p.tile_width, p.tile_height},
               collision_box = box_of(get(function() return p.collision_box end)),
               energy_source = energy_source(p),
               fast_replaceable_group = get(function() return p.fast_replaceable_group end)}
  local cats = get(function() return p.crafting_categories end)
  if cats ~= nil then
    out.crafting_categories = sorted_keys(cats)
    out.crafting_speed = get(function() return p.get_crafting_speed() end)
  end
  local ms = get(function() return p.mining_speed end)
  if ms ~= nil then
    out.mining_speed = ms
    out.resource_categories = sorted_keys(get(function() return p.resource_categories end))
    out.mining_area_radius = get(function() return p.mining_drill_radius end)
    out.drop_offset = xy(get(function() return p.vector_to_place_result end))
  end
  if p.type == "inserter" then
    out.pickup_offset = xy(get(function() return p.inserter_pickup_position end))
    out.drop_offset = xy(get(function() return p.inserter_drop_position end))
    out.rotation_speed = get(function() return p.get_inserter_rotation_speed() end)
    out.extension_speed = get(function() return p.get_inserter_extension_speed() end)
    out.chases_belt_items = get(function() return p.inserter_chases_belt_items end)
    out.stack_size_bonus = get(function() return p.inserter_stack_size_bonus end)
  end
  local bs = get(function() return p.belt_speed end)
  if bs ~= nil then
    out.belt_speed = bs
    out.belt_items_per_s = bs * 480
  end
  out.max_underground_distance = underground_distance(p)
  if p.type == "electric-pole" then
    out.wire_reach = get(function() return p.get_max_wire_distance() end)
    out.supply_area_distance = get(function() return p.get_supply_area_distance() end)
  end
  local max_usage = get(function() return p.get_max_energy_usage() end)
  out.energy_usage_kw = kw(get(function() return p.energy_usage end))
  out.max_energy_usage_kw = kw(max_usage)
  local es = get(function() return p.electric_energy_source_prototype end)
  if es ~= nil then out.drain_kw = kw(get(function() return es.drain end)) end
  out.max_power_output_kw = kw(get(function() return p.get_max_power_output() end))
  local fu = get(function() return p.get_fluid_usage_per_tick() end)
  if fu ~= nil and fu > 0 then out.fluid_usage_per_s = fu * 60 end
  if p.type == "boiler" then
    out.target_temperature = get(function() return p.target_temperature end)
  end
  if p.type == "generator" then
    out.maximum_temperature = get(function() return p.maximum_temperature end)
  end
  local ps = get(function() return p.get_pumping_speed() end)
  if ps ~= nil and ps > 0 then out.pumping_speed_per_s = ps * 60 end
  if p.type == "lab" then
    out.researching_speed = get(function() return p.get_researching_speed() end)
    out.lab_inputs = list_of(get(function() return p.lab_inputs end))
  end
  out.emissions_per_minute = emissions_per_minute(p, max_usage)
  out.fluid_boxes = dump_fluid_boxes(p)
  local bp = get(function() return p.burner_prototype end)
  if bp ~= nil then
    out.fuel_categories = sorted_keys(get(function() return bp.fuel_categories end))
    out.burner_effectivity = get(function() return bp.effectivity end)
  end
  local mods = get(function() return p.module_inventory_size end)
  if mods ~= nil and mods > 0 then
    out.module_slots = mods
    out.allowed_effects = allowed_effects(p)
  end
  if p.type == "character" then
    out.main_inventory_size = get(function()
      return p.get_inventory_size(defines.inventory.character_main)
    end)
    out.build_distance = get(function() return p.build_distance end)
    out.reach_distance = get(function() return p.reach_distance end)
    out.reach_resource_distance = get(function() return p.reach_resource_distance end)
    out.running_speed = get(function() return p.running_speed end)
  end
  local items = {}
  for _, it in pairs(get(function() return p.items_to_place_this end) or {}) do
    items[#items + 1] = name_of(it)
  end
  out.placed_by = items
  return out
end

local function dump_technology(force, p)
  local pre = sorted_keys(get(function() return p.prerequisites end))
  local unlocks = {}
  for _, e in pairs(get(function() return p.effects end) or {}) do
    if e.type == "unlock-recipe" and e.recipe then unlocks[#unlocks + 1] = e.recipe end
  end
  local ft = get(function() return force.technologies[p.name] end)
  local out = {name = p.name, prerequisites = pre, unlocks = unlocks,
               enabled = get(function() return p.enabled end) ~= false,
               researched = ft ~= nil and ft.researched == true}
  local tr = get(function() return p.research_trigger end)
  if tr ~= nil then
    out.trigger = {type = tr.type, item = name_of(tr.item), count = tr.count,
                   text = honesty.trigger_text(tr)}
  else
    local packs = {}
    for _, ing in pairs(get(function() return p.research_unit_ingredients end) or {}) do
      packs[ing.name] = ing.amount
    end
    out.unit = {count = get(function() return p.research_unit_count end),
                count_formula = get(function() return p.research_unit_count_formula end),
                seconds = (get(function() return p.research_unit_energy end) or 0) / 60,
                packs = packs}
  end
  return out
end

local function sorted_protos(t, keep)
  local names = {}
  for name, p in pairs(t or {}) do
    if keep(p) then names[#names + 1] = name end
  end
  table.sort(names)
  local out = {}
  for i, n in ipairs(names) do out[i] = t[n] end
  return out
end

-- What an item places, and the character (its reach, inventory size, speed, crafting categories).
local function placeable(p)
  if p.name == "character" then return true end
  if hidden(p) then return false end
  local items = get(function() return p.items_to_place_this end)
  return items ~= nil and next(items) ~= nil
end

-- Every record, in the dump's fixed order: {section, record}.
local function dump_records(force)
  local hand_cats = get(function() return prototypes.entity["character"].crafting_categories end)
                    or {}
  local recs = {}
  local function add(section, list, fn)
    for _, p in ipairs(list) do recs[#recs + 1] = {section, fn(p)} end
  end
  local all = function() return true end
  add("recipes", sorted_protos(prototypes.recipe, function(p) return not hidden(p) end),
      function(p) return dump_recipe(force, hand_cats, p) end)
  add("items", sorted_protos(prototypes.item, function(p) return not hidden(p) end), dump_item)
  add("entities", sorted_protos(prototypes.entity, placeable), dump_entity)
  add("technologies", sorted_protos(get(function() return prototypes.technology end), all),
      function(p) return dump_technology(force, p) end)
  return recs
end

-- Part `part` (1-based) of the dump: {what, part, parts, counts, game_version, recipes, items,
-- entities, technologies} (each a list of records); nil, why for a part out of range.
function observe.dump(force, part)
  local recs = dump_records(force)
  local parts, size = {{}}, 0
  for _, r in ipairs(recs) do
    local n = json_size(r[2]) + 1
    if size > 0 and size + n > observe.DUMP_PART_BYTES then
      parts[#parts + 1] = {}
      size = 0
    end
    local cur = parts[#parts]
    cur[#cur + 1] = r
    size = size + n
  end
  if part < 1 or part > #parts then
    return nil, "part must be 1 to " .. #parts
  end
  local out = {what = "prototypes", part = part, parts = #parts,
               game_version = get(function() return script.active_mods["base"] end),
               recipes = {}, items = {}, entities = {}, technologies = {}, counts = {}}
  for _, r in ipairs(recs) do out.counts[r[1]] = (out.counts[r[1]] or 0) + 1 end
  for _, r in ipairs(parts[part]) do
    local l = out[r[1]]
    l[#l + 1] = r[2]
  end
  out.tick = game.tick
  return out
end

---------------------------------------------------------------------------- observation at scale

-- What a player sees of a whole factory without opening buildings one by one: alt-mode status
-- icons over an area (area_status), the electric network window of a pole (power), the map's
-- pollution overlay and enemy bases (pollution), the map's terrain (tiles: for the companion's
-- planning tools, not shown to Claude as is) and the machines' production counters (finished).
-- Reads only. Every reply stays under MAX_BYTES of JSON; lists are capped and say how many there
-- were.

observe.MAX_AREA_SIDE = 256     -- area_status: tiles per side
observe.MAX_PROBLEMS = 30       -- area_status: machines listed as problems
observe.MAX_RUNS = 20           -- area_status: belt runs listed
observe.MAX_NETWORKS = 10       -- power: electric networks listed
observe.MAX_FLOW_NAMES = 12     -- power: consumers / producers listed per network
observe.MAX_POLLUTION_RADIUS = 2048
observe.MAX_FINISHED = 80       -- finished: machines listed
observe.MAX_TILES_SIDE = 64     -- tiles: tiles per side
-- tiles: its JSON's cap. ap_tiles is read by the companion's planning tools, never shown to
-- Claude, and RCON carries a reply of any size in one packet: a dense 64 x 64 block (~2000
-- buildings) fits, where the 8 KB of MAX_BYTES had the companion split it down to 8 x 8 blocks
-- (docs/archive/superpowers/specs/2026-12-09-perf-results.md).
observe.MAX_TILES_BYTES = 1000000
observe.LACKS_CRAFTS = 2        -- lacks: what two crafts need, minus what is in the input
observe.BACKED_UP = 0.9         -- a belt lane at >= 90% of its capacity is backed up
-- A belt lane holds 4 items per tile (one per 0.25 of LuaTransportLine.line_length; 2.1.25, as
-- shown by a belt in the game; a script's insert_at can pack 5).
observe.ITEMS_PER_LANE_TILE = 4

local MACHINE_TYPES = {["assembling-machine"] = true, furnace = true, ["mining-drill"] = true,
                       lab = true, boiler = true, generator = true, ["offshore-pump"] = true,
                       reactor = true, ["rocket-silo"] = true, pump = true, radar = true,
                       beacon = true, ["burner-generator"] = true,
                       -- turrets: working (armed, with ammo; 2.1.25 measured) or no_ammo, as
                       -- alt-mode's no-ammo icon shows; a problem turret lists its ammo
                       ["ammo-turret"] = true, ["artillery-turret"] = true,
                       ["electric-turret"] = true, ["fluid-turret"] = true}
local FINE_STATUSES = {working = true, normal = true}
local BELT_TYPES = {"transport-belt", "underground-belt"}

-- Drop items from the ends of `lists` (each {list = t, total_key = k}), the longest first, until
-- the JSON of `out` fits in MAX_BYTES; `out.truncated` = true when anything went.
local function fit_lists(out, lists, limit)
  limit = limit or observe.MAX_BYTES
  local size = json_size(out)
  if size <= limit then return end
  out.truncated = true
  while size > limit do
    local longest = nil
    for _, l in ipairs(lists) do
      if #l > 0 and (longest == nil or #l > #longest) then longest = l end
    end
    if longest == nil then return end
    local n = math.max(1, math.floor(#longest / 8))
    for _ = 1, n do longest[#longest] = nil end
    size = json_size(out)
  end
end

local function recipe_name_of(e)
  local r = get(function() return e.get_recipe() end)
  local n = name_of(r)
  if n == nil and e.type == "furnace" then
    n = name_of(get(function() return e.previous_recipe end))
  end
  return n
end

-- What `e` (an assembling machine or furnace with a recipe) lacks for LACKS_CRAFTS crafts: recipe
-- ingredients times LACKS_CRAFTS minus what is in its input; nil when nothing.
local function lacks_of(e, recipe, input)
  local r = get(function() return prototypes.recipe[recipe] end)
  if r == nil then return nil end
  local out, any = {}, false
  for _, ing in pairs(r.ingredients or {}) do
    if ing.type ~= "fluid" then
      local short = (ing.amount or 0) * observe.LACKS_CRAFTS - ((input or {})[ing.name] or 0)
      if short > 0 then out[ing.name] = short; any = true end
    end
  end
  return any and out or nil
end

-- A lab missing packs: the current research's packs it has none of.
local function lab_lacks(force, input)
  local cur = get(function() return force.current_research end)
  if cur == nil then return nil end
  local out, any = {}, false
  for _, ing in pairs(get(function() return cur.research_unit_ingredients end) or {}) do
    if ((input or {})[ing.name] or 0) <= 0 then out[ing.name] = ing.amount; any = true end
  end
  return any and out or nil
end

local function lane_name(i) return (i % 2 == 1) and "left" or "right" end

-- The next belt of `b` in a run: an underground entrance's exit, else its one output when that
-- continues it (the output has `b` as its only input, or faces the same way: a belt side-loading
-- onto another belt ends its run there). nil at the run's end.
local function next_belt(b, in_set)
  if b.type == "underground-belt" and get(function() return b.belt_to_ground_type end) == "input" then
    local n = get(function() return b.underground_belt_neighbour end)
    if n and in_set[n.unit_number] then return n end
    return nil
  end
  local nb = get(function() return b.belt_neighbours end)
  local outs = nb and nb.outputs or {}
  if #outs ~= 1 then return nil end
  local o = outs[1]
  if o == nil or not o.valid or not in_set[o.unit_number] then return nil end
  local onb = get(function() return o.belt_neighbours end)
  local ins = onb and onb.inputs or {}
  if #ins <= 1 or o.direction == b.direction then return o end
  return nil
end

-- Belts and underground belts in the area as runs: chains of belts each feeding the next
-- (following belt_neighbours, and an underground entrance to its exit). Per run: first and last
-- tile, belts in it, items per lane (left / right as the belt moves), and state: backed_up when
-- both lanes hold >= BACKED_UP of their capacity (4 items per lane per tile of transport line),
-- empty when nothing is on it, else moving.
local function belt_runs(belts, keep_names)
  local in_set, has_prev, nexts = {}, {}, {}
  for _, b in ipairs(belts) do in_set[b.unit_number] = b end
  for _, b in ipairs(belts) do
    local n = next_belt(b, in_set)
    if n and not has_prev[n.unit_number] then
      nexts[b.unit_number] = n
      has_prev[n.unit_number] = true
    end
  end
  local seen, runs = {}, {}
  local function walk(head)
    local run = {belts = 0, lanes = {left = {}, right = {}}, cap = {left = 0, right = 0},
                 count = {left = 0, right = 0}}
    local b, last = head, head
    local slow, slow_speed = nil, nil
    while b and not seen[b.unit_number] do
      seen[b.unit_number] = true
      run.belts = run.belts + 1
      if keep_names then
        local sp = get(function() return b.prototype.belt_speed end)
        if slow == nil or (sp ~= nil and (slow_speed == nil or sp < slow_speed)) then
          slow, slow_speed = b.name, sp
        end
      end
      local n = get(function() return b.get_max_transport_line_index() end) or 0
      for i = 1, n do
        local line = get(function() return b.get_transport_line(i) end)
        if line then
          local lane = lane_name(i)
          run.cap[lane] = run.cap[lane] +
            (get(function() return line.line_length end) or 1) * observe.ITEMS_PER_LANE_TILE
          for _, it in pairs(get(function() return line.get_contents() end) or {}) do
            local key = item_key(it.name, it.quality)
            run.lanes[lane][key] = (run.lanes[lane][key] or 0) + it.count
            run.count[lane] = run.count[lane] + it.count
          end
        end
      end
      last = b
      b = nexts[b.unit_number]
    end
    local fill = {}
    for _, lane in ipairs({"left", "right"}) do
      fill[lane] = run.cap[lane] > 0 and r2(math.min(1, run.count[lane] / run.cap[lane])) or 0
    end
    local state = "moving"
    if run.count.left + run.count.right == 0 then state = "empty"
    elseif fill.left >= observe.BACKED_UP and fill.right >= observe.BACKED_UP then
      state = "backed_up"
    end
    runs[#runs + 1] = {state = state, from = pos_of(head.position), to = pos_of(last.position),
                       direction = direction_name(get(function() return last.direction end)),  -- audit: R
                       belts = run.belts, fill = fill,
                       items = {left = run.lanes.left, right = run.lanes.right}}
    if keep_names then runs[#runs].name = slow end
  end
  -- heads first (in a fixed order), then what is left: loops
  local order = {}
  for _, b in ipairs(belts) do order[#order + 1] = b end
  table.sort(order, function(a, b2)
    if a.position.y ~= b2.position.y then return a.position.y < b2.position.y end
    return a.position.x < b2.position.x
  end)
  for _, b in ipairs(order) do
    if not has_prev[b.unit_number] and not seen[b.unit_number] then walk(b) end
  end
  for _, b in ipairs(order) do
    if not seen[b.unit_number] then walk(b) end
  end
  return runs
end

local STATE_ORDER = {backed_up = 1, empty = 2, moving = 3}

-- For supply.lua (the same reads, shared).
observe._h = {get = get, r2 = r2, json_size = json_size, belt_runs = belt_runs,
              recipe_name_of = recipe_name_of, lacks_of = lacks_of, name_of = name_of,
              pos_of = pos_of}

-- ap_area_status: the force's buildings in `area` ({x1, y1, x2, y2}) as alt-mode shows them.
--   machines:  {name = {status = count}} for crafting machines, drills, labs, boilers, engines ...
--   problems:  machines not working (status other than working / normal), at most MAX_PROBLEMS:
--              {unit_number, name, position, status, recipe?, lacks? {item = n}, full?
--              {item = n}}; problems_total counts all;
--   inserters: {status = count};
--   belts:     {runs_total, backed_up, empty, moving} and runs (at most MAX_RUNS, backed up first,
--              then empty, then the longest): {state, from, to, direction, belts, fill {left,
--              right} (0..1), items {left = {item = n}, right = ...}};
--   contaminated: (only when there are some, at most 3) belt lines in the area that carry an item
--              no consumer along them takes, as contamination.lua found them (the belt_contaminated
--              alert's fields), confirmed by two passes.
--   damaged:   (only when there are some) turrets, walls and gates below full health
--              (damaged.summary): {count, worst = [{name, unit_number, position, health_pct}]}.
function observe.area_status(force, surface, area)
  local box = {{area.x1, area.y1}, {area.x2, area.y2}}
  local found = surface.find_entities_filtered{area = box, force = force}
  local machines, problems, inserters, belts = {}, {}, {}, {}
  for _, e in pairs(found) do
    if e.valid then
      local t = e.type
      if t == "inserter" then
        local st = observe.status_name(get(function() return e.status end)) or "unknown"
        inserters[st] = (inserters[st] or 0) + 1
      elseif t == "transport-belt" or t == "underground-belt" then
        belts[#belts + 1] = e
      elseif MACHINE_TYPES[t] then
        local st = observe.status_name(get(function() return e.status end)) or "unknown"
        local m = machines[e.name] or {}
        m[st] = (m[st] or 0) + 1
        machines[e.name] = m
        if not FINE_STATUSES[st] then
          local p = {unit_number = e.unit_number, name = e.name, position = pos_of(e.position),
                     status = st}
          local inv = observe.contents(e)
          if t == "assembling-machine" or t == "furnace" then
            p.recipe = recipe_name_of(e)
            if p.recipe then p.lacks = lacks_of(e, p.recipe, inv.input) end
          elseif t == "lab" then
            p.lacks = lab_lacks(force, inv.input)
          end
          if st == "full_output" and inv.output then p.full = inv.output end
          if inv.ammo then p.ammo = inv.ammo end
          problems[#problems + 1] = p
        end
      end
    end
  end
  table.sort(problems, function(a, b)
    if a.status ~= b.status then return a.status < b.status end
    if a.position.y ~= b.position.y then return a.position.y < b.position.y end
    return a.position.x < b.position.x
  end)
  local runs = belt_runs(belts)
  local belt_counts = {runs_total = #runs, backed_up = 0, empty = 0, moving = 0}
  for _, r in ipairs(runs) do belt_counts[r.state] = belt_counts[r.state] + 1 end
  table.sort(runs, function(a, b)
    if a.state ~= b.state then return STATE_ORDER[a.state] < STATE_ORDER[b.state] end
    if a.belts ~= b.belts then return a.belts > b.belts end
    if a.from.y ~= b.from.y then return a.from.y < b.from.y end
    return a.from.x < b.from.x
  end)
  local problems_total = #problems
  for i = #problems, observe.MAX_PROBLEMS + 1, -1 do problems[i] = nil end
  for i = #runs, observe.MAX_RUNS + 1, -1 do runs[i] = nil end
  local out = {area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2},
               machines = machines, problems = problems, problems_total = problems_total,
               inserters = inserters, belts = belt_counts, runs = runs, tick = game.tick}
  local contaminated = contamination.in_area(area)
  if #contaminated > 0 then out.contaminated = contaminated end
  out.damaged = damaged.summary(found)
  fit_lists(out, {problems, runs})
  return out
end

---------------------------------------------------------------------------- power

-- The electric network of `pole` (2.1.25, measured on the test server): pole.electric_network is
-- a LuaElectricSubNetwork (no flow figures); its parent_network (LuaElectricNetwork) has
-- flow_last_tick {maximum_consumption (what consumers asked for, J/tick), maximum_production
-- (what producers could give), total_transfer, consumption_satisfaction (0..1: 0.518 with 21
-- assembling machines 1 asking 28933 J/tick of one steam engine's 15000), accumulator_energy /
-- _capacity}. LuaEntity has no electric_network_satisfaction. pole.electric_network_statistics'
-- get_flow_count{name, category = "input" (consumers) | "output" (producers), precision_index}
-- is J per tick averaged over the window (3 working assembling machines 1: 3875 = 232.5 kW).
local function network_of(pole)
  local sub = get(function() return pole.electric_network end)
  return sub and get(function() return sub.parent_network end)
end

local function flow_watts(stats, names, category, idx)
  local out, total = {}, 0
  for name in pairs(names or {}) do
    local v = get(function()
      return stats.get_flow_count{name = name, category = category, precision_index = idx}
    end) or 0
    if v > 0 then
      out[#out + 1] = {name = name, watts = math.floor(v * 60 + 0.5)}
      total = total + v * 60
    end
  end
  table.sort(out, function(a, b)
    if a.watts ~= b.watts then return a.watts > b.watts end
    return a.name < b.name
  end)
  local listed = {}
  for i = 1, math.min(#out, observe.MAX_FLOW_NAMES) do listed[i] = out[i] end
  return listed, math.floor(total + 0.5), #out
end

-- One network as the electric network window (a pole's GUI) shows it.
function observe.network(pole, poles_count)
  local out = {network = get(function() return pole.electric_network_id end),
               pole = {unit_number = pole.unit_number, name = pole.name,
                       position = pos_of(pole.position)},
               poles = poles_count}
  local net = network_of(pole)
  local flow = net and get(function() return net.flow_last_tick end)
  if flow then
    out.satisfaction = r2(flow.consumption_satisfaction or 0)
    out.demand_w = math.floor((flow.maximum_consumption or 0) * 60 + 0.5)
    out.production_max_w = math.floor((flow.maximum_production or 0) * 60 + 0.5)
    out.transfer_w = math.floor((flow.total_transfer or 0) * 60 + 0.5)
    if (flow.accumulator_capacity or 0) > 0 then
      out.accumulators = {energy_mj = r2((flow.accumulator_energy or 0) / 1e6),
                          capacity_mj = r2(flow.accumulator_capacity / 1e6)}
    end
  end
  local stats = get(function() return pole.electric_network_statistics end)
  if stats then
    local idx = defines.flow_precision_index.one_minute
    local cons, cons_w, n_cons = flow_watts(stats, get(function() return stats.input_counts end),
                                            "input", idx)
    local prod, prod_w, n_prod = flow_watts(stats, get(function() return stats.output_counts end),
                                            "output", idx)
    out.minute = {consumption_w = cons_w, production_w = prod_w,
                  consumers = cons, producers = prod}
    if n_cons > #cons then out.minute.consumers_total = n_cons end
    if n_prod > #prod then out.minute.producers_total = n_prod end
  end
  return out
end

-- ap_power: with `pole`, that pole's network; else every network with a pole of `force` on
-- `surface`, the most demanding first, at most MAX_NETWORKS (networks_total counts all).
function observe.power(force, surface, pole)
  local by_id, order = {}, {}
  local poles = pole and {pole} or
                surface.find_entities_filtered{type = "electric-pole", force = force}
  for _, p in pairs(poles) do
    if p.valid then
      local id = get(function() return p.electric_network_id end) or ("pole" .. p.unit_number)
      local g = by_id[id]
      if g == nil then
        g = {pole = p, count = 0}
        by_id[id] = g
        order[#order + 1] = g
      end
      g.count = g.count + 1
    end
  end
  local nets = {}
  for _, g in ipairs(order) do nets[#nets + 1] = observe.network(g.pole, g.count) end
  table.sort(nets, function(a, b)
    if (a.demand_w or 0) ~= (b.demand_w or 0) then return (a.demand_w or 0) > (b.demand_w or 0) end
    return (a.network or 0) < (b.network or 0)
  end)
  local total = #nets
  for i = #nets, observe.MAX_NETWORKS + 1, -1 do nets[i] = nil end
  local out = {networks = nets, networks_total = total, tick = game.tick}
  fit_lists(out, {nets})
  return out
end

---------------------------------------------------------------------------- pollution

local function chunk_centre(c) return {x = c.x * 32 + 16, y = c.y * 32 + 16} end

-- ap_pollution: the pollution overlay of the map around the force's spawn, within `radius` tiles
-- (chunk centres), as the map shows it: charted chunks only (honesty.sight). Polluted chunks
-- (count, sum, the most polluted, the farthest from spawn), `total` over every charted chunk of
-- the surface, the enemy spawners in charted chunks within the radius (count) and those standing
-- in polluted chunks (count, nearest), uncharted_chunks (generated chunks within the radius that
-- are not charted: a count only), and `attacks` (events.lua's counters since the run started).
function observe.pollution(force, surface, radius, attacks)
  local spawn = get(function() return force.get_spawn_position(surface) end) or {x = 0, y = 0}
  local sight = honesty.sight(force, surface)
  local polluted, sum, farthest, most = 0, 0, nil, nil
  local chunks, uncharted, total = 0, 0, 0
  for c in surface.get_chunks() do
    local centre = chunk_centre(c)
    local d = geom.distance(spawn, centre)
    local seen = sight.charted(c.x, c.y)
    if seen then total = total + surface.get_pollution(centre) end
    if d <= radius and not seen then
      uncharted = uncharted + 1
    elseif d <= radius then
      chunks = chunks + 1
      local p = surface.get_pollution(centre)
      if p > 0 then
        polluted = polluted + 1
        sum = sum + p
        if farthest == nil or d > farthest.d then
          farthest = {d = d, position = centre, pollution = p}
        end
        if most == nil or p > most.pollution then most = {position = centre, pollution = p} end
      end
    end
  end
  local spawners = {}
  for _, s in pairs(surface.find_entities_filtered{type = "unit-spawner", position = spawn,
                                                   radius = radius}) do
    if s.valid and sight.entity(s) then spawners[#spawners + 1] = s end
  end
  local in_polluted, nearest, nearest_any = 0, nil, nil
  for _, s in pairs(spawners) do
    local d = geom.distance(spawn, s.position)
    if nearest_any == nil or d < nearest_any.d then
      nearest_any = {d = d, position = s.position, name = s.name}
    end
    local p = surface.get_pollution(s.position)
    if p > 0 then
      in_polluted = in_polluted + 1
      if nearest == nil or d < nearest.d then
        nearest = {d = d, position = s.position, name = s.name, pollution = p}
      end
    end
  end
  local out = {radius = radius, spawn = pos_of(spawn), chunks = chunks,
               uncharted_chunks = uncharted, total = r1(total),
               polluted_chunks = polluted, polluted_sum = r1(sum),
               spawners = {count = #spawners, polluted = in_polluted},
               attacks = attacks, tick = game.tick}
  if farthest then
    out.farthest = {position = pos_of(farthest.position), distance = r1(farthest.d),
                    pollution = r1(farthest.pollution)}
  end
  if most then out.most = {position = pos_of(most.position), pollution = r1(most.pollution)} end
  if nearest_any then
    out.spawners.nearest = {name = nearest_any.name, position = pos_of(nearest_any.position),
                            distance = r1(nearest_any.d)}
  end
  if nearest then
    out.spawners.nearest_polluted = {name = nearest.name, position = pos_of(nearest.position),
                                     distance = r1(nearest.d), pollution = r1(nearest.pollution)}
  end
  return out
end

---------------------------------------------------------------------------- finished

-- ap_finished: every assembling machine and furnace of `force` on `surface` whose recipe (a
-- furnace's current, else previous) is `recipe`: {unit_number, products_finished, status}, at
-- most MAX_FINISHED (machines_total counts all), and `sum` of products_finished over all of them.
-- products_finished counts crafts since the machine was built (hand crafting is not in it).
function observe.finished(force, surface, recipe)
  local list, sum = {}, 0
  for _, e in pairs(surface.find_entities_filtered{type = {"assembling-machine", "furnace"},
                                                   force = force}) do
    if e.valid and recipe_name_of(e) == recipe then
      local n = get(function() return e.products_finished end) or 0
      sum = sum + n
      list[#list + 1] = {unit_number = e.unit_number, name = e.name, products_finished = n,
                         status = observe.status_name(get(function() return e.status end))}
    end
  end
  table.sort(list, function(a, b) return a.unit_number < b.unit_number end)
  local total = #list
  for i = #list, observe.MAX_FINISHED + 1, -1 do list[i] = nil end
  local out = {recipe = recipe, machines = list, machines_total = total, sum = sum,
               tick = game.tick}
  fit_lists(out, {list})
  return out
end

---------------------------------------------------------------------------- tiles

-- Cells {key = {x, y, ...}} -> rectangles [x, y, w, h(, amount)]: runs along each row, then runs
-- of the same x and width in consecutive rows merged (amounts summed). Fixed order (by y, x).
local function rects(cells, with_amount)
  local rows = {}
  for _, c in pairs(cells) do
    local r = rows[c.y]
    if r == nil then r = {}; rows[c.y] = r end
    r[#r + 1] = c
  end
  local ys = {}
  for y in pairs(rows) do ys[#ys + 1] = y end
  table.sort(ys)
  local open, done = {}, {}  -- open: "x,w" -> rect still growing down
  for _, y in ipairs(ys) do
    local r = rows[y]
    table.sort(r, function(a, b) return a.x < b.x end)
    local runs, cur = {}, nil
    for _, c in ipairs(r) do
      if cur and c.x == cur.x + cur.w then
        cur.w = cur.w + 1
        cur.sum = cur.sum + (c.amount or 0)
      else
        cur = {x = c.x, w = 1, sum = c.amount or 0}
        runs[#runs + 1] = cur
      end
    end
    local next_open = {}
    for _, run in ipairs(runs) do
      local key = run.x .. "," .. run.w
      local o = open[key]
      if o and o.y + o.h == y then
        o.h = o.h + 1
        o.sum = o.sum + run.sum
        open[key] = nil
        next_open[key] = o
      else
        local nr = {x = run.x, y = y, w = run.w, h = 1, sum = run.sum}
        done[#done + 1] = nr
        next_open[key] = nr
      end
    end
    open = next_open
  end
  table.sort(done, function(a, b)
    if a.y ~= b.y then return a.y < b.y end
    return a.x < b.x
  end)
  local out = {}
  for i, r in ipairs(done) do
    out[i] = with_amount and {r.x, r.y, r.w, r.h, r.sum} or {r.x, r.y, r.w, r.h}
  end
  return out
end

-- Not obstacles for planning: they move, or nothing collides with them.
local TILES_SKIP = {character = true, corpse = true, ["character-corpse"] = true,
                    ["item-entity"] = true, ["entity-ghost"] = true, ["tile-ghost"] = true,
                    unit = true, particle = true, projectile = true, explosion = true,
                    ["item-request-proxy"] = true, fish = true, ["highlight-box"] = true,
                    ["flying-text"] = true, smoke = true, stream = true, beam = true,
                    ["resource"] = true, cliff = true, tree = true, ["simple-entity"] = true}

-- ap_tiles: the world inside `area` ({x1, y1, x2, y2}, whole tiles, at most MAX_TILES_SIDE per
-- side) for the companion's planning tools (validator, router):
--   water:     {tile name = rects [x, y, w, h]} tiles a building can't stand on (collision layer
--              water_tile: water, deep water ...), and out-of-map;
--   resources: {name = rects [x, y, w, h, amount]};
--   obstacles: {name = [[x, y], ...]} trees and rocks (tile of their position);
--   cliffs:    [{x, y, orientation}];
--   entities:  [{name, type, x, y, direction?, belt_to_ground_type? (underground belts: input /
--              output), recipe? (assembling machines with one), modules? ({module = n}: the
--              force's machines holding any), force?}] everything else (force only when not
--              `force`), sorted by y, x. An entity whose box reaches into the area is listed, so
--              neighbouring areas may both list it.
--   uncharted_chunks / uncharted: how many chunks touching the area the force has not charted,
--              and which ([[cx, cy], ...]: where the map is black, never what is there). Only
--              what the force sees is listed (honesty.sight): tiles, resources, obstacles, cliffs
--              and other forces' entities in charted chunks; the force's own buildings anywhere.
--              An uncharted chunk is unknown ground, not free ground.
-- Over MAX_TILES_BYTES: obstacles, then entities are cut from the end and `truncated` = true with
-- entities_total / obstacles_total; ask for smaller areas (the companion splits them).
function observe.tiles(force, surface, area)
  local box = {{area.x1, area.y1}, {area.x2, area.y2}}
  local sight = honesty.sight(force, surface)
  local water = {}
  local function add_tiles(list)
    for _, t in pairs(list) do
      if sight.position(t.position) then
        local cells = water[t.name]
        if cells == nil then cells = {}; water[t.name] = cells end
        local x, y = math.floor(t.position.x), math.floor(t.position.y)
        cells[x .. "," .. y] = {x = x, y = y}
      end
    end
  end
  add_tiles(surface.find_tiles_filtered{area = box, collision_mask = {"water_tile"}})
  add_tiles(surface.find_tiles_filtered{area = box, name = "out-of-map"})
  local res, obstacles, cliffs, ents = {}, {}, {}, {}
  local n_obstacles = 0
  for _, e in pairs(surface.find_entities_filtered{area = box}) do
    if e.valid and sight.entity(e) then
      local t, p = e.type, e.position
      if t == "resource" then
        local cells = res[e.name]
        if cells == nil then cells = {}; res[e.name] = cells end
        local x, y = math.floor(p.x), math.floor(p.y)
        cells[x .. "," .. y] = {x = x, y = y, amount = e.amount or 0}
      elseif t == "tree" or t == "simple-entity" then
        local l = obstacles[e.name]
        if l == nil then l = {}; obstacles[e.name] = l end
        l[#l + 1] = {math.floor(p.x), math.floor(p.y)}
        n_obstacles = n_obstacles + 1
      elseif t == "cliff" then
        cliffs[#cliffs + 1] = {x = r2(p.x), y = r2(p.y),
                               orientation = get(function() return e.cliff_orientation end)}
      elseif not TILES_SKIP[t] then
        local d = {name = e.name, type = t, x = r2(p.x), y = r2(p.y)}
        local dir = direction_name(get(function() return e.direction end))  -- audit: R
        if dir and dir ~= "north" then d.direction = dir end  -- audit: R
        if t == "underground-belt" then
          d.belt_to_ground_type = get(function() return e.belt_to_ground_type end)
        elseif t == "assembling-machine" then
          local r = get(function() return e.get_recipe() end)
          if r ~= nil then d.recipe = r.name end
        end
        if e.force and not (e.force == force or name_of(e.force) == name_of(force)) then
          d.force = name_of(e.force)
        elseif MODULE_TYPES[t] then
          local held = module_slots.contents(module_slots.inventory(e))
          if next(held) ~= nil then d.modules = held end
        end
        ents[#ents + 1] = d
      end
    end
  end
  table.sort(ents, function(a, b)
    if a.y ~= b.y then return a.y < b.y end
    if a.x ~= b.x then return a.x < b.x end
    return a.name < b.name
  end)
  local water_out, res_out = {}, {}
  for name, cells in pairs(water) do water_out[name] = rects(cells, false) end
  for name, cells in pairs(res) do res_out[name] = rects(cells, true) end
  for _, l in pairs(obstacles) do
    table.sort(l, function(a, b)
      if a[2] ~= b[2] then return a[2] < b[2] end
      return a[1] < b[1]
    end)
  end
  table.sort(cliffs, function(a, b)
    if a.y ~= b.y then return a.y < b.y end
    return a.x < b.x
  end)
  local out = {area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2},
               water = water_out, resources = res_out, obstacles = obstacles, cliffs = cliffs,
               entities = ents, entities_total = #ents, obstacles_total = n_obstacles,
               tick = game.tick}
  local hidden = honesty.charted_area(force, surface, area, nil, sight)
  out.uncharted_chunks = hidden.uncharted
  out.uncharted = {}
  for i, c in ipairs(hidden.uncharted_list) do out.uncharted[i] = {c.x, c.y} end
  local size = json_size(out)
  if size > observe.MAX_TILES_BYTES then
    out.truncated = true
    local lists = {ents}
    for _, l in pairs(obstacles) do lists[#lists + 1] = l end
    fit_lists(out, lists, observe.MAX_TILES_BYTES)
  end
  return out
end

---------------------------------------------------------------------------- world context

local CONTEXT_BELTS = {"transport-belt", "underground-belt", "splitter"}

-- ap_world_context: for plan_check with context "world": what the force's own buildings inside
-- `area` ({x1, y1, x2, y2}, whole tiles, at most MAX_TILES_SIDE per side) carry and how its poles
-- are powered, as the player sees them (the items on a belt, a pole's electric network window).
-- Only the force's own buildings (always visible: honesty.sight); nothing else is listed.
--   belts:    [{name, x, y, items = {left = {item = n}, right = {...}}}] belts, underground belts
--             and splitters of the force with anything on them (left / right as the belt moves);
--             belts_empty counts the force's belts there with nothing on them;
--   poles:    [{name, x, y, network}] the force's electric poles;
--   networks: [{network, production_max_w, accumulator_mj?, powered}] each of those poles'
--             networks once: what its producers could give on the last tick that ran and the
--             accumulators' charge; powered = either is above 0. Absent fields: not readable.
-- Over MAX_BYTES: belts, then poles are cut from the end and `truncated` = true.
function observe.world_context(force, surface, area)
  local box = {{area.x1, area.y1}, {area.x2, area.y2}}
  local belts, poles, nets, net_order = {}, {}, {}, {}
  local empty = 0
  local function inside(p)
    return p.x >= area.x1 and p.x < area.x2 and p.y >= area.y1 and p.y < area.y2
  end
  for _, b in pairs(surface.find_entities_filtered{area = box, type = CONTEXT_BELTS,
                                                    force = force}) do
    if b.valid and inside(b.position) then
      local lanes, any = {left = {}, right = {}}, false
      local n = get(function() return b.get_max_transport_line_index() end) or 0
      for i = 1, n do
        local line = get(function() return b.get_transport_line(i) end)
        if line then
          local lane = lanes[lane_name(i)]
          for _, it in pairs(get(function() return line.get_contents() end) or {}) do
            local key = item_key(it.name, it.quality)
            lane[key] = (lane[key] or 0) + it.count
            any = true
          end
        end
      end
      if any then
        belts[#belts + 1] = {name = b.name, x = r2(b.position.x), y = r2(b.position.y),
                             items = lanes}
      else
        empty = empty + 1
      end
    end
  end
  for _, p in pairs(surface.find_entities_filtered{area = box, type = "electric-pole",
                                                    force = force}) do
    if p.valid and inside(p.position) then
      local id = get(function() return p.electric_network_id end)
      poles[#poles + 1] = {name = p.name, x = r2(p.position.x), y = r2(p.position.y),
                           network = id}
      if id ~= nil and nets[id] == nil then
        local rec = {network = id}
        local net = network_of(p)
        local flow = net and get(function() return net.flow_last_tick end)
        if flow then
          local prod = math.floor((flow.maximum_production or 0) * 60 + 0.5)
          local acc = (flow.accumulator_energy or 0) / 1e6
          rec.production_max_w = prod
          if (flow.accumulator_capacity or 0) > 0 then rec.accumulator_mj = r2(acc) end
          rec.powered = prod > 0 or acc > 0
        end
        nets[id] = rec
        net_order[#net_order + 1] = rec
      end
    end
  end
  local function by_pos(a, b)
    if a.y ~= b.y then return a.y < b.y end
    if a.x ~= b.x then return a.x < b.x end
    return a.name < b.name
  end
  table.sort(belts, by_pos)
  table.sort(poles, by_pos)
  table.sort(net_order, function(a, b) return a.network < b.network end)
  local out = {area = {x1 = area.x1, y1 = area.y1, x2 = area.x2, y2 = area.y2}, belts = belts,
               belts_total = #belts, belts_empty = empty, poles = poles, poles_total = #poles,
               networks = net_order, tick = game.tick}
  fit_lists(out, {belts, poles})
  return out
end

---------------------------------------------------------------------------- can place

observe.MAX_CAN_PLACE = 200  -- can_place: positions per call

-- Not in the way of a building (the game's manual placement check lets a building stand on or
-- over them) or not entities a player sees as blocking.
local PLACE_SKIP = {resource = true, ["item-entity"] = true, corpse = true,
                    ["character-corpse"] = true, ["entity-ghost"] = true, ["tile-ghost"] = true,
                    particle = true, projectile = true, explosion = true, fish = true,
                    ["item-request-proxy"] = true, ["highlight-box"] = true,
                    ["flying-text"] = true, smoke = true, stream = true, beam = true,
                    ["deconstructible-tile-proxy"] = true}
local WORLD_BLOCKERS = {tree = true, ["simple-entity"] = true, cliff = true}
local EPS_BOX = 1e-6

local function boxes_overlap(a, b)
  return a.left_top.x < b.right_bottom.x - EPS_BOX and b.left_top.x < a.right_bottom.x - EPS_BOX
     and a.left_top.y < b.right_bottom.y - EPS_BOX and b.left_top.y < a.right_bottom.y - EPS_BOX
end

-- Why the game refused `name` at the snapped `pos` (box: its collision box there): the first
-- thing in the way (a visible entity: collides_with_entity / a tree, rock or cliff:
-- collides_with_world, with its name and position; one the force can't see is named only as
-- collides_with_world), water under it (collides_with_world, water), no ore in a drill's mining
-- area (needs_ore), an offshore pump off the shore (needs_shore), else cannot_place.
local function refusal(surface, sight, proto, pos, box, radius)
  for _, e in pairs(surface.find_entities_filtered{area = {box.left_top, box.right_bottom}}) do
    if e.valid and not PLACE_SKIP[e.type] then
      local eb = get(function() return e.bounding_box end) or box
      if boxes_overlap(eb, box) then
        if not sight.entity(e) then return {reason = "collides_with_world"} end
        local r = {reason = WORLD_BLOCKERS[e.type] and "collides_with_world" or
                   "collides_with_entity", with = e.name, at = pos_of(e.position)}
        return r
      end
    end
  end
  local tb = {{math.floor(box.left_top.x), math.floor(box.left_top.y)},
              {math.ceil(box.right_bottom.x), math.ceil(box.right_bottom.y)}}
  local wet = surface.find_tiles_filtered{area = tb, collision_mask = {"water_tile"}}
  if proto.type == "offshore-pump" then return {reason = "needs_shore"} end
  if wet and #wet > 0 then return {reason = "collides_with_world", with = "water"} end
  if proto.type == "mining-drill" then
    local area = {{pos.x - radius, pos.y - radius}, {pos.x + radius, pos.y + radius}}
    local ore = surface.find_entities_filtered{area = area, type = "resource"}
    if #ore == 0 then return {reason = "needs_ore"} end
  end
  return {reason = "cannot_place"}
end

-- ap_can_place: could `name` facing `direction` (a defines.direction; dir_name its name) stand at
-- each of `positions` ({x, y} list), by the game's manual placement check (build_check_type
-- manual: the green / red ghost a player sees while placing; reach and the inventory not
-- counted)? Reads only; no game time passes.
-- Each position is snapped as the game snaps it. A position whose ground (the collision box, a
-- tile around it, a drill's mining area) touches a chunk the force has not charted is
-- `uncharted` and not checked at all (nothing about unknown land is read). Reply: placeable (the
-- snapped positions [x, y] that can be placed), refused ([{x, y, reason, with?, at?}], see refusal),
-- counts {ok, refused, uncharted}.
function observe.can_place(force, surface, name, direction, dir_name, positions)
  local proto = prototypes.entity[name]
  local sight = honesty.sight(force, surface)
  local radius = 0
  if proto.type == "mining-drill" then
    radius = get(function() return proto.mining_drill_radius end) or
             math.max(proto.tile_width or 1, proto.tile_height or 1) / 2
  end
  local ok_list, refused = {}, {}
  local counts = {ok = 0, refused = 0, uncharted = 0}
  for _, p in ipairs(positions) do
    local pos, box = honesty.snap(name, p, direction)
    local look = {x1 = math.floor(math.min(box.left_top.x, pos.x - radius)) - 1,
                  y1 = math.floor(math.min(box.left_top.y, pos.y - radius)) - 1,
                  x2 = math.ceil(math.max(box.right_bottom.x, pos.x + radius)) + 1,
                  y2 = math.ceil(math.max(box.right_bottom.y, pos.y + radius)) + 1}
    local hidden = honesty.charted_area(force, surface, look, nil, sight)
    if hidden.uncharted > 0 then
      counts.uncharted = counts.uncharted + 1
      refused[#refused + 1] = {x = pos.x, y = pos.y, reason = "uncharted"}
    elseif surface.can_place_entity{name = name, position = pos, direction = direction,
                                     force = force,
                                     build_check_type = defines.build_check_type.manual} then
      counts.ok = counts.ok + 1
      ok_list[#ok_list + 1] = {pos.x, pos.y}
    else
      counts.refused = counts.refused + 1
      local r = refusal(surface, sight, proto, pos, box, radius)
      refused[#refused + 1] = {x = pos.x, y = pos.y, reason = r.reason, with = r.with,
                               at = r.at}
    end
  end
  return {name = name, direction = dir_name, placeable = ok_list, refused = refused, counts = counts,
          tick = game.tick}
end

return observe
