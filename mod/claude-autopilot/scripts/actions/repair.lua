-- repair {x, y, radius? = 20}: repair the character's force's damaged buildings around a point
-- by hand, as a player holding the repair click on each (honesty.lua audit item 32).
--
-- The buildings: every one of the force within `radius` (at most MAX_RADIUS) of (x, y) below full
-- health that the game lets a player repair (not flagged not-repairable), at most MAX_TARGETS.
-- Turrets, walls and gates first (damaged.lua's defence types), then the rest; within a rank the
-- nearest to the character, re-chosen after each one.
--
-- Each building: out of reach (honesty.reach_entity, the game's can_reach_entity) -> walk.lua's
-- steps toward it, stopping as soon as it is in reach; then, every tick until it is at full
-- health, what the game does for a player holding the repair click on it (apply below):
--
-- The game's rule (2.x), with its sources:
--   * health per durability = the pack's speed (RepairToolPrototype::speed, read as
--     LuaItemPrototype.speed: 2 for repair-pack) x the building's repair_speed_modifier
--     (EntityWithHealthPrototype, read as LuaEntityPrototype.repair_speed_modifier: 1 for most,
--     2 for stone-wall). lua-api.factorio.com RepairToolPrototype::speed: "Entity health repaired
--     per used ToolPrototype::durability. E.g. a repair tool with 5 durability and a repair speed
--     of 2 will restore 10 health. This is then multiplied by the
--     EntityWithHealthPrototype::repair_speed_modifier of the entity." The wiki's Repair pack
--     page: "Each repair pack repairs 600 health to a building, 2 per tool durability."
--   * durability per tick = 1 (DURABILITY_PER_TICK): a player's repair spends one durability a
--     tick whatever the pack's quality (quality adds durability, not speed: forum thread "Repair
--     speed should increase with quality repair packs"); so a repair-pack gives 2 health a tick
--     (120/s), 4 a tick on a stone wall. The API states no per-tick rate; 1 a tick is the one
--     consistent with the reported 40 s to repair a rare spidertron (4800 health / 120 per s).
--     The last tick spends only what the missing health needs (need / (speed x modifier)).
--   * the pack: the first repair-tool stack of the main inventory; its durability is drained
--     (LuaItemStack.drain_durability, which removes a pack when its durability is used up, as the
--     game does) and its quality's durability (get_durability(quality)) is what a full pack holds.
-- `character.repair_state = {repairing = true, position}` is set too (a player sees the repair
-- animation), but nothing depends on it: measured on 2.1.25, the game ignores repair_state for a
-- character no player is attached to (it reads back repairing = false), and with the player's
-- character driven by the script it did not repair either (every call ended cannot_repair "the
-- game did not repair gun-turret in reach for 180 ticks"). So the mod applies the rule itself, a
-- scripted stand-in for the player's click (honesty.lua audit item 32).
--
-- Ends: finished when none is left (report.repaired, packs_used, health_restored); blocked /
-- no_repair_packs (none at the start, or they ran out: report.remaining), nothing_damaged (none in
-- the area), under_attack (an enemy hit the character, or a biter came within the gun's range:
-- the command ends at once and the runner's self-defence, combat.lua, fights as between
-- commands), cannot_repair (a building in reach gained no health for NO_PROGRESS_TICKS: something
-- damages it as fast as it is repaired), timeout (MAX_TICKS). A building no walk gets within
-- reach of is skipped (report.skipped) and the next one is taken.
--
-- Report: {repaired, targets, remaining = [{name, unit_number, position, health_pct}] (<= 10),
-- remaining_total, skipped?, packs_used (packs' worth of durability spent, 0.01), packs_left,
-- health_restored, walked (tiles), ticks}.

local geom = require("scripts.geom")
local honesty = require("scripts.honesty")
local combat = require("scripts.combat")
local damaged = require("scripts.damaged")
local walk = require("scripts.actions.walk")

local repair = {interrupt_on = {}}

repair.DEFAULT_RADIUS = 20
repair.MAX_RADIUS = 64
repair.MAX_TARGETS = 200
repair.MAX_TICKS = 18000           -- 5 game minutes
repair.NO_PROGRESS_TICKS = 180
repair.WALK_TOLERANCE = 3
repair.MAX_LISTED = 10
repair.DURABILITY_PER_TICK = 1     -- the game's rule: one durability a tick (header)

local function try(f, ...)
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local function finite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end
local function r1(v) return math.floor(v * 10 + 0.5) / 10 end
local function r2(v) return math.floor(v * 100 + 0.5) / 100 end

local NOT_REPAIRED = {character = true, corpse = true, ["character-corpse"] = true,
                      ["entity-ghost"] = true, ["tile-ghost"] = true, ["item-entity"] = true,
                      ["item-request-proxy"] = true}

-- The repair-tool item names (repair packs and any modded ones), from the prototypes.
local tool_names = nil
local function tools()
  if tool_names then return tool_names end
  local out = {}
  local found = try(function()
    return prototypes.get_item_filtered{{filter = "type", type = "repair-tool"}}
  end)
  for name in pairs(found or {}) do out[#out + 1] = name end
  if #out == 0 then out = {"repair-pack"} end
  table.sort(out)
  tool_names = out
  return out
end

-- The repair packs in the main inventory.
local function pack_count(c)
  local inv = try(function() return c.get_main_inventory() end)
  if inv == nil then return 0 end
  local n = 0
  for _, name in ipairs(tools()) do n = n + inv.get_item_count(name) end
  return n
end

-- {count, durability}: the repair packs in the main inventory and their durability left, in
-- packs' worth (a stack's top pack may be partly used: LuaItemStack.durability, out of its
-- quality's full durability).
local function full_durability(s)
  return try(function() return s.prototype.get_durability(s.quality) end)
      or try(function() return s.prototype.get_durability() end) or 1
end
local function packs(c)
  local inv = try(function() return c.get_main_inventory() end)
  if inv == nil then return {count = 0, durability = 0} end
  local count, dur = 0, 0
  for _, name in ipairs(tools()) do
    local n = inv.get_item_count(name)
    if n > 0 then
      count = count + n
      dur = dur + n
      for i = 1, #inv do
        local s = inv[i]
        if s and s.valid_for_read and s.name == name then
          local d = try(function() return s.durability end)
          local full = full_durability(s)
          if type(d) == "number" and full > 0 then dur = dur - (full - d) / full end
        end
      end
    end
  end
  return {count = count, durability = dur}
end

-- The pack in hand: the first repair-tool stack of the main inventory, or nil.
local function pack_stack(c)
  local inv = try(function() return c.get_main_inventory() end)
  if inv == nil then return nil end
  for _, name in ipairs(tools()) do
    local s = try(function() return inv.find_item_stack(name) end)
    if s and s.valid_for_read then return s end
  end
  return nil
end

-- One tick of the player's repair click on `e` (the rule in the header): the health it gains,
-- the durability it takes from the pack in hand. Returns the health added (0 when none).
local function apply(c, e)
  local s = pack_stack(c)
  if s == nil then return 0 end
  local speed = try(function() return s.prototype.speed end) or 0
  local mod = try(function() return e.prototype.repair_speed_modifier end) or 1
  local per = speed * mod
  local hp, max = try(function() return e.health end), try(function() return e.max_health end)
  if not (finite(per) and per > 0 and finite(hp) and finite(max)) or hp >= max then return 0 end
  local full = full_durability(s)
  local have = (s.count - 1) * full + (try(function() return s.durability end) or full)
  local dur = math.min(repair.DURABILITY_PER_TICK, (max - hp) / per, have)
  if dur <= 0 then return 0 end
  local new = hp + dur * per
  if new > max - 1e-3 then new = max end
  e.health = new  -- audit: 32
  s.drain_durability(dur)  -- audit: 32
  return new - hp
end

local function repairable(e)
  if not e.valid or NOT_REPAIRED[e.type] or e.unit_number == nil then return false end
  local r = damaged.ratio(e)
  if r == nil or r >= 1 then return false end
  local flags = try(function() return e.prototype.flags end) or {}
  return not flags["not-repairable"]
end

local function rank(e) return damaged.is_defence(e) and 1 or 2 end

local function find(c, slot)
  local list = try(function()
    return c.surface.find_entities_filtered{position = slot.center, radius = slot.radius,
                                            force = c.force}
  end) or {}
  local out = {}
  for _, e in ipairs(list) do
    if repairable(e) then out[#out + 1] = e end
  end
  table.sort(out, function(a, b)
    if rank(a) ~= rank(b) then return rank(a) < rank(b) end
    return geom.distance(c.position, a.position) < geom.distance(c.position, b.position)
  end)
  while #out > repair.MAX_TARGETS do out[#out] = nil end
  return out
end

local function sub(ctx, wslot)
  return {player = ctx.player, character = ctx.character, slot = wslot, note = ctx.note,
          force = ctx.force}
end

local function let_go(c)
  if c and c.valid then
    pcall(function()
      c.repair_state = {repairing = false, position = c.position}  -- audit: 32
    end)
  end
end

local function close_walk(ctx)
  local slot = ctx.slot
  if slot.walk == nil then return end
  local wctx = sub(ctx, slot.walk)
  local rep = try(walk.report, wctx)
  if rep then slot.walked = slot.walked + (rep.distance_walked or 0) end
  walk.stop(wctx)
  slot.walk = nil
end

-- What the building in hand gained, added to the tally, and the hand let go.
local function close_target(ctx)
  local slot = ctx.slot
  local t = slot.target
  if t == nil then return end
  if t.entity.valid then
    local hp = try(function() return t.entity.health end)
    if hp and hp > t.start_hp then slot.restored = slot.restored + (hp - t.start_hp) end
  end
  let_go(ctx.character)
  slot.target = nil
end

-- The next building (nearest of the best rank), or nil when none is left.
local function pick(ctx)
  local slot, c = ctx.slot, ctx.character
  local best, bkey = nil, nil
  for _, e in ipairs(slot.list) do
    if e.valid and not slot.skip[e.unit_number] and repairable(e) then
      local key = rank(e) * 1e6 + geom.distance(c.position, e.position)
      if bkey == nil or key < bkey then best, bkey = e, key end
    end
  end
  return best
end

function repair.start(ctx, args)
  local c = ctx.character
  if not (finite(args.x) and finite(args.y)) then
    return {error = "bad_args", detail = "x and y must be finite numbers"}
  end
  local radius = args.radius
  if radius == nil then radius = repair.DEFAULT_RADIUS end
  if not finite(radius) or radius <= 0 or radius > repair.MAX_RADIUS then
    return {error = "bad_args", detail = "radius must be a number from 0 to " .. repair.MAX_RADIUS}
  end
  local slot = ctx.slot
  slot.center, slot.radius = {x = args.x, y = args.y}, radius
  slot.start_tick = game.tick
  slot.skip, slot.skipped, slot.repaired = {}, {}, 0
  slot.walked, slot.restored = 0, 0
  slot.list = find(c, slot)
  slot.targets = #slot.list
  slot.packs0 = packs(c)
  if #slot.list == 0 then
    slot.detail = "none of your buildings within " .. radius .. " tiles of that point is damaged"
    return {status = "blocked", reason = "nothing_damaged"}
  end
  if slot.packs0.count == 0 then
    slot.detail = "you carry no repair packs (craft repair-pack)"
    return {status = "blocked", reason = "no_repair_packs"}
  end
  if combat.hit_since(game.tick - combat.DEFEND_TICKS) then
    slot.detail = "you are under attack: fight or leave first"
    return {status = "blocked", reason = "under_attack"}
  end
end

local function skip(ctx, e, reason)
  local slot = ctx.slot
  slot.skip[e.unit_number] = true
  if #slot.skipped < repair.MAX_LISTED then
    slot.skipped[#slot.skipped + 1] = {unit_number = e.unit_number, name = e.name,
                                       reason = reason}
  end
end

-- Toward the building or at it: one tick.
local function work(ctx, e)
  local slot, c = ctx.slot, ctx.character
  if not honesty.reach_entity(c, e) then
    if slot.target then close_target(ctx) end
    if slot.walk == nil then
      if slot.walked_for == e.unit_number then
        skip(ctx, e, "out_of_reach")
        return nil
      end
      slot.walked_for = e.unit_number
      slot.walk = {}
      local res = walk.start(sub(ctx, slot.walk), {x = e.position.x, y = e.position.y,
                                                    tolerance = repair.WALK_TOLERANCE})
      if res and (res.error or res.status) then
        close_walk(ctx)
        if res.status ~= "finished" then skip(ctx, e, res.reason or "no_path") end
      end
      return nil
    end
    local res = walk.tick(sub(ctx, slot.walk))
    if res then close_walk(ctx) end
    return nil
  end
  close_walk(ctx)
  local t = slot.target
  if t == nil or t.entity ~= e then
    close_target(ctx)
    local hp = try(function() return e.health end) or 0
    t = {entity = e, start_hp = hp, best = hp, since = game.tick}
    slot.target = t
  end
  local hp = try(function() return e.health end) or 0
  if hp > t.best then t.best, t.since = hp, game.tick end
  if game.tick - t.since >= repair.NO_PROGRESS_TICKS then
    slot.detail = e.name .. " in reach gained no health for " .. repair.NO_PROGRESS_TICKS
                  .. " ticks"
    return {status = "blocked", reason = "cannot_repair"}
  end
  pcall(function()
    c.repair_state = {repairing = true, position = e.position}  -- audit: 32
  end)
  apply(c, e)
  return nil
end

function repair.tick(ctx)
  local slot, c = ctx.slot, ctx.character
  if combat.hit_since(slot.start_tick) then
    return {status = "blocked", reason = "under_attack"}
  end
  if game.tick - slot.start_tick >= repair.MAX_TICKS then
    return {status = "blocked", reason = "timeout"}
  end
  local t = slot.target
  if t and t.entity.valid and not repairable(t.entity) then
    close_target(ctx)
    slot.repaired = slot.repaired + 1
  elseif t and not t.entity.valid then
    close_target(ctx)
  end
  local e = pick(ctx)
  if e == nil then
    close_walk(ctx)
    if slot.repaired == 0 and #slot.skipped > 0 then
      return {status = "blocked", reason = "out_of_reach"}
    end
    return {status = "finished"}
  end
  if pack_count(c) == 0 then
    slot.detail = "the repair packs ran out"
    return {status = "blocked", reason = "no_repair_packs"}
  end
  return work(ctx, e)
end

function repair.on_event(ctx, name, ev)
  local slot = ctx.slot
  if slot.walk == nil then return nil end
  local res = walk.on_event(sub(ctx, slot.walk), name, ev)
  if res and res.status == "blocked" then
    local e = pick(ctx)
    close_walk(ctx)
    if e then skip(ctx, e, res.reason or "no_path") end
  end
  return nil
end

function repair.report(ctx)
  local slot, c = ctx.slot, ctx.character
  if slot.list == nil then return {} end
  local restored = slot.restored
  local t = slot.target
  if t and t.entity.valid then
    local hp = try(function() return t.entity.health end)
    if hp and hp > t.start_hp then restored = restored + (hp - t.start_hp) end
  end
  local left = {}
  for _, e in ipairs(slot.list) do
    if e.valid and repairable(e) then left[#left + 1] = e end
  end
  local remaining = {}
  for i = 1, math.min(#left, repair.MAX_LISTED) do remaining[i] = damaged.row(left[i]) end
  local now = (c and c.valid) and packs(c) or slot.packs0
  local walked = slot.walked
  if slot.walk then
    local rep = try(walk.report, sub(ctx, slot.walk))
    if rep then walked = walked + (rep.distance_walked or 0) end
  end
  local out = {repaired = slot.repaired, targets = slot.targets, remaining = remaining,
               remaining_total = #left, packs_used = r2(math.max(0, slot.packs0.durability
                                                                    - now.durability)),
               packs_left = now.count, health_restored = r1(restored), walked = r1(walked),
               detail = slot.detail}
  if #slot.skipped > 0 then out.skipped = slot.skipped end
  return out
end

function repair.stop(ctx)
  close_walk(ctx)
  close_target(ctx)
  let_go(ctx.character)
end

return repair
