-- The character's own crafting queue, watched. It reads only, and writes only mod storage
-- (storage.craft_watch); the game does every craft at the character's real crafting speed
-- (honesty.lua's audit list, item R).
--
-- A player queues hand crafts and keeps walking, mining and building while the queue works. The
-- mod's `craft` only queues (begin_crafting); after that the queue is the game's. This module
-- watches it so Claude can see it:
--   look(c)        once per running tick (runner.on_tick), when a command ends, and on
--                  observe_self: what finished since the last look (the game only takes crafts
--                  off the queue's head, so two looks are compared head first, as devtools'
--                  hand-craft parity does), and whether the queue is held (the head craft is
--                  done, progress 1, but its product does not fit in a full inventory: the game
--                  waits; HELD_TICKS ticks unchanged at progress 1 means held).
--   changing(c, phase)  around the mod's own begin_crafting / cancel_crafting ("before": look,
--                  "after": take the changed queue as the new base without counting it). It also
--                  notifies devtools (test server only), which counts the test character's
--                  finished crafts for the production statistics.
--   drain()        what finished (main crafts per recipe) and a new hold since the runner last
--                  asked: the runner turns them into the live command's events.
--   since_look()   main crafts per recipe finished since the last observe_self (then cleared).
--   finished(c, recipe | item)  main crafts of a recipe (or items made by them) finished since
--                  the run started: wait's `crafted` condition counts from a baseline.
--   describe(c)    the queue with each entry's ticks left (an estimate at the character's speed).
-- Counted are main crafts (the entries a craft command asked for); intermediates the game queued
-- for them (prerequisite entries) are not counted separately.

local honesty = require("scripts.honesty")

local crafting = {}

crafting.HELD_TICKS = 10

local function data()
  local w = storage.craft_watch
  if w == nil then
    w = {total = {}, since = {}, pending = {}}
    storage.craft_watch = w
  end
  return w
end

-- A new run starts with nothing watched.
function crafting.reset()
  storage.craft_watch = nil
end

function crafting.queue(c)
  if c == nil or not c.valid then return {} end
  local ok, q = pcall(function() return c.crafting_queue end)
  return (ok and q) or {}
end

function crafting.total(q)
  local n = 0
  for _, e in ipairs(q) do n = n + e.count end
  return n
end

function crafting.progress(c)
  local ok, p = pcall(function() return c.crafting_queue_progress end)
  return (ok and type(p) == "number" and p) or 0
end

-- The character's hand-crafting speed: 1 + its own modifier + the force's.
function crafting.speed(c)
  local ok, s = pcall(function()
    return 1 + (c.character_crafting_speed_modifier or 0)
             + (c.force.manual_crafting_speed_modifier or 0)
  end)
  if ok and type(s) == "number" and s > 0 then return s end
  return 1
end

local function energy(c, recipe)
  local ok, e = pcall(function() return c.force.recipes[recipe].energy end)
  if ok and type(e) == "number" then return e end
  ok, e = pcall(function() return prototypes.recipe[recipe].energy end)
  if ok and type(e) == "number" then return e end
  return 0.5
end

-- Game ticks for the rest of a craft at `progress`: on 2.1.25 progress reaches 1 and the product
-- arrives one tick later (a 0.5 s gear takes 31 ticks at speed 1).
local function craft_ticks(c, recipe, speed, progress)
  return math.ceil((1 - (progress or 0)) * energy(c, recipe) * 60 / speed - 1e-9) + 1
end

-- For each queue entry, the estimated game ticks from now until its last craft is done
-- (cumulative: the queue is worked from its head). Returns the list and the speed.
function crafting.schedule(c, q)
  local speed = crafting.speed(c)
  local t, out = 0, {}
  for i, e in ipairs(q) do
    if e.count > 0 then
      if i == 1 then
        t = t + craft_ticks(c, e.recipe, speed, crafting.progress(c))
              + (e.count - 1) * craft_ticks(c, e.recipe, speed, 0)
      else
        t = t + e.count * craft_ticks(c, e.recipe, speed, 0)
      end
    end
    out[i] = t
  end
  return out, speed
end

local function snapshot(q)
  local out = {}
  for _, e in ipairs(q) do
    out[#out + 1] = {recipe = e.recipe, count = e.count, prerequisite = e.prerequisite == true}
  end
  return out
end

local function same(a, b)
  if a == nil or b == nil or #a ~= #b then return false end
  for i = 1, #a do
    if a[i].recipe ~= b[i].recipe or a[i].count ~= b[i].count then return false end
  end
  return true
end

-- Main crafts finished between `old` and `new` ({recipe -> crafts}), or nil when `new` is not
-- `old` with crafts taken off its head (the queue changed some other way: nothing is counted).
local function finished_between(old, new)
  local k = #old - #new -- entries finished whole
  if k < 0 then return nil end
  for j = 1, #new do
    local o, n = old[k + j], new[j]
    if n.recipe ~= o.recipe or (j == 1 and n.count > o.count) or (j > 1 and n.count ~= o.count) then
      return nil
    end
  end
  local done = {}
  local function add(e, n)
    if not e.prerequisite and n > 0 then done[e.recipe] = (done[e.recipe] or 0) + n end
  end
  for i = 1, k do add(old[i], old[i].count) end
  if #new > 0 then add(old[k + 1], old[k + 1].count - new[1].count) end
  return done
end

local function add_to(t, done)
  for r, n in pairs(done) do t[r] = (t[r] or 0) + n end
end

-- Compare the queue with the last look: count what finished, note a hold.
function crafting.look(c)
  local w = data()
  if c == nil or not c.valid then
    w.unit, w.queue, w.held_since, w.held = nil, nil, nil, nil
    return
  end
  local q = snapshot(crafting.queue(c))
  local p = crafting.progress(c)
  if w.unit == c.unit_number and w.queue then
    local done = finished_between(w.queue, q)
    if done then
      add_to(w.total, done)
      add_to(w.since, done)
      add_to(w.pending, done)
    end
  end
  if #q > 0 and p >= 1 - 1e-6 and w.unit == c.unit_number and same(q, w.queue) then
    w.held_since = w.held_since or game.tick
  elseif not (#q > 0 and p >= 1 - 1e-6) then
    w.held_since = nil
  else
    w.held_since = game.tick
  end
  local held = w.held_since ~= nil and game.tick - w.held_since >= crafting.HELD_TICKS
  if held and not w.held then w.pending_held = q[1].recipe end
  w.held = held or nil
  w.unit, w.queue = c.unit_number, q
end

-- Test server only: autopilot-devtools adds the playerless test character's finished hand crafts
-- to the production statistics (a player's are counted by the game) and must not take the mod's
-- own queue changes for finished crafts. Notifies only; the interface does not exist in a
-- player's game.
local function notify_devtools(c, phase)
  local ifs = remote.interfaces
  if ifs and ifs["autopilot-devtools"] and ifs["autopilot-devtools"].crafting_queue_changing then
    remote.call("autopilot-devtools", "crafting_queue_changing", c, phase)
  end
end

-- Around the mod's own begin_crafting / cancel_crafting.
function crafting.changing(c, phase)
  notify_devtools(c, phase)
  if phase == "before" then
    crafting.look(c)
  elseif c ~= nil and c.valid then
    local w = data()
    w.unit, w.queue = c.unit_number, snapshot(crafting.queue(c))
    w.held_since, w.held = nil, nil
  end
end

-- {done = {recipe -> crafts} or nil, held = recipe or nil} since the last drain; cleared.
function crafting.drain()
  local w = data()
  local done = next(w.pending) and w.pending or nil
  local held = w.pending_held
  w.pending, w.pending_held = {}, nil
  return {done = done, held = held}
end

-- Main crafts per recipe finished since the last call (observe_self); cleared.
function crafting.since_look()
  local w = data()
  local s = w.since
  w.since = {}
  return s
end

-- Whether the queue is held now (a finished craft does not fit in the inventory).
function crafting.held()
  return data().held == true
end

-- Main crafts of `recipe` finished since the run started, or (item) the items their main
-- products made.
function crafting.finished(c, recipe, item)
  local w = data()
  if recipe then return w.total[recipe] or 0 end
  local n = 0
  for r, crafts in pairs(w.total) do
    local ok, rec = pcall(function() return c.force.recipes[r] end)
    local mp = ok and rec and honesty.main_product(rec)
    if mp and mp.name == item then n = n + crafts * mp.amount end
  end
  return n
end

-- Main crafts left in the queue of `recipe`, or (item) whose main product is `item`.
function crafting.left(c, recipe, item)
  local n = 0
  for _, e in ipairs(crafting.queue(c)) do
    if not e.prerequisite then
      local match = e.recipe == recipe
      if item then
        local ok, rec = pcall(function() return c.force.recipes[e.recipe] end)
        local mp = ok and rec and honesty.main_product(rec)
        match = mp ~= nil and mp ~= false and mp.name == item
      end
      if match then n = n + e.count end
    end
  end
  return n
end

-- The queue as observe_self shows it: [{recipe, count, prerequisite (only when true), progress
-- (the head entry's current craft, 0..1), ticks_left (estimated game ticks until the entry's
-- last craft is done, at the character's crafting speed)}], and the speed.
function crafting.describe(c)
  local q = crafting.queue(c)
  local sched, speed = crafting.schedule(c, q)
  local out = {}
  for i, e in ipairs(q) do
    local d = {recipe = e.recipe, count = e.count, ticks_left = sched[i]}
    if e.prerequisite then d.prerequisite = true end
    if i == 1 then d.progress = math.floor(crafting.progress(c) * 100 + 0.5) / 100 end
    out[#out + 1] = d
  end
  return out, speed
end

return crafting
