-- craft {recipe, count, wait?}: hand-craft `count` crafts of a recipe through the character's own
-- crafting queue, as a player's click in the crafting menu does. craft_cancel {recipe?, count?}:
-- cancel queued crafts from the queue's tail, as a player's click on a queue slot does.
--
-- Refused before anything changes (checks in honesty.lua):
--   unknown recipe, count not a positive integer, wait not a boolean -> bad_args (no command)
--   recipe not enabled for the force / not hand-craftable -> blocked / recipe_unavailable
--   get_craftable_count < count                        -> blocked / missing_ingredients, with
--     `missing` (base items short after auto-crafting intermediates) and `craftable`.
-- Then `begin_crafting{recipe, count, silent = true}`: the game takes the ingredients and queues
-- the intermediates it auto-crafts (gears and a stone furnace for a burner mining drill). The
-- entries this command added are reported as `queued` ({recipe, count, prerequisite}).
--
-- wait false (the default): queued and done. The command finishes at once (ticks 0, the game
-- stays paused) and the queue goes on working, at the character's real speed, during whatever
-- runs next (walking, mining, building, service, wait), as a player's does while they play.
-- Report: {recipe, count, queued, queued_before (crafts ahead of ours, they finish first),
-- queue_position (the queue entry our first craft is in, 1 = being crafted), eta_ticks (an
-- estimate of the game ticks until our last craft is done, at the character's crafting speed;
-- they pass only while an action runs)}. Nothing ever cancels these crafts but craft_cancel
-- (below), the player (after Take back the queue is the player's own, as is everything the
-- character carries) and the game itself (a death: the game handles the queue).
--
-- wait true: the command runs until its crafts are done (the blocking form). The game crafts at
-- the character's real speed; the mod only watches. The queue is worked from its head, and this
-- command's crafts are its tail (begin_crafting appends, or adds to a last entry of the same
-- recipe), so crafts queued before this command (earlier background crafts, the player's own)
-- finish first and count towards `ticks`. With `ours` = the crafts this command added:
--   ours left = min(ours, crafts in the whole queue)
-- Finished when ours left is 0. `crafted` = crafts of the recipe done (its main product is in the
-- inventory: `produced`). Blocked / inventory_full when a finished craft can't go into a full
-- inventory (the game holds the queue at progress 1), no_progress when nothing moves for 120 ticks.
-- Every other end (take_back, cancel, run_ended, died, superseded, blocked) cancels this command's
-- crafts still in the queue with cancel_crafting, last entry first (the game cancels a craft's
-- queued intermediates with it and gives the ingredients back, as for a player). Crafts queued
-- before the command are left alone. Report: {recipe, count, queued, crafted, produced,
-- cancelled, queued_before, ticks}.
--
-- craft_cancel {recipe?, count?}: the rules, exactly.
--   Only main crafts are counted and cancelled (the queue entries a craft asked for). The
--   intermediates the game queued for them (prerequisite entries) are never cancelled on their
--   own: the game cancels them with their craft's entry when that entry goes whole; when only
--   part of an entry goes, they stay queued and their products come out as items.
--   recipe given: only main crafts of that recipe; none: main crafts of any recipe.
--   count given: that many of those crafts, from the queue's tail backwards (the last queued
--     first; the head entry's craft in progress last, its progress lost as a player's is);
--     more than are queued cancels all there are. None: all of them.
--   Each step is cancel_crafting{index, count} on the last matching entry; the game gives the
--   ingredients back to the inventory (and what does not fit at the character's feet, as for
--   a player).
--   Refused (nothing changed): bad_args for an unknown recipe or a count that is not a positive
--   integer; blocked / not_queued when no matching main craft is queued.
--   It runs at once (ticks 0, the game stays paused). A yielded `craft` with wait true is
--   superseded first (its crafts cancelled, as any new command does), so the tail is not its.
--   Report: {cancelled = {recipe -> crafts}, returned = {item -> count the inventory gained},
--   queue (what is left: [{recipe, count}])}.

local honesty = require("scripts.honesty")
local crafting = require("scripts.crafting")

local craft = {interrupt_on = {}}

local NO_PROGRESS_TICKS = 120

local queue_of, queue_total, progress_of = crafting.queue, crafting.total, crafting.progress

-- This command's part of the queue: crafts left in total, and crafts of the recipe itself left.
-- `later` crafts at the very end belong to a newer craft command (the one that superseded this
-- one: the runner starts it before ending this one).
local function ours_left(slot, q, later)
  later = later or 0
  local left = math.max(0, math.min(slot.ours, queue_total(q) - later))
  local skip, remaining, main = later, left, 0
  for i = #q, 1, -1 do
    if remaining <= 0 then break end
    local e = q[i]
    local n = e.count
    local skipped = math.min(n, skip)
    skip, n = skip - skipped, n - skipped
    local take = math.min(n, remaining)
    if e.recipe == slot.recipe and not e.prerequisite then main = main + take end
    remaining = remaining - take
  end
  return left, main
end

-- Crafts queued by a craft command newer than this one (storage.craft_newest, set by start).
local function later_than(slot)
  local newest = storage.craft_newest
  if newest and slot.seq and newest.seq > slot.seq then return newest.ours end
  return 0
end

local function positive_int(v)
  return type(v) == "number" and v == v and v >= 1 and v == math.floor(v) and v < 2 ^ 31
end

function craft.start(ctx, args)
  local name, count = args.recipe, args.count
  if type(name) ~= "string" or name == "" then
    return {error = "bad_args", detail = "recipe (a recipe name, e.g. iron-gear-wheel) is required"}
  end
  if not positive_int(count) then
    return {error = "bad_args", detail = "count must be a positive integer"}
  end
  if args.wait ~= nil and type(args.wait) ~= "boolean" then
    return {error = "bad_args", detail = "wait must be true or false"}
  end
  local c, slot = ctx.character, ctx.slot
  local recipe, refused = honesty.recipe_available(c, name)
  slot.recipe, slot.count, slot.ours, slot.queued = name, count, 0, {}
  slot.background = args.wait ~= true
  if refused and refused.error == "bad_args" then return refused end
  if refused then
    slot.detail = refused.detail
    return {status = "blocked", reason = refused.error}
  end
  local product = honesty.main_product(recipe)
  slot.product = product and product.name
  slot.per_craft = product and product.amount or 1

  local craftable = c.get_craftable_count(name)
  if craftable < count then
    slot.missing = honesty.craft_shortfall(c, recipe, count)
    slot.craftable = craftable
    return {status = "blocked", reason = "missing_ingredients"}
  end

  storage.craft_seq = (storage.craft_seq or 0) + 1
  slot.seq = storage.craft_seq
  crafting.changing(c, "before")
  local before = queue_of(c)
  slot.queued_before = queue_total(before)
  local started = c.begin_crafting{recipe = name, count = count, silent = true}  -- audit: P
  crafting.changing(c, "after")
  local after = queue_of(c)
  slot.ours = queue_total(after) - slot.queued_before
  storage.craft_newest = {seq = slot.seq, ours = math.max(slot.ours, 0)}
  slot.started = started
  -- What the game queued for this command: the entries past the old queue, and what was added to
  -- the old last entry when it was the same recipe.
  local last = before[#before]
  slot.position = #before + 1
  if last and after[#before] and after[#before].count > last.count then
    local merged = after[#before]
    slot.queued[#slot.queued + 1] = {recipe = last.recipe, count = merged.count - last.count,
                                     prerequisite = merged.prerequisite}
    slot.position = #before
  end
  for i = #before + 1, #after do
    local e = after[i]
    slot.queued[#slot.queued + 1] = {recipe = e.recipe, count = e.count,
                                     prerequisite = e.prerequisite}
  end
  if started < count then slot.count = started end
  if started == 0 or slot.ours <= 0 then
    slot.missing = honesty.craft_shortfall(c, recipe, count)
    slot.craftable = c.get_craftable_count(name)
    return {status = "blocked", reason = "missing_ingredients"}
  end
  if slot.background then
    local sched = crafting.schedule(c, after)
    slot.eta_ticks = sched[#after] or 0
    return {status = "finished"}
  end
end

function craft.tick(ctx)
  local c, slot = ctx.character, ctx.slot
  local q = queue_of(c)
  local left = ours_left(slot, q)
  if left <= 0 then return {status = "finished"} end
  local total, p = queue_total(q), progress_of(c)
  if slot.last_total ~= total or slot.last_progress ~= p then
    slot.last_total, slot.last_progress, slot.progress_tick = total, p, game.tick
  elseif game.tick - slot.progress_tick >= NO_PROGRESS_TICKS then
    local full = p >= 1 - 1e-6 -- the game holds a finished craft that does not fit
    return {status = "blocked", reason = full and "inventory_full" or "no_progress"}
  end
  return nil
end

function craft.report(ctx)
  local slot = ctx.slot
  local r = {recipe = slot.recipe, count = slot.count, queued = slot.queued,
             queued_before = slot.queued_before}
  if slot.missing then r.missing, r.craftable = slot.missing, slot.craftable end
  if slot.detail then r.detail = slot.detail end
  if slot.background then
    r.wait = false
    if (slot.ours or 0) > 0 then
      r.queue_position, r.eta_ticks = slot.position, slot.eta_ticks
    else
      r.crafted = 0
    end
    return r
  end
  local crafted
  if slot.final then
    crafted = slot.final.crafted
    r.cancelled = slot.final.cancelled
  elseif slot.ours > 0 and ctx.character and ctx.character.valid then
    local _, main = ours_left(slot, queue_of(ctx.character))
    crafted = slot.count - main
  else
    crafted = 0
  end
  r.crafted = crafted
  if slot.product then r.produced = {[slot.product] = crafted * slot.per_craft} end
  return r
end

-- Cancel this command's crafts still queued (from the last of them back) and freeze the report.
-- The total of the queue must drop by exactly our crafts left: cancelling a craft also cancels
-- its queued intermediates (all ours), so each step cancels at most what is still to go.
-- A background craft (wait false) is never cancelled here: its crafts are the queue's now.
function craft.stop(ctx)
  local c, slot = ctx.character, ctx.slot
  if slot.background or slot.final or (slot.ours or 0) <= 0 then return end
  if not (c and c.valid) then
    slot.final = {crafted = 0, cancelled = 0}
    return
  end
  crafting.changing(c, "before")
  local later = later_than(slot)
  local q = queue_of(c)
  local left, main = ours_left(slot, q, later)
  slot.final = {crafted = slot.count - main, cancelled = main}
  local target = queue_total(q) - left
  for _ = 1, 100 do
    q = queue_of(c)
    local total = queue_total(q)
    if total <= target then break end
    local skip, entry, avail = later, nil, 0
    for i = #q, 1, -1 do
      if skip >= q[i].count then
        skip = skip - q[i].count
      else
        entry, avail = q[i], q[i].count - skip
        break
      end
    end
    if entry == nil then break end
    local n = math.min(avail, total - target)
    local ok, err = pcall(function()
      c.cancel_crafting{index = entry.index, count = n}  -- audit: P
    end)
    if not ok then
      log("[claude-autopilot] cancel_crafting failed: " .. tostring(err))
      break
    end
  end
  crafting.changing(c, "after")
end

---------------------------------------------------------------------------- craft_cancel

local cancel = {interrupt_on = {}}
craft.cancel = cancel

local function main_inventory_counts(c)
  local out = {}
  local ok, inv = pcall(function() return c.get_main_inventory() end)
  if not ok or inv == nil then return out end
  for _, it in pairs(inv.get_contents()) do
    local q = it.quality
    if type(q) == "table" then q = q.name end
    local key = (q == nil or q == "normal") and it.name or (it.name .. "@" .. q)
    out[key] = (out[key] or 0) + it.count
  end
  return out
end

-- The last main entry of the queue matching `recipe` (any when nil).
local function last_match(q, recipe)
  for i = #q, 1, -1 do
    local e = q[i]
    if not e.prerequisite and e.count > 0 and (recipe == nil or e.recipe == recipe) then
      return e
    end
  end
  return nil
end

local function matching(q, recipe)
  local n = 0
  for _, e in ipairs(q) do
    if not e.prerequisite and (recipe == nil or e.recipe == recipe) then n = n + e.count end
  end
  return n
end

function cancel.start(ctx, args)
  local c, slot = ctx.character, ctx.slot
  local recipe, count = args.recipe, args.count
  if recipe ~= nil then
    if type(recipe) ~= "string" or recipe == "" then
      return {error = "bad_args", detail = "recipe must be a recipe name, e.g. iron-gear-wheel"}
    end
    local ok, r = pcall(function() return c.force.recipes[recipe] end)
    if not ok or r == nil then return {error = "bad_args", detail = "unknown recipe " .. recipe} end
  end
  if count ~= nil and not positive_int(count) then
    return {error = "bad_args", detail = "count must be a positive integer"}
  end
  slot.recipe, slot.asked, slot.cancelled, slot.returned = recipe, count, {}, {}
  -- A yielded blocking craft (wait true) is superseded now, before the tail is touched, so its
  -- own stop cancels only its own crafts.
  local live = storage.runner and storage.runner.live
  if live and live.kind == "craft" and live.status == "yielded" and live.slot
      and not live.slot.background then
    require("scripts.runner").interrupt("superseded")
  end
  local queued = matching(queue_of(c), recipe)
  if queued == 0 then return {status = "blocked", reason = "not_queued"} end
  local want = math.min(count or queued, queued)
  local inv_before = main_inventory_counts(c)
  crafting.changing(c, "before")
  for _ = 1, 1000 do
    if want <= 0 then break end
    local e = last_match(queue_of(c), recipe)
    if e == nil then break end
    local n = math.min(e.count, want)
    local ok, err = pcall(function()
      c.cancel_crafting{index = e.index, count = n}  -- audit: P
    end)
    if not ok then
      log("[claude-autopilot] cancel_crafting failed: " .. tostring(err))
      break
    end
    slot.cancelled[e.recipe] = (slot.cancelled[e.recipe] or 0) + n
    want = want - n
  end
  crafting.changing(c, "after")
  local inv_after = main_inventory_counts(c)
  for k, v in pairs(inv_after) do
    local d = v - (inv_before[k] or 0)
    if d ~= 0 then slot.returned[k] = d end
  end
  for k, v in pairs(inv_before) do
    if inv_after[k] == nil then slot.returned[k] = -v end
  end
  return {status = "finished"}
end

function cancel.tick(ctx)
  return {status = "finished"}
end

function cancel.report(ctx)
  local slot = ctx.slot
  local q = {}
  for _, e in ipairs(queue_of(ctx.character)) do
    q[#q + 1] = {recipe = e.recipe, count = e.count, prerequisite = e.prerequisite or nil}
  end
  return {recipe = slot.recipe, count = slot.asked, cancelled = slot.cancelled or {},
          returned = slot.returned or {}, queue = q}
end

function cancel.stop(ctx)
end

return craft
