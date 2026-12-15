-- The component library as a player keeps it: a blueprint book labelled "Components" in the
-- character's main inventory, one blueprint per block version (honesty.lua's audit list, item
-- 30). Blueprint and blueprint-book items are free in 2.x (the shortcut bar gives them; they cost
-- nothing and hold no items), so taking one adds nothing a player could not have.
--
--   blueprint_store {label, origin = {x, y}, entities?, lines?, description?, icon?, append?}
--       A plan in build_plan's format (parsed, snapped and line-expanded by build_plan.parse) put
--       into the book's blueprint `label` (made when missing; the book too), every position
--       relative to `origin`. append = true adds to that blueprint's entities (a plan sent in
--       parts). Instant. Report {book, label, entities (in the blueprint now), created?,
--       book_created?}. Blocked: inventory_full (no slot for the book).
--   blueprint_remove {label | prefix}   takes the blueprint `label` (or every one whose label
--       starts with `prefix`) out of the book. Report {removed = [labels]}.
--   blueprint_list {}   the book's blueprints: {labels = [{label, entities, description?}]}.
--   blueprint_place {label, x, y, surface?}   the blueprint's entities as ghosts with its origin
--       at x, y (surface: any surface of the force, as remote view places a blueprint there),
--       through build_plan_ghosts (ghosts.place: charted ground, the game's ghost check; item G).
--       An entry's module_items are kept as the blueprint entity's `items` (its insert plan: the
--       module requests a player's blueprint of a machine with modules carries) and come back
--       as the ghosts' item requests.
--       Report as build_plan as_ghosts. bad_args: no book, no such blueprint.
--
-- Positions survive whatever the game does to a blueprint's coordinates: the first entity
-- carries tags {ap_x, ap_y}, its position relative to the origin, and placing shifts every
-- entity by (tag - stored position).

local build_plan = require("scripts.actions.build_plan")
local build_plan_ghosts = require("scripts.actions.build_plan_ghosts")
local surfaces = require("scripts.surfaces")
local targets = require("scripts.target")
local module_slots = require("scripts.module_slots")

local M = {}

M.BOOK = "Components"
local MAX_LABEL = 100
local MAX_DESCRIPTION = 500

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function main_inventory(ctx)
  return try(function() return ctx.character.get_main_inventory() end)
end

local function is_book(st)
  return st ~= nil and st.valid_for_read and try(function() return st.is_blueprint_book end)
end

local function is_blueprint(st)
  return st ~= nil and st.valid_for_read and try(function() return st.is_blueprint end)
end

-- The character's Components book (a LuaItemStack) or nil.
function M.find_book(ctx)
  local inv = main_inventory(ctx)
  if inv == nil then return nil end
  for i = 1, #inv do
    local st = inv[i]
    if is_book(st) and st.label == M.BOOK then return st end
  end
  return nil
end

-- The book, made when missing: book, created?; or nil, why.
local function ensure_book(ctx)
  local book = M.find_book(ctx)
  if book ~= nil then return book, false end
  local inv = main_inventory(ctx)
  if inv == nil then return nil, "the character has no inventory" end
  if not inv.can_insert({name = "blueprint-book", count = 1}) then
    return nil, "no free slot in your inventory for the Components blueprint book"
  end
  inv.insert({name = "blueprint-book", count = 1})  -- audit: 30
  for i = 1, #inv do
    local st = inv[i]
    if is_book(st) and (st.label == nil or st.label == "") then
      st.label = M.BOOK  -- audit: 30
      return st, true
    end
  end
  return nil, "the blueprint book could not be made"
end

local function book_inventory(book)
  return try(function() return book.get_inventory(defines.inventory.item_main) end)
end

local function find_print(binv, label)
  if binv == nil then return nil end
  for i = 1, #binv do
    local st = binv[i]
    if is_blueprint(st) and st.label == label then return st end
  end
  return nil
end

local function new_print(binv)
  binv.insert({name = "blueprint", count = 1})  -- audit: 30
  for i = 1, #binv do
    local st = binv[i]
    if is_blueprint(st) and (st.label == nil or st.label == "")
       and not try(function() return st.is_blueprint_setup() end) then
      return st
    end
  end
  return nil
end

local function direction_name(v)
  for name, value in pairs(defines.direction) do
    if value == v then return name end
  end
  return "north"
end

local function instant(start)
  return {interrupt_on = {}, start = start, tick = function() return {status = "finished"} end,
          report = function(ctx) return ctx.slot.report or {} end, stop = function() end}
end

local function bad(detail) return {error = "bad_args", detail = detail} end

local function check_label(label)
  return type(label) == "string" and label ~= "" and #label <= MAX_LABEL
end

M.store = instant(function(ctx, args)
  if not check_label(args.label) then
    return bad("label must be a string of 1 to " .. MAX_LABEL .. " characters")
  end
  local o = args.origin
  if type(o) ~= "table" or not (targets.finite(o.x) and targets.finite(o.y)) then
    return bad("origin {x, y} (numbers) is required")
  end
  if args.description ~= nil and (type(args.description) ~= "string"
                                  or #args.description > MAX_DESCRIPTION) then
    return bad("description must be a string of at most " .. MAX_DESCRIPTION .. " characters")
  end
  local plan, why = build_plan.parse(ctx, {entities = args.entities, lines = args.lines})
  if plan == nil then return bad(why) end
  local ents = {}
  for _, e in ipairs(plan.entries) do
    local be = {name = e.name, position = {x = e.x - o.x, y = e.y - o.y},
                direction = defines.direction[e.direction or "north"], recipe = e.recipe,
                type = e.type}
    if e.module_items ~= nil then
      local proto = prototypes.entity[e.name]
      be.items = proto and module_slots.insert_plan(proto.type, e.module_items) or nil
    end
    ents[#ents + 1] = be
  end
  local book, made = ensure_book(ctx)
  if book == nil then
    ctx.slot.report = {detail = made}
    return {status = "blocked", reason = "inventory_full"}
  end
  local binv = book_inventory(book)
  if binv == nil then return bad("the book has no inventory") end
  local bp = find_print(binv, args.label)
  local created = false
  local all = {}
  if bp ~= nil and args.append == true then
    for _, be in ipairs(try(function() return bp.get_blueprint_entities() end) or {}) do
      all[#all + 1] = be
    end
  end
  if bp == nil then
    bp = new_print(binv)
    created = true
    if bp == nil then return bad("no room for another blueprint in the book") end
  end
  for _, be in ipairs(ents) do all[#all + 1] = be end
  for i, be in ipairs(all) do be.entity_number = i end
  if all[1] ~= nil and (all[1].tags == nil or all[1].tags.ap_x == nil) then
    all[1].tags = {ap_x = all[1].position.x, ap_y = all[1].position.y}
  end
  bp.set_blueprint_entities(all)  -- audit: 30
  bp.label = args.label  -- audit: 30
  if args.description ~= nil then
    pcall(function() bp.blueprint_description = args.description end)  -- audit: 30
  end
  if type(args.icon) == "string" then
    local kind = prototypes.item[args.icon] and "item" or (prototypes.fluid[args.icon] and "fluid")
    if kind then
      pcall(function()
        bp.preview_icons = {{index = 1, signal = {type = kind, name = args.icon}}}  -- audit: 30
      end)
    end
  end
  local stored = try(function() return bp.get_blueprint_entity_count() end) or #all
  ctx.slot.report = {book = M.BOOK, label = args.label, entities = stored,
                     created = created or nil, book_created = made or nil}
  return {status = "finished"}
end)

M.remove = instant(function(ctx, args)
  local label, prefix = args.label, args.prefix
  if not check_label(label) and not check_label(prefix) then
    return bad("label or prefix (a string) is required")
  end
  local removed = {}
  local book = M.find_book(ctx)
  local binv = book and book_inventory(book)
  if binv ~= nil then
    for i = 1, #binv do
      local st = binv[i]
      local l = is_blueprint(st) and st.label or nil
      if l ~= nil and (l == label or (prefix ~= nil and l:sub(1, #prefix) == prefix)) then
        removed[#removed + 1] = l
        st.clear()  -- audit: 30
      end
    end
  end
  ctx.slot.report = {removed = removed}
  return {status = "finished"}
end)

M.list = instant(function(ctx, args)
  local out = {}
  local book = M.find_book(ctx)
  local binv = book and book_inventory(book)
  if binv ~= nil then
    for i = 1, #binv do
      local st = binv[i]
      if is_blueprint(st) and st.label then
        out[#out + 1] = {label = st.label,
                         entities = try(function() return st.get_blueprint_entity_count() end),
                         description = try(function() return st.blueprint_description end)}
      end
    end
  end
  ctx.slot.report = {book = book and M.BOOK or nil, labels = out}
  return {status = "finished"}
end)

-- The blueprint's entities as build_plan entries with the origin at x, y.
local function entries_at(bp, x, y)
  local list = try(function() return bp.get_blueprint_entities() end) or {}
  local dx, dy = 0, 0
  for _, be in ipairs(list) do
    if be.tags and targets.finite(be.tags.ap_x) and targets.finite(be.tags.ap_y) then
      dx, dy = be.tags.ap_x - be.position.x, be.tags.ap_y - be.position.y
      break
    end
  end
  local out = {}
  for i, be in ipairs(list) do
    local proto = prototypes.entity[be.name]
    local items = proto and build_plan.placing_items(proto) or {}
    local e = {index = i, name = be.name, item = items[1], x = x + be.position.x + dx,
               y = y + be.position.y + dy, direction = direction_name(be.direction or 0),
               type = be.type, recipe = be.recipe, module_items = module_slots.from_plan(be.items)}
    if items[1] ~= nil and build_plan.snap_entry(e) then out[#out + 1] = e end
  end
  return out
end

M.place = {interrupt_on = {}, tick = function() return {status = "finished"} end,
           report = function(ctx) return ctx.slot.report or {} end, stop = function() end}
function M.place.start(ctx, args)
  if not check_label(args.label) then return bad("label (a blueprint in the book) is required") end
  if not (targets.finite(args.x) and targets.finite(args.y)) then
    return bad("x and y (numbers: where the blueprint's origin goes) are required")
  end
  local book = M.find_book(ctx)
  if book == nil then return bad("you hold no Components blueprint book") end
  local bp = find_print(book_inventory(book), args.label)
  if bp == nil then return bad("the Components book has no blueprint " .. args.label) end
  local entries = entries_at(bp, args.x, args.y)
  if #entries == 0 then return bad("the blueprint " .. args.label .. " is empty") end
  local surface = nil
  if args.surface ~= nil then
    local why
    surface, why = surfaces.lookup(ctx.character.force, args.surface, ctx.character)
    if surface == nil then return bad(why) end
  end
  return build_plan_ghosts.start(ctx, {entries = entries, skip_built = true, lines = {},
                                       surface = surface}, build_plan.existing)
end

M.actions = {blueprint_store = M.store, blueprint_remove = M.remove,
             blueprint_list = M.list, blueprint_place = M.place}

return M
