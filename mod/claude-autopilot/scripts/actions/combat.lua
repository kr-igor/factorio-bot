-- shoot, attack_base and use_item: the character's gun and capsules, as a player uses them
-- (honesty.lua audit item 25; the shooting itself is scripts/combat.lua).
--
-- shoot {unit_number | x, y, duration_s?}: aim at an enemy the character can see and hold the
--   shoot-enemy key at its position: `shooting_state` every tick (the game's range, reloading,
--   ammo use and damage). Runs per tick; ends when the target dies (finished), the character has no ammo it can fire
--   (blocked / no_ammo), or duration_s (default 10, at most 120) passes (blocked / timeout). A
--   target out of the gun's range at the start is refused (blocked / out_of_range: walk closer);
--   x, y name the enemy nearest that point (within 3 tiles). Only enemy-force entities.
--   Report: {kills, ammo_used (rounds), damage_taken, health, target = {name, unit_number, alive,
--   health?}, gun, ticks}. Enemies' hits do not interrupt it (it fires back by design).
--
-- attack_base {x, y, retreat_health? = 0.4}: clear the enemy base seen around (x, y) (the
--   spawners and worms within BASE_RADIUS of that point). Walks (walk.lua's steps) to within gun
--   range, shoots nearby biters first, then worms, then spawners, nearest first. Retreats (walks
--   back to where it started, firing back at what chases it) when the health fraction drops under
--   retreat_health, the ammo runs out, or MAX_TICKS pass. Ends: finished with cleared = true;
--   blocked / retreated (report.retreat_reason: health | no_ammo | timeout); blocked / no_base
--   (nothing of a base seen there); blocked / no_gun, no_ammo (refused at the start); blocked /
--   no_path (no known target can be walked to).
--   Report: {cleared, kills = {units, worms, spawners}, ammo_used, damage_taken, health_start,
--   health, retreat_reason?, remaining = {spawners, worms}, position, ticks}.
--
-- use_item {item, x?, y?}: the capsule use of the character's hands: a capsule item from the main
--   inventory (raw-fish heals the character; a grenade, poison or slowdown capsule is thrown at
--   x, y within its range). Instant. blocked / no_item, not_a_capsule, out_of_range, cooldown,
--   uncharted (the target position is not on the map). Report: {used, count_left, health_before,
--   health_after, position?}.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")
local combat = require("scripts.combat")
local bases = require("scripts.bases")
local walk = require("scripts.actions.walk")

local M = {}

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function dist(a, b)
  local dx, dy = a.x - b.x, a.y - b.y
  return math.sqrt(dx * dx + dy * dy)
end
local function finite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end
local function blocked(reason, detail, report)
  report = report or {}
  report.detail = detail
  return {status = "blocked", reason = reason, report = report}
end

local function health_of(c) return try(function() return c.health end) end

-- Accumulates ammo and health lost this tick into slot.tally.
local function track(c, slot)
  local t = slot.tally
  local total = combat.ammo_total(c)
  if slot.last_total and total < slot.last_total then
    t.ammo_used = t.ammo_used + (slot.last_total - total)
  end
  slot.last_total = total
  local hp = health_of(c)
  if type(hp) == "number" then
    if slot.last_hp and hp < slot.last_hp then t.damage_taken = t.damage_taken + (slot.last_hp - hp) end
    slot.last_hp = hp
  end
end

local function stop_firing(ctx)
  combat.cease(ctx.character)
end

---------------------------------------------------------------------------- shoot

local shoot = {interrupt_on = {}, defends_itself = true}
local MAX_DURATION_S, DEFAULT_DURATION_S = 120, 10

local function find_target(c, args)
  if args.unit_number ~= nil then
    local e = try(function() return game.get_entity_by_unit_number(args.unit_number) end)
    if e ~= nil and e.valid then return e end
    -- the game's lookup does not find every enemy unit: look among the enemies near the character
    local list = try(function()
      return c.surface.find_entities_filtered{position = c.position, radius = bases.MAX_RADIUS,
                                              force = "enemy", type = combat.ENEMY_TYPES}
    end)
    for _, x in ipairs(list or {}) do
      if x.valid and x.unit_number == args.unit_number then return x end
    end
    return nil
  end
  local list = try(function()
    return c.surface.find_entities_filtered{position = {x = args.x, y = args.y}, radius = 3,
                                            force = "enemy", type = combat.ENEMY_TYPES}
  end)
  local best, bd = nil, math.huge
  for _, e in ipairs(list or {}) do
    local d = dist(e.position, {x = args.x, y = args.y})
    if e.valid and d < bd then best, bd = e, d end
  end
  return best
end

function shoot.start(ctx, args)
  local c = ctx.character
  local has_id = args.unit_number ~= nil
  if has_id then
    if not (finite(args.unit_number) and args.unit_number >= 1 and
            args.unit_number == math.floor(args.unit_number)) then
      return {error = "bad_args", detail = "unit_number must be a positive integer"}
    end
  elseif not (finite(args.x) and finite(args.y)) then
    return {error = "bad_args", detail = "give the target's unit_number, or x and y"}
  end
  local dur = args.duration_s
  if dur == nil then dur = DEFAULT_DURATION_S end
  if not finite(dur) or dur <= 0 or dur > MAX_DURATION_S then
    return {error = "bad_args", detail = "duration_s must be a number from 0 to " .. MAX_DURATION_S}
  end
  local target = find_target(c, args)
  if target == nil or not target.valid then
    return blocked("no_target", has_id and "no such entity" or "no enemy near that point")
  end
  if not combat.shootable(c, target) then
    return blocked("not_enemy", "that is not an enemy you can see (only enemy units, worms and "
                   .. "spawners on the map or near you)")
  end
  if not combat.has_gun(c) then return blocked("no_gun", "you wear no gun") end
  local gun = combat.gun(c)
  if gun == nil then
    return blocked("no_ammo", "no gun you wear has ammunition it fires in its ammo slot")
  end
  local gap = combat.gap(c, target)
  if gap > gun.range - combat.RANGE_MARGIN then
    return blocked("out_of_range", "the target is " .. r1(gap) .. " tiles away, your " .. gun.gun
                   .. " reaches " .. gun.range, {distance = r1(gap), range = gun.range})
  end
  local slot = ctx.slot
  slot.target, slot.target_name, slot.target_unit = target, target.name, target.unit_number
  slot.until_tick = game.tick + math.floor(dur * 60)
  slot.tally = combat.new_tally()
  slot.gun = gun.gun
  slot.last_total = combat.ammo_total(c)
  slot.last_hp = health_of(c)
  slot.killed = false
  slot.start_hp = slot.last_hp
end

function shoot.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local target = slot.target
  if target == nil or not target.valid then
    slot.killed = true
    track(c, slot)
    return {status = "finished"}
  end
  local gun = combat.gun(c)
  if gun == nil then
    track(c, slot)
    return {status = "blocked", reason = "no_ammo"}
  end
  if game.tick >= slot.until_tick then
    track(c, slot)
    return {status = "blocked", reason = "timeout"}
  end
  if combat.in_range(c, target, gun) then
    combat.fire(c, gun, target)
    slot.fired = true
  else
    combat.cease(c)
    slot.out_of_range_ticks = (slot.out_of_range_ticks or 0) + 1
  end
  track(c, slot)
  return nil
end

function shoot.report(ctx)
  local c, slot = ctx.character, ctx.slot
  local t = slot.tally or combat.new_tally()
  local tg = slot.target
  local alive = tg ~= nil and tg.valid
  local thp = alive and try(function() return r1(tg.health) end) or nil
  local tr = {name = slot.target_name, unit_number = slot.target_unit, alive = alive,
              health = thp}
  local hp = (c and c.valid) and health_of(c) or nil
  local out = {kills = slot.killed and 1 or 0, ammo_used = math.floor(t.ammo_used + 0.5),
               damage_taken = r1(t.damage_taken), target = tr, gun = slot.gun,
               health = hp and r1(hp) or nil}
  if slot.out_of_range_ticks then out.out_of_range_ticks = slot.out_of_range_ticks end
  return out
end

function shoot.stop(ctx) stop_firing(ctx) end

M.shoot = shoot

---------------------------------------------------------------------------- attack_base

local attack = {interrupt_on = {}, defends_itself = true}
attack.BASE_RADIUS = 45
attack.MAX_TICKS = 18000          -- 5 game minutes
attack.RETREAT_TICKS = 900
attack.SCAN_TICKS = 15
attack.NEAR_UNIT_TILES = 10
attack.DEFAULT_RETREAT = 0.4
attack.STAND_OFF_MIN = 3

local FIXED_TYPES = {"unit-spawner", "turret"}

-- The base's fixed enemies (spawners, worms) the character sees within BASE_RADIUS of the centre.
local function scan_base(c, slot)
  local list = try(function()
    return c.surface.find_entities_filtered{position = slot.center, radius = attack.BASE_RADIUS,
                                            force = "enemy", type = FIXED_TYPES}
  end)
  local n = 0
  for _, e in ipairs(list or {}) do
    if e.valid and e.unit_number and combat.shootable(c, e) then
      if slot.known[e.unit_number] == nil then
        slot.known[e.unit_number] = {entity = e, kind = bases.kind_of(e), counted = false}
      end
      n = n + 1
    end
  end
  return n
end

local function sweep_known(slot)
  local alive = {spawners = 0, worms = 0}
  for _, k in pairs(slot.known) do
    if k.entity.valid then
      if k.kind == "spawner" then alive.spawners = alive.spawners + 1
      else alive.worms = alive.worms + 1 end
    elseif not k.counted then
      k.counted = true
      local key = k.kind == "spawner" and "spawners" or "worms"
      slot.kills[key] = slot.kills[key] + 1
    end
  end
  return alive
end

-- worms first, then spawners, the nearest to the character first; skipped ones (unreachable) last.
local function pick(c, slot)
  local best, bd, brank = nil, math.huge, 9
  for u, k in pairs(slot.known) do
    local e = k.entity
    if e.valid and not slot.skip[u] then
      local rank = k.kind == "worm" and 1 or 2
      local d = dist(c.position, e.position)
      if rank < brank or (rank == brank and d < bd) then best, bd, brank = e, d, rank end
    end
  end
  return best
end

local function walk_ctx(ctx, slot)
  return {character = ctx.character, slot = slot.w, note = ctx.note, force = ctx.force}
end

local function walk_to(ctx, slot, x, y, tol)
  slot.w = {}
  slot.w.goal = {x = x, y = y}
  local wctx = walk_ctx(ctx, slot)
  local res = walk.start(wctx, {x = x, y = y, tolerance = tol})
  slot.walking = true
  return res
end

local function stop_walking(ctx, slot)
  if slot.walking then
    walk.stop(walk_ctx(ctx, slot))
    slot.walking = false
  end
end

function attack.start(ctx, args)
  local c = ctx.character
  if not (finite(args.x) and finite(args.y)) then
    return {error = "bad_args", detail = "x and y must be finite numbers"}
  end
  local rh = args.retreat_health
  if rh == nil then rh = attack.DEFAULT_RETREAT end
  if not finite(rh) or rh < 0 or rh > 0.95 then
    return {error = "bad_args", detail = "retreat_health must be a fraction from 0 to 0.95"}
  end
  if not combat.has_gun(c) then return blocked("no_gun", "you wear no gun") end
  if combat.gun(c) == nil then
    return blocked("no_ammo", "no gun you wear has ammunition it fires in its ammo slot")
  end
  local slot = ctx.slot
  slot.center = {x = args.x, y = args.y}
  slot.known = {}
  slot.skip = {}
  slot.kills = {units = 0, worms = 0, spawners = 0}
  slot.tally = combat.new_tally()
  slot.retreat_frac = rh
  slot.start_pos = {x = c.position.x, y = c.position.y}
  slot.start_hp = health_of(c)
  slot.last_hp = slot.start_hp
  slot.last_total = combat.ammo_total(c)
  slot.phase = "fight"
  if scan_base(c, slot) == 0 then
    return blocked("no_base", "no spawner or worm seen within " .. attack.BASE_RADIUS
                   .. " tiles of that point (the map and your sight show none)")
  end
end

local function begin_retreat(ctx, slot, reason)
  local c = ctx.character
  stop_walking(ctx, slot)
  combat.cease(c)
  slot.phase, slot.retreat_reason, slot.retreat_tick = "retreat", reason, game.tick
  ctx.note("retreat", {reason = reason, health = health_of(c)})
  local res = walk_to(ctx, slot, slot.start_pos.x, slot.start_pos.y, 3)
  if res ~= nil then slot.walking = false end  -- already there, or refused: ends below
end

local function done_retreat()
  return {status = "blocked", reason = "retreated"}
end

local function retreat_tick(ctx, slot)
  local c = ctx.character
  combat.defend(c, slot.tally)  -- fire back at what chases (hit-driven)
  if slot.w == nil or not slot.walking or game.tick - slot.retreat_tick >= attack.RETREAT_TICKS then
    return done_retreat()
  end
  if slot.w.path == nil and slot.w.path_id == nil then return done_retreat() end
  local res = walk.tick(walk_ctx(ctx, slot))
  if res then return done_retreat() end
  return nil
end

function attack.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  slot.ticks = (slot.ticks or 0) + 1
  track(c, slot)
  if slot.phase == "retreat" then return retreat_tick(ctx, slot) end

  if combat.health_frac(c) < slot.retreat_frac then return begin_retreat(ctx, slot, "health") end
  local gun = combat.gun(c)
  if gun == nil then return begin_retreat(ctx, slot, "no_ammo") end
  if slot.ticks >= attack.MAX_TICKS then return begin_retreat(ctx, slot, "timeout") end

  local target = slot.target
  if target ~= nil and not target.valid then
    if slot.target_kind == "unit" then slot.kills.units = slot.kills.units + 1 end
    target, slot.target = nil, nil
  end
  -- retarget: nearby biters first, else worms, then spawners
  if target == nil or slot.ticks % attack.SCAN_TICKS == 0 then
    scan_base(c, slot)
    local alive = sweep_known(slot)
    local unit = combat.nearest(c, combat.MOBILE_TYPES, attack.NEAR_UNIT_TILES)
    local t, kind = nil, nil
    if unit ~= nil then t, kind = unit, "unit" else t = pick(c, slot) end
    if t == nil then
      if alive.spawners + alive.worms == 0 then
        stop_walking(ctx, slot)
        combat.cease(c)
        return {status = "finished"}
      end
      return {status = "blocked", reason = "no_path"}
    end
    if t ~= slot.target then
      slot.target, slot.target_kind = t, kind or bases.kind_of(t)
      stop_walking(ctx, slot)
      slot.walk_goal = nil
    end
    target = slot.target
  end

  if combat.in_range(c, target, gun) then
    stop_walking(ctx, slot)
    combat.fire(c, gun, target)
    return nil
  end
  -- out of range: walk toward it (the stand point is on the line from the target)
  combat.cease(c)
  if not slot.walking or slot.walk_goal == nil then
    local d = dist(c.position, target.position)
    local off = math.max(attack.STAND_OFF_MIN, gun.range - 3)
    local k = d > 0 and off / d or 0
    local gx = target.position.x + (c.position.x - target.position.x) * k
    local gy = target.position.y + (c.position.y - target.position.y) * k
    slot.walk_goal = {x = gx, y = gy}
    local res = walk_to(ctx, slot, gx, gy, 1.5)
    if res and res.status == "blocked" or res and res.error then
      slot.walking = false
      slot.skip[target.unit_number or 0] = true
      slot.target = nil
      return nil
    end
    if res and res.status == "finished" then slot.walking = false end
    return nil
  end
  local res = walk.tick(walk_ctx(ctx, slot))
  if res then
    slot.walking = false
    if res.status == "blocked" then
      slot.skip[target.unit_number or 0] = true
      slot.target = nil
    end
    slot.walk_goal = nil
  end
  return nil
end

function attack.on_event(ctx, name, ev)
  local slot = ctx.slot
  if name ~= "path" or slot.w == nil or ev.id ~= slot.w.path_id then return nil end
  local res = walk.on_event(walk_ctx(ctx, slot), name, ev)
  if res and res.status == "blocked" then
    slot.walking = false
    if slot.phase == "retreat" then return done_retreat() end
    if slot.target ~= nil and slot.target.valid then
      slot.skip[slot.target.unit_number or 0] = true
    end
    slot.target, slot.walk_goal = nil, nil
  end
  return nil
end

function attack.report(ctx)
  local c, slot = ctx.character, ctx.slot
  local alive = {spawners = 0, worms = 0}
  for _, k in pairs(slot.known or {}) do
    if k.entity.valid then
      if k.kind == "spawner" then alive.spawners = alive.spawners + 1 else alive.worms = alive.worms + 1 end
    end
  end
  local t = slot.tally or combat.new_tally()
  local pos = (c and c.valid) and c.position or slot.start_pos
  local hp = c and c.valid and health_of(c) or nil
  local kills = slot.kills or {units = 0, worms = 0, spawners = 0}
  local cleared = slot.known ~= nil and alive.spawners + alive.worms == 0 and slot.phase ~= "retreat"
  return {cleared = cleared, kills = kills, ammo_used = math.floor(t.ammo_used + 0.5),
          damage_taken = r1(t.damage_taken), health_start = slot.start_hp and r1(slot.start_hp),
          health = hp and r1(hp), retreat_reason = slot.retreat_reason, remaining = alive,
          position = pos and {x = r1(pos.x), y = r1(pos.y)} or nil}
end

function attack.stop(ctx)
  local slot = ctx.slot
  if slot.walking then
    walk.stop(walk_ctx(ctx, slot))
    slot.walking = false
  end
  combat.cease(ctx.character)
end

M.attack_base = attack

---------------------------------------------------------------------------- use_item

local use_item = {interrupt_on = {}}

local function capsule_of(item)
  return try(function() return prototypes.item[item].capsule_action end)
end

function use_item.start(ctx, args)
  local c = ctx.character
  local item = args.item
  if type(item) ~= "string" or not try(function() return prototypes.item[item].name end) then
    return {error = "bad_args", detail = "item must be a known item name (e.g. raw-fish, grenade)"}
  end
  local x, y = args.x, args.y
  if (x ~= nil or y ~= nil) and not (finite(x) and finite(y)) then
    return {error = "bad_args", detail = "x and y must both be finite numbers"}
  end
  local ca = capsule_of(item)
  if try(function() return prototypes.item[item].type end) ~= "capsule" or ca == nil then
    return blocked("not_a_capsule", item .. " is not a capsule (raw-fish, grenades, ...)")
  end
  local main = try(function() return c.get_main_inventory() end)
  local stack = main and main.find_item_stack(item)
  if stack == nil then return blocked("no_item", "you have no " .. item, {have = 0}) end
  local kind = try(function() return ca.type end)
  local target = {x = c.position.x, y = c.position.y}
  local report = {used = item}
  if kind ~= "use-on-self" then
    if x == nil then
      return {error = "bad_args", detail = item .. " is thrown: give x and y"}
    end
    target = {x = x, y = y}
    local range = try(function() return ca.attack_parameters.range end) or 20
    local d = dist(c.position, target)
    if d > range then
      return blocked("out_of_range", "that point is " .. r1(d) .. " tiles away, " .. item
                     .. " reaches " .. range, {distance = r1(d), range = range})
    end
    if not honesty.sight(c.force, c.surface).position(target) and d > bases.SIGHT_TILES then
      return blocked("uncharted", "that point is not on your map")
    end
    report.position = {x = r1(x), y = r1(y)}
  end
  local d = storage.combat_use or {}
  storage.combat_use = d
  local cd = try(function() return ca.attack_parameters.cooldown end) or 0
  if d[item] and game.tick - d[item] < cd then
    return blocked("cooldown", item .. " can be used again in " .. (cd - (game.tick - d[item]))
                   .. " ticks", {ticks = cd - (game.tick - d[item])})
  end
  local before = main.get_item_count(item)
  report.health_before = health_of(c) and r1(health_of(c)) or nil
  local ok = stack.use_capsule(c, target)  -- audit: 25
  if ok == false then return blocked("cannot_use", item .. " cannot be used there now") end
  d[item] = game.tick
  local after = main.get_item_count(item)
  if after >= before then
    main.remove{name = item, count = 1}  -- audit: 25
    after = main.get_item_count(item)
  end
  report.count_left = after
  report.health_after = health_of(c) and r1(health_of(c)) or nil
  return {status = "finished", report = report}
end

M.use_item = use_item

M.actions = {shoot = shoot, attack_base = attack, use_item = use_item}
return M
