-- build_plan {entities = [{name, x, y, direction?, item?, type?, recipe?}], lines? = [{item, from,
-- to, direction?, underground?}], partial? = false, skip_built? = true}: build a whole layout by
-- hand, one entity per game tick, walking between them as needed.
--
-- Entries. Every entity entry is checked first: `name` an entity some item places, `item` (default:
-- the first item that places it) an item that places `name`, x / y numbers, direction north / east
-- / south / west. A bad entry -> bad_args naming it ("entities[3]: ...", 1-based like Lua and the
-- report) and nothing changes. `lines` are straight lines laid with place_line's own planner
-- (place_line.expand): belts along the line, poles at wire-reach spacing, pipes UNDERGROUND (the
-- player's rule: pipe-to-ground pairs, plain pipe only where a pair can't work, exactly as
-- place_line plans them). Lines are expanded into entries up front, before anything is built, so
-- the item check, the overlap check and the ordering see every entity of the plan; a line's end
-- beside a fluid holder the plan itself builds (an offshore pump, a boiler, another pipe line)
-- stays a plain pipe as it would beside a built one. Line entries are named "lines[2] tile 4"
-- (tile = their place in that line's expanded list). At most MAX_ENTRIES (300) entries in all,
-- after expansion (each line also at most place_line's 200 positions).
--
-- Already built (skip_built, default true): an entry whose entity already stands in the world
-- exactly as planned (same name, the snapped position, the direction where the entity has one
-- that matters (DIRECTED below), an underground belt's end) and belongs to the character's force
-- is not built again: it is reported in `skipped` {index | line + tile, name, unit_number} and
-- needs no item. With skip_built = false such an entry is built as any other (and place refuses
-- it: cannot_place). So a plan sent again after a crash, a yield or an interrupt builds only what
-- is missing; nothing is placed twice.
--
-- Recipes: `recipe` (assembling machines only; checked up front: a recipe the game knows, on an
-- assembling machine) is set right after the entity is placed, in the same tick, through
-- configure.lua's own path (configure.start with {unit_number, recipe}: reach, the force's
-- recipe, the machine's categories; honesty.lua's audit list, item 9). Reported in
-- `recipes_set` {index | line + tile, unit_number, recipe}; a recipe configure refuses
-- (recipe_unavailable: not researched yet, ...) does not stop the build: the building stays
-- and the refusal is listed in `recipes_failed` {.., recipe, reason, detail}. An entry already
-- built (skip_built) whose machine has another recipe (or none) is not skipped but
-- configured: the character walks within reach of it as for a build, and configure sets the
-- recipe (no item needed).
--
-- Modules: `module_items` {module = n} (checked up front: module items, at most the machine's
-- module slots) are put in right after the entity is placed and its recipe set, from the main
-- inventory through settings.fill (item 22: reach, the game's own check). They never stop the
-- build and are not part of the item check: report.module_items {machines, moved = {module =
-- n}, short? = {module = n not held}, failed? = [{index | line + tile, unit_number, module,
-- reason}]}. An entry already built (skip_built) that lacks some of its modules is configured
-- like a missing recipe when the character holds some of them (else counted in short).
-- as_ghosts: the modules are the ghost's item requests (build_plan_ghosts.lua).
--
-- Underground belts: `type` "input" | "output" says which end of a pair an entry is; `direction`
-- is the way items travel for both ends (measured 2.1.25). An underground belt without a type gets
-- one here, as the companion's validator pairs them: per name, direction and line, in the order
-- items travel, the first is an input and the next one within the prototype's
-- max_underground_distance its output (then the next input, ...). Every underground belt is then
-- built with its type (place's fallback: create_entity{type}; the cursor can't choose it), and
-- the order does not matter (measured: an output built before its input pairs with it).
--
-- Overlap: the game's rule (measured 2.1.25, the companion's validator uses the same): two
-- entries collide when their snapped collision boxes (honesty.snap) overlap; boxes that only
-- touch don't (a belt beside an offshore pump, whose box is 1.2 wide, places; a second pump one
-- tile over doesn't). Colliding entries -> bad_args naming both. (Only the plan against itself:
-- what is already in the world is place's check, made per entity when it is built.)
--
-- as_ghosts = true: the whole plan is placed as ghosts instead (build_plan_ghosts.lua): no items,
-- no walking, anywhere charted; construction robots build them.
--
-- Items: need = one item-to-place per entry, per item, against the character's main inventory.
-- Short of any -> blocked / no_item at once (ticks 0) with missing_items {item = short}, need,
-- have, and nothing built; unless partial = true: then entries are given the items in plan order
-- (entities first, then lines) while they last, those are built, and the command ends blocked /
-- no_item with the unaffordable entries in `remaining` (nothing affordable: blocked at once).
--
-- Order: greedy nearest neighbour from the character's position (each next entry is the unbuilt
-- one nearest the previous; ties keep plan order), so walking is short. report.order lists it.
--
-- Building: as place_line, from the next tick, one entry per game tick at most, each with
-- place.lua itself (place.start, then place.tick in the same tick when place waits for a running
-- tick: the player path's build_from_cursor refuses while paused) so every honesty check of
-- place runs for every entity. When the next entry is out of build reach (honesty.reach_build)
-- or under the character (honesty.in_the_way), the character walks first: walk.lua as a sub-step
-- (pathfinder, walking_state every tick, walking speed, no teleport) to a stance SIDE_GAP tiles
-- beside the entity's edge. The four sides are tried in order of preference: a stance off the
-- plan's own footprint first (standing on a later entry's tiles means walking again), then the
-- shortest detour character -> stance -> the next entry in order. A walk that fails (no_path /
-- stuck) tries the next side; all four failing, or still out of reach after a finished walk ->
-- blocked / out_of_reach. The first entity that can't be built stops the command (blocked with
-- place's reason: cannot_place, no_item, out_of_reach, and its detail); nothing is skipped.
--
-- Interrupts: damaged (walking), and the runner's take_back / died / run_ended / cancelled /
-- superseded. yield / continue resume where it stopped. stop() stops the walking; what was built
-- stays and is reported.
--
-- Report: {total, built = [{index | line + tile, name, position, direction, unit_number, type?}],
-- remaining = [{index | line + tile, name, x, y, direction?}] (not built: in build order, then
-- the unaffordable), order = [{index | line + tile}], failed? = {index | line + tile, name,
-- position, reason, detail}, detail?, need / have ({item = n}), missing_items? ({item = short}),
-- lines = [{item, entity, total, spacing?, segments?}], walked (tiles), walks = [{to,
-- distance_walked, status, reason?}], path = {player = n, fallback = n}, picked_up?,
-- left_on_ground?, skipped?, recipes_set?, recipes_failed?, ticks}.

local honesty = require("scripts.honesty")
local rails = require("scripts.rails")
local surfaces = require("scripts.surfaces")
local targets = require("scripts.target")
local walk = require("scripts.actions.walk")
local place = require("scripts.actions.place")
local place_line = require("scripts.actions.place_line")
local configure = require("scripts.actions.configure")
local build_plan_ghosts = require("scripts.actions.build_plan_ghosts")
local settings = require("scripts.actions.settings")
local module_slots = require("scripts.module_slots")

local build_plan = {interrupt_on = {"damaged"}}

local MAX_ENTRIES = 300
local SIDE_GAP = 1.5
local WALK_TOLERANCE = 1
local SIDES = {{x = 0, y = -1}, {x = 1, y = 0}, {x = 0, y = 1}, {x = -1, y = 0}}

local DIRECTIONS = {"north", "east", "south", "west"}

-- Entity types whose direction is part of "built as planned" (skip_built). Others (chests,
-- furnaces, poles, pipes, assemblers without fluid boxes ...) are the same building whatever
-- direction a plan gives them. The companion (planning/plans.py) uses the same list.
local DIRECTED = {["transport-belt"] = true, ["underground-belt"] = true, splitter = true,
                  inserter = true, ["mining-drill"] = true, ["offshore-pump"] = true,
                  boiler = true, generator = true, ["pipe-to-ground"] = true, pump = true,
                  ["storage-tank"] = true, loader = true, ["loader-1x1"] = true,
                  ["straight-rail"] = true, ["curved-rail-a"] = true, ["curved-rail-b"] = true,
                  ["half-diagonal-rail"] = true, ["rail-signal"] = true,
                  ["rail-chain-signal"] = true, ["train-stop"] = true}

local function lookup(kind, name)
  local ok, p = pcall(function() return prototypes[kind][name] end)
  if ok then return p end
  return nil
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function is_direction(d)
  for _, n in ipairs(DIRECTIONS) do
    if n == d then return true end
  end
  return false
end

local function label(e)
  if e.line then return string.format("lines[%d] tile %d", e.line, e.tile) end
  return string.format("entities[%d]", e.index)
end

local function ref(e)
  return {index = e.index, line = e.line, tile = e.tile}
end

-- Items that place `proto`, in the prototype's order.
local function placing_items(proto)
  local ok, list = pcall(function() return proto.items_to_place_this end)
  local out = {}
  for _, it in pairs(ok and list or {}) do out[#out + 1] = it.name end
  return out
end

local function holds_fluid(proto)
  local ok, fbs = pcall(function() return proto.fluidbox_prototypes end)
  return ok and fbs ~= nil and #fbs > 0
end

-- The tiles an entity's snapped collision box covers: list of "x,y" keys.
local function footprint(box)
  local out = {}
  local eps = 0.01
  for x = math.floor(box.left_top.x + eps), math.ceil(box.right_bottom.x - eps) - 1 do
    for y = math.floor(box.left_top.y + eps), math.ceil(box.right_bottom.y - eps) - 1 do
      out[#out + 1] = x .. "," .. y
    end
  end
  return out
end

local function tile_key(p)
  return math.floor(p.x) .. "," .. math.floor(p.y)
end

-- Do two boxes overlap (by more than footprint's eps on both axes)? Touching is not.
local function boxes_collide(a, b)
  local eps = 0.01
  return math.min(a.right_bottom.x, b.right_bottom.x) - math.max(a.left_top.x, b.left_top.x) > eps
     and math.min(a.right_bottom.y, b.right_bottom.y) - math.max(a.left_top.y, b.left_top.y) > eps
end

-- One entity entry -> {index, name, item, x, y, direction}; or nil, why.
local function parse_entity(i, e)
  local where = string.format("entities[%d]: ", i)
  if type(e) ~= "table" then return nil, where .. "must be an object {name, x, y, direction?}" end
  if type(e.name) ~= "string" or e.name == "" then
    return nil, where .. "name (an entity name, e.g. burner-mining-drill) is required"
  end
  local proto = lookup("entity", e.name)
  if proto == nil then return nil, where .. "unknown entity " .. e.name end
  local items = placing_items(proto)
  local item = e.item
  if item ~= nil then
    if type(item) ~= "string" or lookup("item", item) == nil then
      return nil, where .. "unknown item " .. tostring(item)
    end
    local ok = false
    for _, n in ipairs(items) do if n == item then ok = true end end
    if not ok then return nil, where .. item .. " does not place " .. e.name end
  else
    item = items[1]
    if item == nil then return nil, where .. e.name .. " is not built from an item" end
  end
  if not (targets.finite(e.x) and targets.finite(e.y)) then
    return nil, where .. "x and y (numbers) are required"
  end
  if e.direction ~= nil and not (is_direction(e.direction) or
       (rails.takes_sixteen(e.name) and rails.direction_value(e.direction) ~= nil)) then
    return nil, where .. "direction must be north, east, south or west" ..
                (rails.takes_sixteen(e.name) and " (rails, rail signals and rolling stock: any of "
                 .. "the 16, e.g. northeast, eastnortheast)" or "") .. ", got " ..
                tostring(e.direction)
  end
  if e.type ~= nil then
    if e.type ~= "input" and e.type ~= "output" then
      return nil, where .. "type must be input or output (an underground belt's end), got " ..
                  tostring(e.type)
    end
    if proto.type ~= "underground-belt" then
      return nil, where .. "type (input / output) is for underground belts, not " .. e.name
    end
  end
  if e.recipe ~= nil then
    if type(e.recipe) ~= "string" or lookup("recipe", e.recipe) == nil then
      return nil, where .. "unknown recipe " .. tostring(e.recipe)
    end
    if proto.type ~= "assembling-machine" then
      return nil, where .. "recipe is for assembling machines, not " .. e.name .. " (type " ..
                  proto.type .. ")"
    end
  end
  local mods = nil
  if e.module_items ~= nil then
    local why = module_slots.check_request(proto, e.module_items)
    if why then return nil, where .. "module_items: " .. why end
    for name, n in pairs(e.module_items) do
      mods = mods or {}
      mods[name] = n
    end
  end
  return {index = i, name = e.name, item = item, x = e.x, y = e.y, direction = e.direction,
          type = e.type, recipe = e.recipe, module_items = mods}
end

local VECTORS = {north = {0, -1}, east = {1, 0}, south = {0, 1}, west = {-1, 0}}

local function max_underground(name)
  local ok, d = pcall(function() return prototypes.entity[name].max_underground_distance end)
  if ok and type(d) == "number" then return d end
  return 0
end

-- Underground belts without a type get one (see the header): per name, direction and line, in
-- the order items travel, first an input, the next within reach its output.
local function infer_underground_types(entries)
  local groups, keys = {}, {}
  for _, e in ipairs(entries) do
    local proto = lookup("entity", e.name)
    if e.type == nil and proto ~= nil and proto.type == "underground-belt" then
      local d = e.direction or "north"
      local along = (d == "north" or d == "south") and e.x or e.y
      local key = e.name .. "|" .. d .. "|" .. along
      if groups[key] == nil then groups[key] = {}; keys[#keys + 1] = key end
      local list = groups[key]
      list[#list + 1] = e
    end
  end
  for _, key in ipairs(keys) do
    local list = groups[key]
    local d = list[1].direction or "north"
    local v = VECTORS[d]
    local function at(e) return e.x * v[1] + e.y * v[2] end
    table.sort(list, function(a, b)
      if at(a) ~= at(b) then return at(a) < at(b) end
      return (a.index or 0) < (b.index or 0)
    end)
    local reach = max_underground(list[1].name)
    local open = nil
    for _, e in ipairs(list) do
      if open ~= nil and at(e) - at(open) <= reach + 0.01 then
        e.type, open = "output", nil
      else
        e.type, open = "input", e
      end
    end
  end
end

local function list_of(v, what)
  if v == nil then return {} end
  if type(v) ~= "table" then return nil, what .. " must be a list" end
  local n = #v
  for k, _ in pairs(v) do
    if type(k) ~= "number" or k < 1 or k > n or k ~= math.floor(k) then
      return nil, what .. " must be a list"
    end
  end
  return v
end

-- Snap each entry (position as the game will build it) and attach its box and tiles.
local function snap_entry(e)
  local dir = defines.direction[e.direction or "north"]
  local pos, box = honesty.snap(e.name, {x = e.x, y = e.y}, dir)
  if pos == nil then return false end
  e.x, e.y, e.box, e.tiles = pos.x, pos.y, box, footprint(box)
  return true
end

-- args -> slot fields {entries, lines}; or nil, why (bad_args).
local function parse(ctx, args)
  if args.partial ~= nil and type(args.partial) ~= "boolean" then
    return nil, "partial must be true or false"
  end
  if args.skip_built ~= nil and type(args.skip_built) ~= "boolean" then
    return nil, "skip_built must be true or false"
  end
  if args.as_ghosts ~= nil and type(args.as_ghosts) ~= "boolean" then
    return nil, "as_ghosts must be true or false"
  end
  local surface = nil
  if args.surface ~= nil then
    if args.as_ghosts ~= true then
      return nil, "surface goes with as_ghosts = true (ghost plans)"
    end
    local s, serr = surfaces.lookup(ctx.character.force, args.surface, ctx.character)
    if s == nil then return nil, serr end
    surface = s
  end
  local ents, why = list_of(args.entities, "entities")
  if ents == nil then return nil, why end
  local lines
  lines, why = list_of(args.lines, "lines")
  if lines == nil then return nil, why end
  if #ents == 0 and #lines == 0 then
    return nil, "entities (a list of {name, x, y, direction?}) or lines is required"
  end
  if #ents > MAX_ENTRIES then
    return nil, string.format("too many entities (%d): at most %d per plan", #ents, MAX_ENTRIES)
  end
  local entries = {}
  local fluid_tiles = {} -- tile -> true: a planned entity holds fluid there
  for i = 1, #ents do
    local e, err = parse_entity(i, ents[i])
    if e == nil then return nil, err end
    if not snap_entry(e) then return nil, label(e) .. ": unknown entity " .. e.name end
    if holds_fluid(lookup("entity", e.name)) then
      for _, t in ipairs(e.tiles) do fluid_tiles[t] = true end
    end
    entries[#entries + 1] = e
  end
  -- every pipe line's tiles, before its underground plan: another line's end beside them stays
  -- a plain pipe (an L of two pipe lines connects at the corner)
  local line_tiles = {}
  for j = 1, #lines do
    local l = lines[j]
    if type(l) ~= "table" then return nil, string.format("lines[%d]: must be an object", j) end
    local raw, err = place_line.line_tiles(l)
    if raw == nil then return nil, string.format("lines[%d]: %s", j, err) end
    if raw.type == "pipe" then
      for _, p in ipairs(raw.positions) do line_tiles[tile_key(p)] = j end
    end
  end
  infer_underground_types(entries)
  local summaries = {}
  for j = 1, #lines do
    local function beside(q)
      local k = tile_key(q)
      if fluid_tiles[k] then return true end
      local owner = line_tiles[k]
      return owner ~= nil and owner ~= j
    end
    local ex, err = place_line.expand(ctx.character, lines[j], beside)
    if ex == nil then return nil, string.format("lines[%d]: %s", j, err) end
    summaries[j] = {item = ex.item, entity = ex.entity, total = #ex.entries,
                    spacing = ex.spacing, segments = ex.segments}
    for k, p in ipairs(ex.entries) do
      local e = {line = j, tile = k, name = p.name, item = p.item, x = p.x, y = p.y,
                 direction = p.direction}
      if not snap_entry(e) then return nil, label(e) .. ": unknown entity " .. e.name end
      entries[#entries + 1] = e
    end
    if #entries > MAX_ENTRIES then
      return nil, string.format("the plan has more than %d entities with its lines: split it",
                                MAX_ENTRIES)
    end
  end
  -- the plan must not overlap itself: entries sharing a tile collide if their boxes overlap
  local owner, on_tile = {}, {}
  for _, e in ipairs(entries) do
    local seen = {}
    -- connected rail pieces' boxes overlap by design (a curve's box reaches into its neighbour):
    -- the game's own check at each build decides for rails
    for _, t in ipairs(rails.is_rail(e.name) and {} or e.tiles) do
      local list = on_tile[t]
      if list == nil then list = {}; on_tile[t] = list end
      for _, o in ipairs(list) do
        if o ~= e and not seen[o] then
          seen[o] = true
          if boxes_collide(o.box, e.box) then
            return nil, string.format("%s (%s) and %s (%s) overlap on tile %s", label(o), o.name,
                                      label(e), e.name, t)
          end
        end
      end
      list[#list + 1] = e
      if owner[t] == nil then owner[t] = e end
    end
  end
  return {entries = entries, lines = summaries, footprint = owner,
          partial = args.partial == true, skip_built = args.skip_built ~= false,
          surface = surface}
end

local function direction_matters(proto)
  if proto == nil then return false end
  if DIRECTED[proto.type] then return true end
  return proto.type == "assembling-machine" and holds_fluid(proto)
end

local function recipe_of(w)
  local ok, r = pcall(function() return w.get_recipe() end)
  if ok and r ~= nil then return r.name end
  return nil
end

-- The character's entity standing exactly where entry e is planned (skip_built), or nil; on
-- `surface` when given (blueprint_place's), else the character's. Reads only (the force's own
-- buildings: always the character's to see).
local function existing(ctx, e, surface)
  local c = ctx.character
  local ok, list = pcall(function()
    return (surface or c.surface).find_entities_filtered{position = {x = e.x, y = e.y}, radius = 0.5,
                                            name = e.name, force = c.force}
  end)
  if not ok or list == nil then return nil end
  local proto = lookup("entity", e.name)
  local dir = defines.direction[e.direction or "north"]
  for _, w in pairs(list) do
    if w.valid and math.abs(w.position.x - e.x) < 0.01 and math.abs(w.position.y - e.y) < 0.01
       and (not direction_matters(proto) or w.direction == dir)
       and (e.type == nil or w.belt_to_ground_type == e.type) then
      return w
    end
  end
  return nil
end

-- Greedy nearest neighbour from `from` over `list`; ties keep plan order.
local function nearest_order(list, from)
  local left, out = {}, {}
  for i, e in ipairs(list) do left[i] = e end
  local p = {x = from.x, y = from.y}
  while #left > 0 do
    local best, best_d = 1, nil
    for i, e in ipairs(left) do
      local dx, dy = e.x - p.x, e.y - p.y
      local d = dx * dx + dy * dy
      if best_d == nil or d < best_d - 1e-9 then best, best_d = i, d end
    end
    local e = table.remove(left, best)
    out[#out + 1] = e
    p = {x = e.x, y = e.y}
  end
  return out
end

local function sub(ctx, slot)
  return {player = ctx.player, character = ctx.character, slot = slot, note = ctx.note}
end

local function brief_position(e)
  return {x = e.x, y = e.y}
end

local function remaining(slot)
  local out = {}
  local function add(e)
    out[#out + 1] = {index = e.index, line = e.line, tile = e.tile, name = e.name, x = e.x,
                     y = e.y, direction = e.direction, type = e.type}
  end
  for i = slot.next or 1, #(slot.order or {}) do add(slot.order[i]) end
  for _, e in ipairs(slot.unaffordable or {}) do add(e) end
  return out
end

local function blocked(ctx, reason, detail)
  local slot = ctx.slot
  local e = slot.order[slot.next]
  if e then
    slot.failed = {index = e.index, line = e.line, tile = e.tile, name = e.name,
                   position = brief_position(e), reason = reason, detail = detail}
  else
    slot.failed = {reason = reason, detail = detail}
  end
  return {status = "blocked", reason = reason}
end

local function needs_walk(ctx, e)
  local c = ctx.character
  if e.existing ~= nil then
    if not e.existing.valid then return false end -- configure says the building is gone
    return not honesty.reach_entity(c, e.existing)
  end
  local dir = defines.direction[e.direction or "north"]
  local ok = honesty.reach_build(c, e.name, e, dir)
  return not ok or honesty.in_the_way(c, e.name, e, dir)
end

local function close_walk(ctx, status, reason)
  local slot = ctx.slot
  local w = slot.walk
  if w == nil then return end
  local wctx = sub(ctx, w.slot)
  local dist = 0
  local ok, rep = pcall(walk.report, wctx)
  if ok and rep then dist = rep.distance_walked or 0 end
  walk.stop(wctx)
  slot.walked = slot.walked + dist
  slot.walks[#slot.walks + 1] = {to = w.to, distance_walked = round(dist), status = status,
                                 reason = reason}
  slot.walk = nil
end

-- The stances beside entry e, best first: off the plan's footprint, then the shortest detour
-- character -> stance -> the next entry in order.
local function stances(ctx, e)
  local slot, c = ctx.slot, ctx.character
  local nxt = slot.order[slot.next + 1] or e
  local box = e.box
  local hw = (box.right_bottom.x - box.left_top.x) / 2
  local hh = (box.right_bottom.y - box.left_top.y) / 2
  -- the box is the collision box (a little inside the tiles): measure from the tile edge
  hw, hh = math.ceil(hw * 2 - 0.02) / 2, math.ceil(hh * 2 - 0.02) / 2
  local out = {}
  for _, s in ipairs(SIDES) do
    local gx = e.x + s.x * (hw + SIDE_GAP)
    local gy = e.y + s.y * (hh + SIDE_GAP)
    local goal = {x = gx, y = gy}
    local on_plan = slot.footprint[tile_key(goal)] ~= nil
    local function dist(a, b) return math.sqrt((a.x - b.x) ^ 2 + (a.y - b.y) ^ 2) end
    out[#out + 1] = {goal = goal, on_plan = on_plan,
                     cost = dist(c.position, goal) + dist(goal, nxt)}
  end
  table.sort(out, function(a, b)
    if a.on_plan ~= b.on_plan then return not a.on_plan end
    return a.cost < b.cost
  end)
  return out
end

local step -- forward

local function start_walk(ctx, cand)
  local slot = ctx.slot
  local e = slot.order[slot.next]
  local list = slot.stances
  local goal = list[cand].goal
  local wslot = {}
  slot.walk = {slot = wslot, to = goal, cand = cand}
  ctx.note("plan_walk", {to = goal, entry = ref(e)})
  local res = walk.start(sub(ctx, wslot), {x = goal.x, y = goal.y, tolerance = WALK_TOLERANCE})
  if res and res.error then
    close_walk(ctx, "blocked", res.error)
    return blocked(ctx, "internal_error", tostring(res.detail))
  end
  if res and res.status then
    close_walk(ctx, res.status, res.reason)
    if res.status ~= "finished" then
      if cand < #list then return start_walk(ctx, cand + 1) end
      return blocked(ctx, "out_of_reach", "could not walk near " .. label(e) .. ": " ..
                     tostring(res.reason))
    end
    return step(ctx)
  end
  return nil
end

local function walk_ended(ctx, res)
  local slot = ctx.slot
  local w = slot.walk
  close_walk(ctx, res.status, res.reason)
  if res.status == "finished" then return step(ctx) end
  if w.cand < #slot.stances then return start_walk(ctx, w.cand + 1) end
  local e = slot.order[slot.next]
  return blocked(ctx, "out_of_reach", string.format("could not walk within build reach of %s "
                 .. "(%s at %s, %s) from any side (last walk: %s)", label(e), e.name, e.x, e.y,
                 tostring(res.reason)))
end

local function finished(ctx)
  local slot = ctx.slot
  if #slot.unaffordable > 0 then
    local short = {}
    for it, n in pairs(slot.missing_items) do
      short[#short + 1] = string.format("%d %s", n, it)
    end
    table.sort(short)
    slot.failed = {reason = "no_item", detail = string.format("partial: built %d of %d; %d "
                   .. "entries left for want of %s (in remaining)", #slot.built,
                   #slot.built + #slot.unaffordable, #slot.unaffordable,
                   table.concat(short, ", "))}
    return {status = "blocked", reason = "no_item"}
  end
  return {status = "finished"}
end

-- Set entry e's recipe on the building `b` (just placed, or already standing: {unit_number} or
-- the entity) through configure.lua's own path: its checks (reach, the force's recipe, the
-- machine's categories, room for what comes back) and its audited set_recipe (item 9).
-- Recorded in recipes_set / recipes_failed; never stops the build.
local function apply_recipe(ctx, e, b)
  local slot = ctx.slot
  local entry = {index = e.index, line = e.line, tile = e.tile, recipe = e.recipe}
  if b.valid == false then
    entry.reason, entry.detail = "target_gone", "the building is gone"
    slot.recipes_failed[#slot.recipes_failed + 1] = entry
    return
  end
  local unit = b.unit_number
  entry.unit_number = unit
  local cctx = sub(ctx, {})
  local ok, res = pcall(configure.start, cctx, {unit_number = unit, recipe = e.recipe})
  local rep = cctx.slot.report or {}
  if ok and res and res.status == "finished" then
    slot.recipes_set[#slot.recipes_set + 1] = entry
    return
  end
  if not ok then
    entry.reason, entry.detail = "internal_error", tostring(res)
  elseif res and res.error then
    entry.reason, entry.detail = res.error, tostring(res.detail)
  else
    entry.reason, entry.detail = res and res.reason or "unknown", rep.detail
  end
  slot.recipes_failed[#slot.recipes_failed + 1] = entry
end

-- Fill building `w`'s module slots with entry e's module_items from the inventory, through
-- settings.fill (item 22: reach, the game's own check, take_items and insert). Recorded in
-- slot.modules {machines, moved, short, failed}; never stops the build.
local function apply_modules(ctx, e, w)
  local slot, c = ctx.slot, ctx.character
  local m = slot.modules
  if w == nil or not w.valid then return end
  local names = {}
  for name, _ in pairs(e.module_items) do names[#names + 1] = name end
  table.sort(names)
  local any = false
  for _, name in ipairs(names) do
    local want = e.module_items[name]
    local r = settings.fill(c, w, name, want, false)
    if r.moved > 0 then
      any = true
      m.moved[name] = (m.moved[name] or 0) + r.moved
    end
    local lack = want - (module_slots.contents(module_slots.inventory(w))[name] or 0)
    if lack > 0 then
      if honesty.item_count(c, name) == 0 then
        m.short[name] = (m.short[name] or 0) + lack
      elseif r.reason ~= "already" then
        m.failed_total = m.failed_total + 1
        if #m.failed < 10 then
          m.failed[#m.failed + 1] = {index = e.index, line = e.line, tile = e.tile,
                                     unit_number = w.unit_number, module = name,
                                     reason = r.reason or "slots_full", detail = r.detail}
        end
      end
    end
  end
  if any then m.machines = m.machines + 1 end
end

-- Build the next entry, or start walking to it, or finish.
step = function(ctx)
  local slot = ctx.slot
  local i = slot.next
  if i > #slot.order then return finished(ctx) end
  local e = slot.order[i]
  if needs_walk(ctx, e) then
    if slot.walked_for == i then
      local dir = defines.direction[e.direction or "north"]
      local _, d = honesty.reach_build(ctx.character, e.name, e, dir)
      return blocked(ctx, "out_of_reach", string.format("%s (%s at %s, %s) is still %s tiles "
                     .. "away after walking (or the character is on it); build reach is %s",
                     label(e), e.name, e.x, e.y, d and round(d) or "?",
                     ctx.character.build_distance))
    end
    slot.walked_for = i
    slot.stances = stances(ctx, e)
    return start_walk(ctx, 1)
  end
  if e.existing ~= nil then
    if e.fix_recipe then apply_recipe(ctx, e, e.existing) end
    if e.fix_modules then apply_modules(ctx, e, e.existing) end
    slot.next = i + 1
    if slot.next > #slot.order then return finished(ctx) end
    return nil
  end
  local pctx = sub(ctx, {})
  local res = place.start(pctx, {item = e.item, entity = e.name, x = e.x, y = e.y,
                                 direction = e.direction, type = e.type})
  if res and res.error then
    return blocked(ctx, res.error == "bad_args" and "cannot_place" or "internal_error",
                   tostring(res.detail))
  end
  if res == nil then res = place.tick(pctx) end
  local rep = pctx.slot.report or {}
  if rep.path then slot.path[rep.path] = (slot.path[rep.path] or 0) + 1 end
  for _, field in ipairs({"picked_up", "left_on_ground"}) do
    for name, n in pairs(rep[field] or {}) do
      slot[field] = slot[field] or {}
      slot[field][name] = (slot[field][name] or 0) + n
    end
  end
  if res.status ~= "finished" then return blocked(ctx, res.reason, rep.detail) end
  local b = rep.entity
  slot.built[#slot.built + 1] = {index = e.index, line = e.line, tile = e.tile, name = b.name,
                                 position = b.position, direction = b.direction,
                                 unit_number = b.unit_number, type = b.type}
  if e.recipe ~= nil then apply_recipe(ctx, e, b) end
  if e.module_items ~= nil then
    apply_modules(ctx, e, targets.by_unit_number(ctx.character, b.unit_number))
  end
  slot.next = i + 1
  if slot.next > #slot.order then return finished(ctx) end
  return nil -- one entity per tick: the next tick builds the next
end

function build_plan.start(ctx, args)
  local plan, why = parse(ctx, args)
  if plan == nil then return {error = "bad_args", detail = why} end
  local slot = ctx.slot
  if args.as_ghosts == true then  -- ghosts, not buildings (build_plan_ghosts.lua)
    slot.as_ghosts = true
    return build_plan_ghosts.start(ctx, plan, existing)
  end
  slot.lines, slot.footprint, slot.total = plan.lines, plan.footprint, #plan.entries
  slot.next, slot.built, slot.walks, slot.walked = 1, {}, {}, 0
  slot.path = {player = 0, fallback = 0}
  slot.skipped, slot.recipes_set, slot.recipes_failed = {}, {}, {}
  slot.modules = {machines = 0, moved = {}, short = {}, failed = {}, failed_total = 0}
  -- already built as planned: skipped (or only configured, for a recipe or modules it lacks;
  -- modules only when the character holds some of those it lacks)
  local to_place, to_configure = {}, {}
  for _, e in ipairs(plan.entries) do
    local w = plan.skip_built and existing(ctx, e) or nil
    if e.module_items ~= nil then slot.any_modules = true end
    if w == nil then
      to_place[#to_place + 1] = e
    else
      e.fix_recipe = e.recipe ~= nil and recipe_of(w) ~= e.recipe
      local lack = e.module_items and module_slots.lacking(w, e.module_items) or nil
      if lack ~= nil then
        for name, n in pairs(lack) do
          if honesty.item_count(ctx.character, name) > 0 then
            e.fix_modules = true
          else
            slot.modules.short[name] = (slot.modules.short[name] or 0) + n
          end
        end
      end
      if e.fix_recipe or e.fix_modules then
        e.existing = w
        to_configure[#to_configure + 1] = e
      else
        slot.skipped[#slot.skipped + 1] = {index = e.index, line = e.line, tile = e.tile,
                                           name = e.name, unit_number = w.unit_number}
      end
    end
  end
  -- items, given out in plan order
  local need, have, left = {}, {}, {}
  for _, e in ipairs(to_place) do need[e.item] = (need[e.item] or 0) + 1 end
  for it, _ in pairs(need) do
    have[it] = honesty.item_count(ctx.character, it)
    left[it] = have[it]
  end
  local affordable, unaffordable, missing = {}, {}, {}
  for _, e in ipairs(to_configure) do affordable[#affordable + 1] = e end
  for _, e in ipairs(to_place) do
    if left[e.item] > 0 then
      left[e.item] = left[e.item] - 1
      affordable[#affordable + 1] = e
    else
      unaffordable[#unaffordable + 1] = e
      missing[e.item] = (missing[e.item] or 0) + 1
    end
  end
  slot.need, slot.have = need, have
  if #unaffordable > 0 then slot.missing_items = missing end
  if #unaffordable > 0 and not plan.partial then
    local all = {}
    for _, e in ipairs(to_configure) do all[#all + 1] = e end
    for _, e in ipairs(to_place) do all[#all + 1] = e end
    slot.order, slot.unaffordable = nearest_order(all, ctx.character.position), {}
    local short = {}
    for it, n in pairs(missing) do
      short[#short + 1] = string.format("%d more %s (needs %d, you hold %d)", n, it, need[it],
                                        have[it])
    end
    table.sort(short)
    slot.failed = {reason = "no_item", detail = "the plan needs " .. table.concat(short, ", ")
                   .. ": craft or fetch them first (or partial: true); nothing was built"}
    return {status = "blocked", reason = "no_item"}
  end
  slot.order = nearest_order(affordable, ctx.character.position)
  slot.unaffordable = unaffordable
  if #slot.order == 0 then return finished(ctx) end
  return nil -- builds from the next tick, while the game runs
end

function build_plan.tick(ctx)
  local slot = ctx.slot
  if slot.walk then
    local res = walk.tick(sub(ctx, slot.walk.slot))
    if res == nil then return nil end
    return walk_ended(ctx, res)
  end
  return step(ctx)
end

function build_plan.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk.slot), name, ev)
  if res == nil then return nil end
  return walk_ended(ctx, res)
end

function build_plan.report(ctx)
  local slot = ctx.slot
  if slot.as_ghosts then return slot.report or {} end
  if slot.order == nil then return {} end
  local walked = slot.walked or 0
  if slot.walk then
    local ok, rep = pcall(walk.report, sub(ctx, slot.walk.slot))
    if ok and rep then walked = walked + (rep.distance_walked or 0) end
  end
  local order = {}
  for _, e in ipairs(slot.order) do order[#order + 1] = ref(e) end
  local r = {total = slot.total, built = slot.built, remaining = remaining(slot), order = order,
             failed = slot.failed, need = slot.need, have = slot.have,
             missing_items = slot.missing_items, lines = slot.lines, walked = round(walked),
             walks = slot.walks, path = slot.path, picked_up = slot.picked_up,
             left_on_ground = slot.left_on_ground}
  if slot.skipped and #slot.skipped > 0 then r.skipped = slot.skipped end
  if slot.recipes_set and #slot.recipes_set > 0 then r.recipes_set = slot.recipes_set end
  if slot.recipes_failed and #slot.recipes_failed > 0 then r.recipes_failed = slot.recipes_failed end
  local m = slot.modules
  if slot.any_modules and m then
    r.module_items = {machines = m.machines, moved = m.moved,
                      short = next(m.short) ~= nil and m.short or nil,
                      failed = #m.failed > 0 and m.failed or nil,
                      failed_total = m.failed_total > #m.failed and m.failed_total or nil}
  end
  if slot.failed then r.detail = slot.failed.detail end
  return r
end

function build_plan.stop(ctx)
  if ctx.slot.walk then close_walk(ctx, "interrupted", nil) end
end

-- For actions/blueprints.lua: the same plan parsing, snapping and "already built" check.
build_plan.parse, build_plan.snap_entry, build_plan.existing = parse, snap_entry, existing
build_plan.placing_items = placing_items

return build_plan
