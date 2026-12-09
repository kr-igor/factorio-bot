-- What Claude can see: the run's setup, the character's own state, a scan of the entities around
-- it, the force's research, one entity in detail (ap_entity), prototype data (ap_data) and the
-- force's production statistics (ap_production). Reads only.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")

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
-- and `truncated` = true says so.
function observe.scan(centre, radius, types)
  if radius > observe.MAX_RADIUS then radius = observe.MAX_RADIUS end
  local p = centre.position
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
    if e.valid and e ~= centre then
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
-- input, output, chest, trash).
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
  if ours then out.inventories = observe.contents(e) end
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
          hidden = hidden(p) or nil, made_in = made_in(cats)}
end

-- An item's player-relevant fields; nil, why when unknown.
function observe.item_data(name)
  local p = get(function() return prototypes.item[name] end)
  if p == nil then return nil, "unknown item " .. tostring(name) end
  local out = {name = name, kind = "item", type = p.type, stack_size = p.stack_size,
               place_result = name_of(get(function() return p.place_result end)),
               subgroup = name_of(get(function() return p.subgroup end)),
               group = name_of(get(function() return p.group end))}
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
  if mods ~= nil and mods > 0 then out.module_slots = mods end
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
function observe.production(character, items, fluids, seconds)
  local force, surface = character.force, character.surface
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
          enabled = fr ~= nil and fr.enabled == true, hand_craftable = hand}
end

local function dump_item(p)
  local out = {name = p.name, type = p.type, stack_size = p.stack_size,
               place_result = name_of(get(function() return p.place_result end))}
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
  if mods ~= nil and mods > 0 then out.module_slots = mods end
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

return observe
