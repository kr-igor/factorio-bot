-- Building settings and modules, each a player's clicks in the building's window. Instant, as for
-- a player: all at the command's start (honesty.lua's audit list, item 22), no tick runs.
--
--   set_filters {unit_number, items?, mode?}: a filter inserter's filter items (the list replaces
--     all the slots; [] clears them) and / or its mode (whitelist | blacklist); a storage chest's
--     filter (items: one item, or [] to clear).
--   set_splitter {unit_number, input_priority?, output_priority?, filter?}: left | right | none
--     for each priority; filter is an item name, "" clears it.
--   set_requests {unit_number, requests?, request_from_buffers?}: a requester or buffer chest's
--     requests, [{item, count}] replacing the first logistic section's slots ([] clears them);
--     request_from_buffers (requester chests only) as the checkbox in the window.
--   insert_modules {unit_number, module, count?}: modules from your inventory into the machine's
--     module slots (assembler, furnace, drill, lab, beacon); count defaults to 1.
--   remove_modules {unit_number, module?, count?}: modules out of the slots into your inventory
--     (default: all of them).
--
-- Refused with nothing changed:
--   bad_args (error, no command): missing / bad arguments, no such entity, not a building of
--     your force, a building without that setting (no filter slots, not a splitter, not a
--     requester / buffer chest, no module slots), an unknown item, request counts that are not
--     positive integers, an item that is not a module.
--   blocked / out_of_reach: insert_modules / remove_modules farther than reach_distance
--     (honesty.reach_entity). set_filters, set_splitter and set_requests work from remote view
--     (surface?: any surface of the force; the window opens from the map): out of reach they are
--     applied when the building's chunk is charted (report.remote, report.surface), else
--     blocked / uncharted.
--   blocked / no_item: insert_modules without that many modules in the main inventory
--     (report.have). blocked / slots_full: more modules than free slots (report.free).
--   blocked / module_not_allowed: the machine or its recipe takes no such module (the game's
--     own check: productivity on a recipe without productivity, beacons, ...).
--   blocked / no_modules: remove_modules from a machine holding none (of that kind).
--   blocked / inventory_full: remove_modules and the modules do not fit in the main inventory.
-- Reports: {entity = {name, unit_number, position}, settings = <what read() gives>, ticks = 0};
-- modules also {moved = {module = n}, slots = {{index, module}...}}.
--
-- read(e): what a player sees in the building's window; nil when there is nothing to show.
--   {filters = {item...}, filter_mode, filter_slots} (inserters), {splitter = {input_priority,
--   output_priority, filter?}}, {storage_filter}, {requests = {{item, count}...},
--   request_from_buffers?} (requester / buffer chests), {modules = {module = n}, module_slots,
--   module_slots_free}. Absent when the building has none.

local ghosts = require("scripts.ghosts")
local honesty = require("scripts.honesty")
local module_slots = require("scripts.module_slots")
local targets = require("scripts.target")
local surfaces = require("scripts.surfaces")

local settings = {}
local actions = {}

local NOT_BUILDINGS = {tree = true, ["simple-entity"] = true, resource = true, character = true,
                       ["item-entity"] = true, corpse = true, ["character-corpse"] = true,
                       ["entity-ghost"] = true, ["tile-ghost"] = true, fish = true}
local PRIORITIES = {left = true, right = true, none = true}
local MODES = {whitelist = true, blacklist = true}
local MAX_COUNT = 4000000000
local MAX_REQUESTS = 40
-- The windows a player opens from remote view (Factorio 2.0: any surface of the force, wherever
-- the map is charted) to change settings; nothing moves items. Modules need the hands.
local REMOTE_FILTERS = {"inserter", "logistic-container"}
local REMOTE_SPLITTER = {"splitter"}
local REMOTE_REQUESTS = {"logistic-container"}

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function round(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function bad(detail) return {error = "bad_args", detail = detail} end

local function blocked(reason, detail, report)
  report = report or {}
  report.detail = detail
  return {status = "blocked", reason = reason, report = report}
end

local function known_item(name)
  return type(name) == "string" and name ~= ""
         and get(function() return prototypes.item[name].name end) ~= nil
end

local function name_of(v)
  if v == nil then return nil end
  if type(v) == "string" then return v end
  local n = get(function() return v.name end)
  if n ~= nil and type(n) ~= "string" then n = get(function() return n.name end) end
  return n
end

local function brief(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}}
end

local function module_inventory(e)
  local inv = get(function() return e.get_module_inventory() end)
  if inv ~= nil and #inv > 0 then return inv end
  return nil
end

local function logistic_mode(e)
  return get(function() return e.prototype.logistic_mode end)
end

local function sections_of(e)
  return get(function() return e.get_logistic_sections() end)
end

local function contents_of(inv)
  local out = {}
  for _, it in pairs(get(function() return inv.get_contents() end) or {}) do
    out[it.name] = (out[it.name] or 0) + it.count
  end
  return out
end

---------------------------------------------------------------------------- reads

function settings.read(e)
  local out = {}
  if e.type == "inserter" then
    local n = get(function() return e.filter_slot_count end) or 0
    if n > 0 then
      local items = {}
      for i = 1, n do
        local f = name_of(get(function() return e.get_filter(i) end))
        if f then items[#items + 1] = f end
      end
      out.filters = #items > 0 and items or nil
      out.filter_mode = get(function() return e.inserter_filter_mode end)
      out.filter_slots = n
    end
  elseif e.type == "splitter" then
    local s = {input_priority = get(function() return e.splitter_input_priority end),
               output_priority = get(function() return e.splitter_output_priority end),
               filter = name_of(get(function() return e.splitter_filter end))}
    out.splitter = s
  elseif e.type == "logistic-container" then
    local mode = logistic_mode(e)
    if mode == "storage" then
      out.storage_filter = name_of(get(function() return e.storage_filter end))
    elseif mode == "requester" or mode == "buffer" then
      local list = {}
      local ls = sections_of(e)
      local sec = ls and ls.sections and ls.sections[1]
      for _, f in pairs(sec and get(function() return sec.filters end) or {}) do
        local item = name_of(f.value)
        if item then list[#list + 1] = {item = item, count = f.min} end
      end
      out.requests = #list > 0 and list or nil
      if mode == "requester" then
        out.request_from_buffers = get(function() return e.request_from_buffers end) == true
      end
    end
  end
  local mi = module_inventory(e)
  if mi ~= nil then
    local free = get(function() return mi.count_empty_stacks() end)
    local have = contents_of(mi)
    out.modules = next(have) ~= nil and have or nil
    out.module_slots = #mi
    out.module_slots_free = free
  end
  if next(out) == nil then return nil end
  return out
end

---------------------------------------------------------------------------- shared checks

-- The building with unit_number n among the force's buildings of `types` on `surface` (a
-- building on another surface, or far from the character, that the game can't look up by number).
local function by_unit_on(surface, force, n, types)
  local list = get(function()
    return surface.find_entities_filtered{type = types, force = force}
  end) or {}
  for _, e in pairs(list) do
    if e.valid and e.unit_number == n then return e end
  end
  return nil
end

-- The building, or nil and {error}. remote: the building types whose window opens from remote
-- view (args.surface allowed, looked up on that surface). Then the reach check.
local function find(ctx, args, remote)
  if args.unit_number == nil then return nil, bad("unit_number (from scan or place) is required") end
  local c = ctx.character
  local surface = nil
  if args.surface ~= nil then
    if remote == nil then return nil, bad("surface is for building settings, not for modules") end
    local s, why = surfaces.lookup(c.force, args.surface, c)
    if s == nil then return nil, bad(why) end
    surface = s
  end
  local e, why = targets.find(ctx, {unit_number = args.unit_number})
  if e ~= nil and surface ~= nil and e.surface ~= surface then e = nil end
  if e == nil and remote ~= nil and targets.finite(args.unit_number) then
    e = by_unit_on(surface or c.surface, c.force, args.unit_number, remote)
  end
  if e == nil then
    if remote ~= nil then
      why = "no building of yours with unit_number " .. tostring(args.unit_number) .. " on " ..
            tostring((surface or c.surface).name)
    end
    return nil, bad(why)
  end
  if NOT_BUILDINGS[e.type] then return nil, bad(e.name .. " is not a building") end
  if e.force ~= c.force then return nil, bad(e.name .. " is not your building") end
  return e, nil
end

-- nil (within reach, or `remote` and the building's chunk is charted: its window opens from
-- remote view, on any surface) or a blocked result.
local function reach(ctx, e, remote)
  local c = ctx.character
  local same = e.surface == c.surface
  local ok, d = false, nil
  if same then ok, d = honesty.reach_entity(c, e) end
  if ok then return nil end
  if remote then
    if honesty.sight(c.force, e.surface).position(e.position) then
      ctx.remote = true
      return nil
    end
    return blocked("uncharted", e.name .. " stands in a chunk your map has not charted: its "
                   .. "window does not open from remote view", {target = brief(e)})
  end
  if not same then
    return blocked("out_of_reach", e.name .. " is on " .. tostring(e.surface.name) ..
                   ": modules move by hand, within reach", {target = brief(e)})
  end
  return blocked("out_of_reach", string.format("%s is %s tiles away (to its edge); reach is %s: "
                 .. "walk closer", e.name, d and round(d) or "?", c.reach_distance),
                 {target = brief(e)})
end

local function finish(e, extra)
  local report = extra or {}
  report.entity = brief(e)
  report.settings = settings.read(e)
  report.ticks = 0
  return {status = "finished", report = report}
end

-- A whole-action wrapper: find, validate, reach, apply. remote: the types whose settings a
-- player changes from remote view (no item moves); nil: within reach only.
local function action(validate, apply, remote)
  local a = {interrupt_on = {}}
  function a.start(ctx, args)
    local e, err = find(ctx, args, remote)
    if e == nil then return err end
    local plan, perr = validate(ctx, e, args)
    if plan == nil then return perr end
    local refused = reach(ctx, e, remote)
    if refused then return refused end
    local res = apply(ctx, e, plan, args)
    if ctx.remote and type(res) == "table" and type(res.report) == "table" then
      res.report.remote = true
      res.report.surface = e.surface.name
    end
    return res
  end
  function a.report(ctx) return {} end
  function a.stop(ctx) end
  return a
end

---------------------------------------------------------------------------- set_filters

actions.set_filters = action(function(ctx, e, args)
  if args.items == nil and args.mode == nil then
    return nil, bad("give items (a list of item names, [] to clear) and / or mode")
  end
  if args.mode ~= nil and not MODES[args.mode] then
    return nil, bad("mode must be whitelist or blacklist, got " .. tostring(args.mode))
  end
  local items = args.items
  if items ~= nil then
    if type(items) ~= "table" then return nil, bad("items must be a list of item names") end
    local list, seen = {}, {}
    for _, name in ipairs(items) do
      if not known_item(name) then
        return nil, bad("not an item: " .. tostring(name))
      end
      if seen[name] then return nil, bad("duplicate filter " .. name) end
      seen[name] = true
      list[#list + 1] = name
    end
    items = list
  end
  if e.type == "inserter" then
    local n = get(function() return e.filter_slot_count end) or 0
    if n == 0 then return nil, bad(e.name .. " has no filter slots") end
    if items and #items > n then
      return nil, bad(e.name .. " has " .. n .. " filter slots, got " .. #items .. " items")
    end
    return {items = items, slots = n, kind = "inserter"}
  end
  if e.type == "logistic-container" and logistic_mode(e) == "storage" then
    if args.mode ~= nil then return nil, bad("a storage chest has a filter, no mode") end
    if items and #items > 1 then return nil, bad("a storage chest has one filter slot") end
    return {items = items, kind = "storage"}
  end
  return nil, bad(e.name .. " has no filter (filter inserters and storage chests do)")
end, function(ctx, e, plan, args)
  if plan.kind == "inserter" then
    if plan.items ~= nil then
      for i = 1, plan.slots do
        local name = plan.items[i]
        e.set_filter(i, name)  -- audit: 22
      end
    end
    if args.mode ~= nil then e.inserter_filter_mode = args.mode end  -- audit: 22
  else
    e.storage_filter = plan.items[1]  -- audit: 22
  end
  return finish(e)
end, REMOTE_FILTERS)

---------------------------------------------------------------------------- set_splitter

actions.set_splitter = action(function(ctx, e, args)
  if e.type ~= "splitter" then return nil, bad(e.name .. " is not a splitter") end
  if args.input_priority == nil and args.output_priority == nil and args.filter == nil then
    return nil, bad("give input_priority, output_priority (left, right or none) and / or filter "
                    .. "(an item name, \"\" to clear)")
  end
  for _, k in ipairs({"input_priority", "output_priority"}) do
    if args[k] ~= nil and not PRIORITIES[args[k]] then
      return nil, bad(k .. " must be left, right or none, got " .. tostring(args[k]))
    end
  end
  if args.filter ~= nil and args.filter ~= "" and not known_item(args.filter) then
    return nil, bad("not an item: " .. tostring(args.filter))
  end
  return {}
end, function(ctx, e, plan, args)
  if args.filter ~= nil then
    e.splitter_filter = args.filter ~= "" and args.filter or nil  -- audit: 22
  end
  if args.input_priority ~= nil then
    e.splitter_input_priority = args.input_priority  -- audit: 22
  end
  if args.output_priority ~= nil then
    e.splitter_output_priority = args.output_priority  -- audit: 22
  end
  return finish(e)
end, REMOTE_SPLITTER)

---------------------------------------------------------------------------- set_requests

actions.set_requests = action(function(ctx, e, args)
  local mode = e.type == "logistic-container" and logistic_mode(e) or nil
  if mode ~= "requester" and mode ~= "buffer" then
    return nil, bad(e.name .. " is not a requester or buffer chest")
  end
  if args.requests == nil and args.request_from_buffers == nil then
    return nil, bad("give requests ([{item, count}], [] to clear) and / or request_from_buffers")
  end
  if args.request_from_buffers ~= nil then
    if type(args.request_from_buffers) ~= "boolean" then
      return nil, bad("request_from_buffers must be true or false")
    end
    if mode ~= "requester" then
      return nil, bad("request_from_buffers is a requester chest's setting")
    end
  end
  local list = nil
  if args.requests ~= nil then
    if type(args.requests) ~= "table" then return nil, bad("requests must be a list") end
    list = {}
    local seen = {}
    for _, r in ipairs(args.requests) do
      if type(r) ~= "table" or not known_item(r.item) then
        return nil, bad("each request is {item, count}; not an item: "
                        .. tostring(type(r) == "table" and r.item or r))
      end
      if type(r.count) ~= "number" or r.count < 1 or r.count ~= math.floor(r.count)
         or r.count > MAX_COUNT then
        return nil, bad("count of " .. r.item .. " must be a positive integer")
      end
      if seen[r.item] then return nil, bad("duplicate request for " .. r.item) end
      seen[r.item] = true
      list[#list + 1] = {item = r.item, count = r.count}
    end
    if #list > MAX_REQUESTS then return nil, bad("at most " .. MAX_REQUESTS .. " requests") end
    if sections_of(e) == nil then return nil, bad(e.name .. " has no logistic requests") end
  end
  return {list = list}
end, function(ctx, e, plan, args)
  if plan.list ~= nil then
    local ls = sections_of(e)
    local sec = ls.sections[1] or ls.add_section()  -- audit: 22
    local n = math.max(get(function() return sec.filters_count end) or 0, #plan.list)
    for i = 1, n do
      sec.clear_slot(i)  -- audit: 22
    end
    for i, r in ipairs(plan.list) do
      sec.set_slot(i, {value = {name = r.item, quality = "normal", comparator = "="},  -- audit: 22
                       min = r.count})
    end
  end
  if args.request_from_buffers ~= nil then
    e.request_from_buffers = args.request_from_buffers  -- audit: 22
  end
  return finish(e)
end, REMOTE_REQUESTS)

---------------------------------------------------------------------------- modules

local function is_module(name)
  return get(function() return prototypes.item[name].type end) == "module"
end

-- Why the game's own check (inventory.can_insert) said no, in a player's words.
local function why_not(e, name)
  local effects = get(function() return prototypes.item[name].module_effects end) or {}
  local allowed = get(function() return e.prototype.allowed_effects end)
  local recipe = get(function() return e.get_recipe() end)
  local rallowed = recipe and get(function() return recipe.prototype.allowed_effects end)
  if (effects.productivity or 0) > 0 then
    if allowed and allowed.productivity == false then
      return e.name .. " takes no productivity modules"
    end
    if rallowed and rallowed.productivity == false then
      return "the recipe " .. recipe.name .. " does not allow productivity modules"
    end
  end
  for effect, v in pairs(effects) do
    if v ~= 0 and allowed and allowed[effect] == false then
      return e.name .. " does not allow " .. effect .. " effects, so not " .. name
    end
  end
  return e.name .. " does not take " .. name .. " here"
end

local function slot_list(inv)
  local out = {}
  for i = 1, #inv do
    local s = inv[i]
    if s.valid_for_read then out[#out + 1] = {index = i, module = s.name} end
  end
  return out
end

actions.insert_modules = {interrupt_on = {}}
function actions.insert_modules.start(ctx, args)
  if args.robots ~= nil and type(args.robots) ~= "boolean" then
    return bad("robots must be true or false")
  end
  local is_robots = args.robots == true
  if args.surface ~= nil and not is_robots then
    return bad("surface goes with robots = true, not for modules by hand")
  end
  if not known_item(args.module) then return bad("module must be an item name, e.g. speed-module") end
  if not is_module(args.module) then return bad(args.module .. " is not a module") end
  local count = args.count == nil and 1 or args.count
  if type(count) ~= "number" or count < 1 or count ~= math.floor(count) or count > 1000 then
    return bad("count must be a positive integer")
  end
  local e, why = targets.find_remote(ctx, args.unit_number, args.surface,
                                     is_robots and module_slots.TYPES or nil)
  if e == nil then return bad(why) end
  if NOT_BUILDINGS[e.type] then return bad(e.name .. " is not a building") end
  local mi = module_inventory(e)
  if mi == nil then return bad(e.name .. " has no module slots") end
  local refused, is_remote = targets.reach_or_sight(ctx, e, is_robots)
  if refused then return refused end
  local c, name = ctx.character, args.module
  local free = get(function() return mi.count_empty_stacks() end) or 0
  if is_robots then
    if free == 0 then
      return blocked("slots_full", e.name .. "'s module slots are all taken: remove_modules "
                     .. "first", {free = 0, slots = slot_list(mi)})
    end
    local holds = module_slots.contents(mi)[name] or 0
    local want = {[name] = holds + math.min(count, free)}
    local req = ghosts.request_modules(ctx, e, want)
    if req.reason then
      return blocked(req.reason, req.detail, {free = free, slots = slot_list(mi)})
    end
    return finish(e, {requested = req.modules, robots = true, slots = slot_list(mi),
                      remote = is_remote or nil})
  end
  local have = honesty.item_count(c, name)
  if have < count then
    return blocked("no_item", "you hold " .. have .. " " .. name .. ", not " .. count,
                   {have = have})
  end
  if not mi.can_insert{name = name} then
    if free == 0 then
      return blocked("slots_full", e.name .. "'s module slots are all taken: remove_modules "
                     .. "first", {free = 0, slots = slot_list(mi)})
    end
    return blocked("module_not_allowed", why_not(e, name), {slots = slot_list(mi)})
  end
  if count > free then
    return blocked("slots_full", "only " .. free .. " free module slot" .. (free == 1 and "" or "s")
                   .. " in " .. e.name, {free = free, slots = slot_list(mi)})
  end
  local took = honesty.take_items(c, name, count)  -- audit: 22
  local put = took > 0 and mi.insert{name = name, count = took} or 0  -- audit: 22
  if put < took then
    honesty.give_items(c, {{name = name, count = took - put}})  -- audit: 22
  end
  if put == 0 then
    return blocked("module_not_allowed", why_not(e, name), {slots = slot_list(mi)})
  end
  return finish(e, {moved = {[name] = put}, slots = slot_list(mi)})
end
function actions.insert_modules.report(ctx) return {} end
function actions.insert_modules.stop(ctx) end

actions.remove_modules = action(function(ctx, e, args)
  if args.module ~= nil and not is_module(args.module) then
    return nil, bad(tostring(args.module) .. " is not a module")
  end
  if args.count ~= nil and (type(args.count) ~= "number" or args.count < 1
                            or args.count ~= math.floor(args.count)) then
    return nil, bad("count must be a positive integer")
  end
  local mi = module_inventory(e)
  if mi == nil then return nil, bad(e.name .. " has no module slots") end
  return {inv = mi}
end, function(ctx, e, plan, args)
  local c, mi = ctx.character, plan.inv
  local want = {}
  for _, it in pairs(get(function() return mi.get_contents() end) or {}) do
    if args.module == nil or it.name == args.module then
      local n = it.count
      if args.count ~= nil and args.module ~= nil then n = math.min(n, args.count) end
      want[#want + 1] = {name = it.name, count = n, quality = name_of(it.quality) or "normal"}
    end
  end
  if #want == 0 then
    return blocked("no_modules", e.name .. " holds no " .. (args.module or "modules"),
                   {slots = slot_list(mi)})
  end
  local fits, room = honesty.fits(c, want)
  if not fits then
    return blocked("inventory_full", "the modules need " .. room.slots_needed .. " free slots, "
                   .. "you have " .. room.slots_free,
                   {slots_needed = room.slots_needed, slots_free = room.slots_free})
  end
  local moved, back = {}, {}
  for _, w in ipairs(want) do
    local n = mi.remove{name = w.name, count = w.count, quality = w.quality}  -- audit: 22
    if n > 0 then
      moved[w.name] = (moved[w.name] or 0) + n
      back[#back + 1] = {name = w.name, count = n, quality = w.quality}
    end
  end
  honesty.give_items(c, back)  -- audit: 22
  return finish(e, {moved = moved, slots = slot_list(mi)})
end)

-- settings.fill(c, e, name, want, replace): the clicks that fill machine `e`'s module slots with
-- module `name` from the character's main inventory until it holds `want` of it (want counts
-- what it holds already), for the area insert (actions/module_area.lua) and build_plan's
-- module_items. The same writes as insert_modules (item 22): take_items, the module
-- inventory's insert (the game's own check decides), what does not go in back with
-- give_items. replace = true first takes out lower-tier modules of the same category (a
-- productivity-module for a productivity-module-2) into the main inventory, only as many as
-- needed and only when they fit there (honesty.fits); when the new module then does not go
-- in, they are put back. Never leaves an item out of both inventories.
-- Returns {moved = n, removed? = {module = n}} or {moved = 0, reason, detail}: reason
-- no_slots, out_of_reach, already (holds want), no_item, module_not_allowed, slots_full,
-- inventory_full (replace: no room for the old ones).
-- settings.fill: inventory insertion helper

function settings.fill(c, e, name, want, replace)
  local mi = module_inventory(e)
  if mi == nil then return {moved = 0, reason = "no_slots", detail = e.name .. " has no module slots"} end
  if not honesty.reach_entity(c, e) then
    return {moved = 0, reason = "out_of_reach", detail = e.name .. " is out of reach"}
  end
  local holds = contents_of(mi)[name] or 0
  local need = math.min(want, #mi) - holds
  if need <= 0 then return {moved = 0, reason = "already", detail = "holds " .. holds} end
  local have = honesty.item_count(c, name)
  if have == 0 then return {moved = 0, reason = "no_item", detail = "you hold no " .. name} end
  local free = get(function() return mi.count_empty_stacks() end) or 0
  if free > 0 then
    if not mi.can_insert{name = name} then
      return {moved = 0, reason = "module_not_allowed", detail = why_not(e, name)}
    end
  else
    local recipe = get(function() return e.get_recipe() end)
    local ok, why = module_slots.allowed(e.prototype, recipe and recipe.prototype or nil, name)
    if not ok then return {moved = 0, reason = "module_not_allowed", detail = why} end
  end
  local removed, back = nil, {}
  if free < need and replace then
    local new = module_slots.info(name)
    local olds = {}
    for i = 1, #mi do
      local s = mi[i]
      if s.valid_for_read and s.name ~= name then
        local o = module_slots.info(s.name)
        if o and new and o.category == new.category and o.tier < new.tier then
          olds[#olds + 1] = {name = s.name, tier = o.tier, quality = name_of(s.quality) or "normal"}
        end
      end
    end
    table.sort(olds, function(a, b) return a.tier < b.tier end)
    local take = {}
    for i = 1, math.min(#olds, need - free, have - free) do
      take[#take + 1] = {name = olds[i].name, count = 1, quality = olds[i].quality}
    end
    if #take > 0 then
      if not honesty.fits(c, take) then
        return {moved = 0, reason = "inventory_full", detail = "no room in your inventory for "
                .. "the modules it replaces"}
      end
      for _, t in ipairs(take) do
        local n = mi.remove{name = t.name, count = 1, quality = t.quality}  -- audit: 22
        if n > 0 then
          back[#back + 1] = t
          removed = removed or {}
          removed[t.name] = (removed[t.name] or 0) + 1
        end
      end
      honesty.give_items(c, back)  -- audit: 22
      free = get(function() return mi.count_empty_stacks() end) or 0
    end
  end
  if free == 0 then
    return {moved = 0, reason = "slots_full", detail = e.name .. "'s module slots are taken"}
  end
  local n = math.min(need, free, have)
  local took = honesty.take_items(c, name, n)  -- audit: 22
  local put = took > 0 and mi.insert{name = name, count = took} or 0  -- audit: 22
  if put < took then
    honesty.give_items(c, {{name = name, count = took - put}})  -- audit: 22
  end
  if put == 0 then
    for _, t in ipairs(back) do  -- the old ones go back where they were
      local got = honesty.take_items(c, t.name, 1)  -- audit: 22
      if got > 0 and mi.insert{name = t.name, count = 1, quality = t.quality} == 0 then  -- audit: 22
        honesty.give_items(c, {t})  -- audit: 22
      end
    end
    return {moved = 0, reason = "module_not_allowed", detail = why_not(e, name)}
  end
  return {moved = put, removed = removed}
end

settings.actions = actions
return settings
