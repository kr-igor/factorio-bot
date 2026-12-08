-- What Claude can see: the run's setup, the character's own state, a scan of the entities around
-- it, and the force's research.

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
          patch.amount = patch.amount + (cur.amount or 0)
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
    local ok, t = pcall(function() return force.technologies[name] end)
    if not ok or t == nil then return nil, "unknown technology " .. tostring(name) end
    local d = tech_brief(t)
    d.researched = t.researched
    d.enabled = t.enabled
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
    out.technology = d
  end
  out.tick = game.tick
  return out
end

return observe
