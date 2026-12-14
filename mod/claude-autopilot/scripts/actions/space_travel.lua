-- Travel between a planet and a space platform, as a player does (honesty.lua's audit list,
-- item 24). Measured on the test server (2.1.25, 2026-12-14): a character launched in a rocket
-- rides its cargo pod (character.cargo_pod) to the platform's hub, where it sits inside the hub
-- (character.hub; surface: the platform's, position the hub's; walking and teleport do nothing;
-- its inventory comes along). It leaves the hub only in a cargo pod down to the planet the
-- platform stands over, which lands on the planet's cargo landing pad if there is one, else on
-- the ground (the game picks the place).
--
--   ride_rocket {unit_number, platform?}: the player's enter key by a rocket silo whose rocket
--     stands ready, the platform picked in the silo's window and Launch: the character rides the
--     rocket to that platform's hub. Within the character's enter_vehicle_distance of the
--     silo's box (as entering a vehicle). The platform: one with a hub stopped over the silo's
--     planet (platform: its name or index; default the only one). Needs the force's
--     travel-to-space-platforms unlock (the first planet-discovery technology). Runs until the
--     character sits in the hub (the flight takes about 35 s of game time).
--   drop_to_planet {}: the hub window's drop-to-planet button: from the hub of a platform stopped
--     over a planet, the character drops in a cargo pod to that planet. Runs until it stands on
--     the ground (about 20 s of game time).
--
-- Blocked: out_of_reach (silo), not_ready (no rocket ready), no_platform (none with a hub over
-- this planet, or the one named is not there), locked (travel not researched), launch_refused,
-- not_in_hub, travelling (the platform is between stops), not_a_planet, drop_refused, timeout.
-- Reports: {platform = <space.platform_row>, surface, position} at the end; ticks.
--
-- On the test server there is no player: the game holds a player-less character in the hub for
-- good (no script call takes it out), so drop_to_planet asks devtools' stand-in
-- (drop_test_character), which does what the button does for a player. The real run always
-- presses the button: `player.land_on_planet()`.

local honesty = require("scripts.honesty")
local space = require("scripts.space")
local targets = require("scripts.target")

local actions = {}

local RIDE_TIMEOUT = 18000  -- 5 game minutes: the flight takes ~2000 ticks
local DROP_TIMEOUT = 18000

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

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function pos_of(p) return {x = r2(p.x), y = r2(p.y)} end

-- Where the character is: "hub" (inside a platform's hub), "pod" (in a rocket or cargo pod),
-- or nil (on the ground). The runner refuses actions a player cannot do there.
function actions.where(c)
  if c == nil or not c.valid then return nil end
  if get(function() return c.hub end) ~= nil then return "hub" end
  if get(function() return c.cargo_pod end) ~= nil then return "pod" end
  return nil
end

-- {where, platform?, pod_state?} for observe_self; nil on the ground.
function actions.describe(c)
  local w = actions.where(c)
  if w == nil then return nil end
  local out = {where = w}
  if w == "hub" then
    local p = get(function() return c.hub.surface.platform end)
    if p ~= nil then
      local loc = get(function() return p.space_location end)
      out.platform = {index = p.index, name = p.name, state = space.state_name(p.state),
                      location = loc and loc.name or nil}
    end
  else
    out.pod_state = get(function() return c.cargo_pod.cargo_pod_state end)
  end
  return out
end

-- The planet a surface belongs to (its name), or nil (a platform's surface).
local function planet_of(surface)
  return get(function() return surface.planet.name end)
end

local function ground_report(c)
  return {surface = c.surface.name, position = pos_of(c.position)}
end

---------------------------------------------------------------------------- ride_rocket

actions.ride_rocket = {interrupt_on = {}}
function actions.ride_rocket.start(ctx, args)
  local c = ctx.character
  if args.unit_number == nil then return bad("unit_number (the rocket silo's) is required") end
  if args.platform ~= nil and type(args.platform) ~= "string" and type(args.platform) ~= "number" then
    return bad("platform must be a platform's name or index")
  end
  local silo, why = targets.find(ctx, {unit_number = args.unit_number})
  if silo == nil then return bad(why) end
  if silo.type ~= "rocket-silo" then return bad(silo.name .. " is not a rocket silo") end
  if silo.force ~= c.force or silo.surface ~= c.surface then
    return bad(silo.name .. " is not your building on your surface")
  end
  local planet = planet_of(silo.surface)
  if planet == nil then return bad("the silo stands on no planet") end
  local force = c.force
  if get(function() return force.unlock_travel_to_space_platforms end) == false then
    return blocked("locked", "travel to space platforms is not researched yet (the first "
                   .. "planet-discovery technology unlocks it)")
  end
  -- the platforms the silo's window offers: built (a hub) and stopped over this planet
  local here, names = {}, {}
  for _, p in ipairs(space.platform_list(force)) do
    local hub = get(function() return p.hub end)
    local loc = get(function() return p.space_location.name end)
    if hub ~= nil and hub.valid and loc == planet then
      here[#here + 1] = p
      names[#names + 1] = p.name .. " (#" .. p.index .. ")"
    end
  end
  local target = nil
  if args.platform ~= nil then
    for _, p in ipairs(here) do
      if p.name == args.platform or p.index == args.platform then target = p end
    end
    if target == nil then
      return blocked("no_platform", tostring(args.platform) .. " is not a built platform stopped "
                     .. "over " .. planet .. (#names > 0 and ("; there: " .. table.concat(names, ", ")) or ""))
    end
  elseif #here == 1 then
    target = here[1]
  elseif #here == 0 then
    return blocked("no_platform", "no built platform (with a hub) is stopped over " .. planet ..
                   ": build one (platform_create, a starter pack by rocket) or bring one here")
  else
    return bad("several platforms are over " .. planet .. ": " .. table.concat(names, ", ") ..
               "; give platform")
  end
  local gap = honesty.box_distance(c.position, silo.bounding_box)
  local reach = get(function() return c.prototype.enter_vehicle_distance end) or 3
  if gap > reach then
    return blocked("out_of_reach", string.format("the silo is %.2f tiles away (to its edge); you "
                   .. "get in within %s: walk closer", gap, reach),
                   {target = {name = silo.name, unit_number = silo.unit_number,
                              position = pos_of(silo.position)}})
  end
  local status = space.silo_status_name(silo.rocket_silo_status)
  if status ~= "rocket_ready" then
    return blocked("not_ready", "the silo's status is " .. status .. " (needs rocket_ready)",
                   {silo = space.silo_row(silo)})
  end
  local ok = silo.launch_rocket({type = defines.cargo_destination.station,  -- audit: 24
                                 station = target.hub}, c)
  if not ok then
    return blocked("launch_refused", "the game did not launch the rocket", {silo = space.silo_row(silo)})
  end
  ctx.slot.platform = target.index
  ctx.slot.from = planet
  ctx.slot.tick = game.tick
end

local function platform_by_index(ctx, index)
  for _, p in ipairs(space.platform_list(ctx.character.force)) do
    if p.index == index then return p end
  end
  return nil
end

function actions.ride_rocket.tick(ctx)
  local c = ctx.character
  if c == nil or not c.valid then return nil end
  if actions.where(c) == "hub" then
    local p = platform_by_index(ctx, ctx.slot.platform)
    local report = ground_report(c)
    report.platform = p and space.platform_row(p, false) or nil
    report.from = ctx.slot.from
    return {status = "finished", report = report}
  end
  if game.tick - ctx.slot.tick > RIDE_TIMEOUT then
    return blocked("timeout", "the rocket has not reached the platform after " .. RIDE_TIMEOUT ..
                   " ticks", {where = actions.describe(c)})
  end
  return nil
end
function actions.ride_rocket.report(ctx)
  return {where = actions.describe(ctx.character), platform = ctx.slot.platform}
end
function actions.ride_rocket.stop(ctx) end

---------------------------------------------------------------------------- drop_to_planet

-- devtools' stand-in for a player-less test character (the test server); nil otherwise
local function test_stand_in()
  if not (script.active_mods or {})["autopilot-devtools"] then return nil end
  local ifs = remote.interfaces
  local i = ifs and ifs["autopilot-devtools"]
  if i == nil or not i.drop_test_character then return nil end
  return function(c, planet)
    return remote.call("autopilot-devtools", "drop_test_character", c, planet)
  end
end

actions.drop_to_planet = {interrupt_on = {}}
function actions.drop_to_planet.start(ctx, args)
  local c = ctx.character
  local hub = get(function() return c.hub end)
  if hub == nil then
    return blocked("not_in_hub", "you are not in a space platform's hub (ride_rocket takes you to one)")
  end
  local p = get(function() return hub.surface.platform end)
  if p == nil then return blocked("not_in_hub", "the hub belongs to no platform") end
  local loc = get(function() return p.space_location.name end)
  if loc == nil then
    local row = space.platform_row(p, false)
    return blocked("travelling", p.name .. " is between stops (" .. tostring(row.state) ..
                   (row.route and (", " .. row.route.from .. "->" .. row.route.to) or "") ..
                   "): wait until it stops over a planet", {platform = row})
  end
  if get(function() return game.planets[loc] end) == nil then
    return blocked("not_a_planet", p.name .. " is at " .. loc .. ", which is no planet to land on")
  end
  local ok
  if ctx.player ~= nil and ctx.player.valid then
    ok = ctx.player.land_on_planet()  -- audit: 24
  else
    local stand_in = test_stand_in()
    if stand_in == nil then
      return blocked("drop_refused", "only a player can drop from a hub (no player for this character)")
    end
    ok = stand_in(c, loc)
  end
  if not ok then
    return blocked("drop_refused", "the game did not drop you to " .. loc,
                   {platform = space.platform_row(p, false)})
  end
  ctx.slot.planet = loc
  ctx.slot.platform = p.index
  ctx.slot.tick = game.tick
end

function actions.drop_to_planet.tick(ctx)
  local c = ctx.character
  if c == nil or not c.valid then return nil end
  if actions.where(c) == nil and c.surface.name == ctx.slot.planet then
    local report = ground_report(c)
    local p = platform_by_index(ctx, ctx.slot.platform)
    report.platform = p and space.platform_row(p, false) or nil
    -- on a landing pad when one stands there (the game lands the pod on it)
    local pad = get(function()
      return c.surface.find_entities_filtered{type = "cargo-landing-pad", position = c.position,
                                              radius = 6, limit = 1}[1]
    end)
    if pad ~= nil then report.landing_pad = pad.unit_number end
    return {status = "finished", report = report}
  end
  if game.tick - ctx.slot.tick > DROP_TIMEOUT then
    return blocked("timeout", "the cargo pod has not landed after " .. DROP_TIMEOUT .. " ticks",
                   {where = actions.describe(c)})
  end
  return nil
end
function actions.drop_to_planet.report(ctx)
  return {where = actions.describe(ctx.character), planet = ctx.slot.planet}
end
function actions.drop_to_planet.stop(ctx) end

return {actions = {ride_rocket = actions.ride_rocket, drop_to_planet = actions.drop_to_planet},
        where = actions.where, describe = actions.describe}
