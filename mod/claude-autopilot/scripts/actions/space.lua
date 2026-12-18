-- Rocket silos, space platforms, hubs and cargo landing pads: the clicks of their windows. Instant,
-- as for a player: all at the command's start (honesty.lua's audit list, item 24), no tick runs.
--
--   rocket_silo {unit_number, auto_launch?, transitional_requests?, load?, unload?, launch?}: a
--     rocket silo's window, within reach. auto_launch: its "launch automatically" checkbox;
--     transitional_requests: "request items for the platform in orbit"; load [{item, count}]: items
--     from your inventory into the rocket's cargo slot (only once the rocket stands: status
--     rocket_ready); unload true: the cargo back into your inventory; launch true: the Launch
--     button (status rocket_ready only), the cargo flies to orbit; a starter pack goes to the
--     platform waiting for it (platform: its name or index; default the only one waiting);
--     other cargo goes to orbit, or with platform to that platform's hub.
--     Applied in that order.
--   platform_create {planet, name?}: the "new space platform" button: a platform waits above that
--     planet for its starter pack, which is launched from a silo there (put space-platform-starter-pack
--     in the rocket's cargo and launch it). Needs the space-platform technology and the planet
--     unlocked.
--   platform_schedule {platform, records?, paused?, go_to?}: a platform's schedule (name or
--     index), records [{station (a space location's name), wait? = [{type, ...}], unload?}]
--     replacing it ([] clears), paused (the pause button), go_to (record number to head for).
--     Wait conditions: time {seconds}, inactivity {seconds}, full, empty, not_empty,
--     item_count {item, comparator?, count}, fluid_count {fluid, comparator?, count},
--     all_requests_satisfied, any_request_not_satisfied, any_request_zero, passenger_present,
--     passenger_not_present, damage_taken {damage}; compare? = "and" | "or".
--   platform_requests {platform, requests?, construction_requests?}: the hub's requests from the
--     planet it orbits, [{item, count}] replacing its manual section ([] clears), and the hub's
--     "request missing construction materials" checkbox.
--   landing_pad_requests {unit_number, requests}: the same for a cargo landing pad, within reach.
--   platform_build {platform, entities?, tiles?}: ghosts on the platform's surface, as in remote
--     view; the hub builds them from its inventory. entities [{name, x, y, direction?, recipe?}]
--     (platform coordinates: the hub is at 0,0), tiles [{x, y} | {x1, y1, x2, y2 (exclusive)},
--     tile? = "space-platform-foundation"].
--
-- Refused with nothing changed: bad_args (error, no command): missing / bad arguments, unknown
-- platform, planet, item, not a silo / pad; blocked: out_of_reach (silo, pad), not_ready (launch
-- or load before the rocket stands), launch_refused, no_cargo, locked (planet or technology not
-- there), no_surface (the platform has no hub yet).
-- Reports: rocket_silo {entity, silo = <space.silo_row>, loaded?, unloaded?, launched?, ticks =
-- 0}; platform_* {platform = <space.platform_row>, ...}; landing_pad_requests {entity, requests}.

local ghosts = require("scripts.ghosts")
local honesty = require("scripts.honesty")
local space = require("scripts.space")
local targets = require("scripts.target")

local actions = {}

local MAX_RECORDS = 40
local MAX_WAITS = 10
local MAX_REQUESTS = 40
local MAX_COUNT = 4000000000
local MAX_ENTITIES = 200
local MAX_TILES = 600
local MAX_SECONDS = 86400
local MAX_NAME = 200
local DIRECTIONS = {north = true, east = true, south = true, west = true}
local TILE = "space-platform-foundation"

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function bad(detail) return {error = "bad_args", detail = detail} end

local function blocked(reason, detail, report)
  report = report or {}
  report.detail = detail
  return {status = "blocked", reason = reason, report = report}
end

local function brief(e)
  return {name = e.name, unit_number = e.unit_number,
          position = {x = e.position.x, y = e.position.y}}
end

local function known_item(name)
  return type(name) == "string" and name ~= ""
         and get(function() return prototypes.item[name].name end) ~= nil
end

local function known_location(name)
  return type(name) == "string" and name ~= ""
         and get(function() return prototypes.space_location[name].name end) ~= nil
end

local function force_of(ctx) return ctx.character.force end

-- The platform named by args.platform (name or index), or nil and a bad_args result.
local function find_platform(ctx, args)
  local which = args.platform
  if which == nil or (type(which) ~= "string" and type(which) ~= "number") then
    return nil, bad("platform (its name or index, from platforms) is required")
  end
  local p = space.find_platform(force_of(ctx), which)
  if p == nil then return nil, bad("no platform " .. tostring(which)) end
  return p
end

local function find_entity(ctx, args, type_, what)
  local e, why = targets.find_remote(ctx, args.unit_number, args.surface, type_)
  if e == nil then return nil, bad(why) end
  if e.type ~= type_ then return nil, bad(e.name .. " is not " .. what) end
  return e
end

local function reach(ctx, e)
  local ok, d = honesty.reach_entity(ctx.character, e)
  if ok then return nil end
  return blocked("out_of_reach", string.format("%s is %s tiles away (to its edge); reach is %s: "
                 .. "walk closer", e.name, d and (math.floor(d * 100 + 0.5) / 100) or "?",
                 ctx.character.reach_distance), {target = brief(e)})
end

local function whole(v, lo, hi)
  return targets.finite(v) and v == math.floor(v) and v >= lo and v <= hi
end

-- requests [{item, count}] -> list, or nil and a bad_args result.
local function parse_requests(list)
  if type(list) ~= "table" then return nil, bad("requests must be a list of {item, count}") end
  local out, seen = {}, {}
  for _, r in ipairs(list) do
    if type(r) ~= "table" or not known_item(r.item) then
      return nil, bad("each request is {item, count}; not an item: "
                      .. tostring(type(r) == "table" and r.item or r))
    end
    if not whole(r.count, 1, MAX_COUNT) then
      return nil, bad("count of " .. r.item .. " must be a positive integer")
    end
    if seen[r.item] then return nil, bad("duplicate request for " .. r.item) end
    seen[r.item] = true
    out[#out + 1] = {item = r.item, count = r.count}
  end
  if #out > MAX_REQUESTS then return nil, bad("at most " .. MAX_REQUESTS .. " requests") end
  return out
end

-- The first manual section of the entity's logistic sections (what its window edits).
local function manual_section(e)
  local ls = get(function() return e.get_logistic_sections() end)
  if ls == nil then return nil end
  for _, sec in ipairs(get(function() return ls.sections end) or {}) do
    if get(function() return sec.is_manual end) ~= false then return sec end
  end
  return ls.add_section()  -- audit: 24
end

local function apply_requests(e, list)
  local sec = manual_section(e)
  if sec == nil then return false end
  local n = math.max(get(function() return sec.filters_count end) or 0, #list)
  for i = 1, n do
    sec.clear_slot(i)  -- audit: 24
  end
  for i, r in ipairs(list) do
    sec.set_slot(i, {value = {name = r.item, quality = "normal", comparator = "="},  -- audit: 24
                     min = r.count})
  end
  return true
end

---------------------------------------------------------------------------- rocket_silo

actions.rocket_silo = {interrupt_on = {}}
function actions.rocket_silo.start(ctx, args)
  local e, err = find_entity(ctx, args, "rocket-silo", "a rocket silo")
  if e == nil then return err end
  for _, k in ipairs({"auto_launch", "transitional_requests", "unload", "launch"}) do
    if args[k] ~= nil and type(args[k]) ~= "boolean" then return bad(k .. " must be true or false") end
  end
  if args.platform ~= nil and type(args.platform) ~= "string" and type(args.platform) ~= "number" then
    return bad("platform must be a platform's name or index")
  end
  local load = nil
  if args.load ~= nil then
    local why
    load, why = parse_requests(args.load)
    if load == nil then return why end
  end
  if args.auto_launch == nil and args.transitional_requests == nil and load == nil
     and not args.unload and not args.launch then
    return bad("give auto_launch, transitional_requests, load, unload and / or launch")
  end
  local needs_reach = (load ~= nil and #load > 0) or args.unload == true or args.launch == true
  local refused, is_remote = targets.reach_or_sight(ctx, e, not needs_reach)
  if refused then return refused end
  local c = ctx.character
  if args.auto_launch ~= nil then
    e.send_to_orbit_automatically = args.auto_launch  -- audit: 24
  end
  if args.transitional_requests ~= nil then
    e.use_transitional_requests = args.transitional_requests  -- audit: 24
  end
  local report = {entity = brief(e), ticks = 0}
  if is_remote then report.remote = true end
  local row = space.silo_row(e)
  local inv = e.get_inventory(defines.inventory.rocket_silo_rocket)
  if args.unload then
    if inv == nil then
      return blocked("no_cargo", "the silo has no rocket yet, so no cargo slot", {silo = row})
    end
    local back = {}
    for _, it in pairs(inv.get_contents()) do
      local n = inv.remove{name = it.name, count = it.count, quality = it.quality}  -- audit: 24
      if n > 0 then back[#back + 1] = {name = it.name, count = n, quality = it.quality} end
    end
    local overflow = honesty.give_items(c, back)  -- audit: 24
    report.unloaded = {}
    for _, s in ipairs(back) do report.unloaded[s.name] = (report.unloaded[s.name] or 0) + s.count end
    if #overflow > 0 then
      local spill = {}
      for _, s in ipairs(overflow) do
        inv.insert{name = s.name, count = s.count, quality = s.quality}  -- audit: 24
        spill[s.name] = s.count
      end
      report.unload_overflow = spill
    end
  end
  if load ~= nil and #load > 0 then
    if get(function() return e.rocket end) == nil then
      return blocked("not_ready", "the silo has no rocket yet (status " .. row.status
                     .. "): items go into the cargo slot once the rocket stands", {silo = row})
    end
    report.loaded = {}
    for _, r in ipairs(load) do
      local took = honesty.take_items(c, r.item, r.count)  -- audit: 24
      local put = took > 0 and e.insert{name = r.item, count = took} or 0  -- audit: 24
      if took > put then
        honesty.give_items(c, {{name = r.item, count = took - put}})  -- audit: 24
      end
      report.loaded[r.item] = put
      if put < r.count then
        report.load_short = report.load_short or {}
        report.load_short[r.item] = r.count - put
      end
    end
  end
  if args.launch then
    local status = space.silo_status_name(e.rocket_silo_status)
    if status ~= "rocket_ready" then
      return blocked("not_ready", "the silo's status is " .. status .. " (needs rocket_ready)",
                     {silo = space.silo_row(e)})
    end
    local cargo = space.silo_row(e).cargo
    -- a starter pack goes to a platform waiting for it (the one named, or the only one); the
    -- rest to orbit, where platforms with requests take it
    local dest = {type = defines.cargo_destination.orbit}
    if (cargo["space-platform-starter-pack"] or 0) > 0 or args.platform ~= nil then
      local target = nil
      if args.platform ~= nil then
        target = space.find_platform(force_of(ctx), args.platform)
        if target == nil then return bad("no platform " .. tostring(args.platform)) end
      else
        local waiting = {}
        for _, p in ipairs(space.platform_list(force_of(ctx))) do
          if space.state_name(p.state) == "waiting_for_starter_pack" then waiting[#waiting + 1] = p end
        end
        if #waiting == 1 then target = waiting[1] end
      end
      if target ~= nil then
        if (cargo["space-platform-starter-pack"] or 0) > 0 then
          dest = {type = defines.cargo_destination.space_platform, space_platform = target}
        elseif target.hub ~= nil and target.hub.valid then
          dest = {type = defines.cargo_destination.station, station = target.hub}
        else
          return blocked("no_surface", target.name .. " has no hub yet to deliver to",
                         {silo = space.silo_row(e)})
        end
      end
    end
    local ok = e.launch_rocket(dest)  -- audit: 24
    if not ok then
      return blocked("launch_refused", "the game did not launch the rocket", {silo = space.silo_row(e)})
    end
    report.launched = {cargo = cargo}
  end
  report.silo = space.silo_row(e)
  return {status = "finished", report = report}
end
function actions.rocket_silo.report(ctx) return {} end
function actions.rocket_silo.stop(ctx) end

---------------------------------------------------------------------------- platform_create

actions.platform_create = {interrupt_on = {}}
function actions.platform_create.start(ctx, args)
  if not known_location(args.planet) then
    return bad("planet must be a space location's name (e.g. nauvis), got " .. tostring(args.planet))
  end
  if args.name ~= nil and (type(args.name) ~= "string" or args.name == "" or #args.name > MAX_NAME) then
    return bad("name must be a text of 1 to " .. MAX_NAME .. " characters")
  end
  local force = force_of(ctx)
  local pack = "space-platform-starter-pack"
  if not known_item(pack) then return bad("this game has no " .. pack) end
  local recipe = get(function() return force.recipes[pack] end)
  if recipe ~= nil and not recipe.enabled then
    return blocked("locked", "the space-platform technology is not researched (the starter pack's "
                   .. "recipe is locked)")
  end
  if not get(function() return force.is_space_location_unlocked(args.planet) end) then
    return blocked("locked", args.planet .. " is not unlocked: platforms orbit unlocked planets")
  end
  if args.name ~= nil and space.find_platform(force, args.name) ~= nil then
    return bad("a platform called " .. args.name .. " exists")
  end
  local p = force.create_space_platform{name = args.name, planet = args.planet,  -- audit: 24
                                        starter_pack = pack}
  if p == nil or not p.valid then
    return blocked("launch_refused", "the game did not create a platform")
  end
  local row = space.platform_row(p, false)
  row.note = "launch a rocket with " .. pack .. " in its cargo from a silo on " .. args.planet
  return {status = "finished", report = {platform = row, ticks = 0}}
end
function actions.platform_create.report(ctx) return {} end
function actions.platform_create.stop(ctx) end

---------------------------------------------------------------------------- platform_schedule

local PLAIN = {full = true, empty = true, not_empty = true, passenger_present = true,
               passenger_not_present = true, all_requests_satisfied = true,
               any_request_not_satisfied = true, any_request_zero = true}
local COMPARATORS = {["<"] = "<", [">"] = ">", ["="] = "=", ["=="] = "=", [">="] = "≥",
                     ["<="] = "≤", ["!="] = "≠"}

local function wait_condition(w, where)
  if type(w) ~= "table" then return nil, where .. " must be {type, ...}" end
  local c = {type = w.type}
  if w.compare ~= nil then
    if w.compare ~= "and" and w.compare ~= "or" then
      return nil, where .. ": compare must be and or or"
    end
    c.compare_type = w.compare
  end
  if PLAIN[w.type] then return c end
  if w.type == "time" or w.type == "inactivity" then
    if not targets.finite(w.seconds) or w.seconds < 0 or w.seconds > MAX_SECONDS then
      return nil, where .. ": " .. w.type .. " needs seconds (0 to " .. MAX_SECONDS .. ")"
    end
    c.ticks = math.floor(w.seconds * 60 + 0.5)
    return c
  end
  if w.type == "damage_taken" then
    if not whole(w.damage, 1, 2000000000) then return nil, where .. ": damage_taken needs damage" end
    c.damage = w.damage
    return c
  end
  if w.type == "item_count" or w.type == "fluid_count" then
    local kind = w.type == "item_count" and "item" or "fluid"
    local name = w[kind]
    local known = kind == "item" and known_item(name)
                  or (type(name) == "string" and get(function() return prototypes.fluid[name].name end) ~= nil)
    if not known then return nil, where .. ": unknown " .. kind .. " " .. tostring(name) end
    local cmp = COMPARATORS[w.comparator or ">="]
    if cmp == nil then return nil, where .. ": comparator must be one of < > = >= <= !=" end
    if not whole(w.count, 0, 2000000000) then return nil, where .. ": count must be a whole number" end
    c.condition = {comparator = cmp, constant = w.count, first_signal = {type = kind, name = name}}
    return c
  end
  return nil, where .. ": type must be time, inactivity, full, empty, not_empty, item_count, "
              .. "fluid_count, all_requests_satisfied, any_request_not_satisfied, any_request_zero, "
              .. "passenger_present, passenger_not_present or damage_taken, got " .. tostring(w.type)
end

local function parse_records(force, list)
  if type(list) ~= "table" or #list > MAX_RECORDS then
    return nil, "records must be a list of at most " .. MAX_RECORDS .. " {station, wait?, unload?}"
  end
  local out = {}
  for i, r in ipairs(list) do
    local where = "records[" .. i .. "]"
    if type(r) ~= "table" or not known_location(r.station) then
      return nil, where .. ".station must be a space location's name"
    end
    if not get(function() return force.is_space_location_unlocked(r.station) end) then
      return nil, where .. ": " .. r.station .. " is not unlocked (see platforms.locations)"
    end
    local waits = {}
    if r.wait ~= nil then
      if type(r.wait) ~= "table" or #r.wait > MAX_WAITS then
        return nil, where .. ".wait must be a list of at most " .. MAX_WAITS .. " conditions"
      end
      for j, w in ipairs(r.wait) do
        local c, why = wait_condition(w, where .. ".wait[" .. j .. "]")
        if c == nil then return nil, why end
        waits[#waits + 1] = c
      end
    end
    out[i] = {station = r.station, wait_conditions = waits, allows_unloading = r.unload ~= false}
  end
  return out
end

actions.platform_schedule = {interrupt_on = {}}
function actions.platform_schedule.start(ctx, args)
  local p, err = find_platform(ctx, args)
  if p == nil then return err end
  if args.records == nil and args.paused == nil and args.go_to == nil then
    return bad("give records, paused and / or go_to")
  end
  if args.paused ~= nil and type(args.paused) ~= "boolean" then return bad("paused must be true or false") end
  local records
  if args.records ~= nil then
    local why
    records, why = parse_records(force_of(ctx), args.records)
    if records == nil then return bad(why) end
  end
  local count = records and #records or get(function() return p.get_schedule().get_record_count() end) or 0
  if args.go_to ~= nil and not whole(args.go_to, 1, math.max(count, 1)) then
    return bad("go_to must be a record number from 1 to " .. count)
  end
  local sched = p.get_schedule()
  if records ~= nil then
    sched.clear_records()  -- audit: 24
    for _, r in ipairs(records) do
      sched.add_record{station = r.station, wait_conditions = r.wait_conditions,  -- audit: 24
                       allows_unloading = r.allows_unloading}
    end
  end
  if args.paused ~= nil then p.paused = args.paused end  -- audit: 24
  if args.go_to ~= nil then sched.go_to_station(args.go_to) end  -- audit: 24
  return {status = "finished", report = {platform = space.platform_row(p, false), ticks = 0}}
end
function actions.platform_schedule.report(ctx) return {} end
function actions.platform_schedule.stop(ctx) end

---------------------------------------------------------------------------- platform_requests

actions.platform_requests = {interrupt_on = {}}
function actions.platform_requests.start(ctx, args)
  local p, err = find_platform(ctx, args)
  if p == nil then return err end
  if args.requests == nil and args.construction_requests == nil then
    return bad("give requests ([{item, count}], [] to clear) and / or construction_requests")
  end
  local list
  if args.requests ~= nil then
    local why
    list, why = parse_requests(args.requests)
    if list == nil then return why end
  end
  if args.construction_requests ~= nil and type(args.construction_requests) ~= "boolean" then
    return bad("construction_requests must be true or false")
  end
  local hub = p.hub
  if hub == nil or not hub.valid then
    return blocked("no_surface", p.name .. " has no hub yet (state " .. space.state_name(p.state)
                   .. "): launch its starter pack first")
  end
  if list ~= nil and not apply_requests(hub, list) then return bad("the hub has no logistic requests") end
  if args.construction_requests ~= nil then
    hub.request_missing_construction_materials = args.construction_requests  -- audit: 24
  end
  return {status = "finished", report = {platform = space.platform_row(p, false), ticks = 0}}
end
function actions.platform_requests.report(ctx) return {} end
function actions.platform_requests.stop(ctx) end

---------------------------------------------------------------------------- landing_pad_requests

actions.landing_pad_requests = {interrupt_on = {}}
function actions.landing_pad_requests.start(ctx, args)
  local e, err = find_entity(ctx, args, "cargo-landing-pad", "a cargo landing pad")
  if e == nil then return err end
  local list, why = parse_requests(args.requests)
  if list == nil then return why end
  local refused, is_remote = targets.reach_or_sight(ctx, e, true)
  if refused then return refused end
  if not apply_requests(e, list) then return bad(e.name .. " has no logistic requests") end
  local report = {entity = brief(e), requests = space.requests_of(e), ticks = 0}
  if is_remote then report.remote = true end
  return {status = "finished", report = report}
end
function actions.landing_pad_requests.report(ctx) return {} end
function actions.landing_pad_requests.stop(ctx) end

---------------------------------------------------------------------------- platform_build

actions.platform_build = {interrupt_on = {}}
function actions.platform_build.start(ctx, args)
  local p, err = find_platform(ctx, args)
  if p == nil then return err end
  local ents, tiles = args.entities or {}, args.tiles or {}
  if type(ents) ~= "table" or type(tiles) ~= "table" or (#ents == 0 and #tiles == 0) then
    return bad("give entities [{name, x, y, direction?, recipe?}] and / or tiles [{x, y} | "
               .. "{x1, y1, x2, y2}]")
  end
  if #ents > MAX_ENTITIES then return bad("at most " .. MAX_ENTITIES .. " entities") end
  for i, e in ipairs(ents) do
    if type(e) ~= "table" or type(e.name) ~= "string" or not targets.finite(e.x)
       or not targets.finite(e.y) then
      return bad("entities[" .. i .. "] must be {name, x, y, direction?, recipe?}")
    end
    if e.direction ~= nil and not DIRECTIONS[e.direction] then
      return bad("entities[" .. i .. "].direction must be north, east, south or west")
    end
  end
  local list = {}
  for i, t in ipairs(tiles) do
    local where = "tiles[" .. i .. "]"
    if type(t) ~= "table" then return bad(where .. " must be {x, y} or {x1, y1, x2, y2}") end
    local name = t.tile or TILE
    if t.x1 ~= nil then
      for _, k in ipairs({"x1", "y1", "x2", "y2"}) do
        if not whole(t[k], -100000, 100000) then return bad(where .. "." .. k .. " must be a whole number") end
      end
      if t.x2 <= t.x1 or t.y2 <= t.y1 then return bad(where .. ": x2 > x1 and y2 > y1 are required") end
      for x = t.x1, t.x2 - 1 do
        for y = t.y1, t.y2 - 1 do
          list[#list + 1] = {name = name, x = x, y = y}
          if #list > MAX_TILES then return bad("at most " .. MAX_TILES .. " tiles") end
        end
      end
    else
      if not whole(t.x, -100000, 100000) or not whole(t.y, -100000, 100000) then
        return bad(where .. " must be {x, y} (whole tile numbers)")
      end
      list[#list + 1] = {name = name, x = t.x, y = t.y}
      if #list > MAX_TILES then return bad("at most " .. MAX_TILES .. " tiles") end
    end
  end
  local surface = get(function() return p.surface end)
  if surface == nil or p.hub == nil then
    return blocked("no_surface", p.name .. " has no surface yet (state " .. space.state_name(p.state)
                   .. "): launch its starter pack first")
  end
  -- tiles: a ghost may need its neighbour's ghost or tile; repeat while some get placed
  local placed_tiles, existing, pending = 0, 0, list
  for _ = 1, 8 do
    local retry = {}
    for _, t in ipairs(pending) do
      local r = ghosts.place_tile(ctx, {name = t.name, x = t.x, y = t.y, surface = surface})
      if r.error then return bad(r.detail) end
      if r.tile then
        if r.unchanged then existing = existing + 1 else placed_tiles = placed_tiles + 1 end
      else
        t.why = r.detail
        retry[#retry + 1] = t
      end
    end
    if #retry == #pending then pending = retry break end
    pending = retry
    if #pending == 0 then break end
  end
  local report = {platform = space.platform_row(p), ticks = 0,
                  tiles = {placed = placed_tiles, existing = existing, refused = #pending}}
  if #pending > 0 then
    report.tiles.first_refused = {x = pending[1].x, y = pending[1].y, detail = pending[1].why}
  end
  local placed, refused = {}, {}
  for i, e in ipairs(ents) do
    local dir = e.direction and defines.direction[e.direction] or nil
    local r = ghosts.place(ctx, {name = e.name, x = e.x, y = e.y, direction = dir, recipe = e.recipe,
                                 surface = surface})
    if r.error then return bad("entities[" .. i .. "]: " .. r.detail) end
    if r.ghost then
      placed[#placed + 1] = r.ghost
    else
      refused[#refused + 1] = {index = i, name = e.name, reason = r.reason, detail = r.detail}
    end
  end
  report.ghosts = placed
  if #refused > 0 then report.refused = refused end
  local all_refused = (#ents > 0 and #placed == 0) or false
  if all_refused and placed_tiles == 0 and #list == 0 then
    return blocked(refused[1].reason or "cannot_place", refused[1].detail, report)
  end
  if #list > 0 and placed_tiles + existing == 0 and #ents == 0 then
    return blocked("cannot_place", report.tiles.first_refused.detail, report)
  end
  return {status = "finished", report = report}
end
function actions.platform_build.report(ctx) return {} end
function actions.platform_build.stop(ctx) end

return {actions = actions}
