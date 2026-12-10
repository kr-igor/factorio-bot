-- The mod's own cost, measured with the game's profiler (helpers.create_profiler; LuaProfiler).
-- Measurement only: nothing here changes the game, and nothing a run reads depends on it.
--
-- A LuaProfiler's time can't be read as a number in Lua; it prints as a localised string
-- ("Duration: 0.0123ms"). So a reply carrying one is printed as a localised string (bridge.lua):
-- the companion reads the number back (autopilot/perf.py).
--
--   perf.wrap(name, fn)  fn, timed: every call's time is added to bucket `name` (on_tick parts and
--                        event handlers). The buckets live in this module's locals (not storage):
--                        they start empty after a load.
--   perf.read(reset)     {since_tick, ticks, buckets = {name = {calls}}}, profilers: {key =
--                        LuaProfiler} with <name>_total and <name>_per_tick (total / ticks); with
--                        reset the buckets start again.
--   perf.timer()         a running profiler (nil when the game has none: the Lua tests' fake).

local perf = {}

local buckets = {}   -- name -> {acc = LuaProfiler (stopped), calls = n}
local since_tick = nil
local scratch = nil  -- the profiler each wrapped call is timed with

local function can_profile()
  return helpers ~= nil and helpers.create_profiler ~= nil
end

function perf.timer()
  if not can_profile() then return nil end
  return helpers.create_profiler()
end

local function bucket(name)
  local b = buckets[name]
  if b == nil then
    b = {acc = helpers.create_profiler(true), calls = 0}
    buckets[name] = b
  end
  return b
end

function perf.wrap(name, fn)
  return function(...)
    if not can_profile() then return fn(...) end
    if since_tick == nil and game then since_tick = game.tick end
    if scratch == nil then scratch = helpers.create_profiler(true) end
    local s = scratch
    s.reset()
    fn(...)
    s.stop()
    local b = bucket(name)
    b.acc.add(s)
    b.calls = b.calls + 1
  end
end

function perf.read(reset)
  local now = game.tick
  local since = since_tick or now
  local ticks = now - since
  local out = {since_tick = since, ticks = ticks, buckets = {}}
  local profilers = {}
  for name, b in pairs(buckets) do
    out.buckets[name] = {calls = b.calls}
    profilers[name .. "_total"] = b.acc
    if ticks > 0 then
      local per = helpers.create_profiler(true)
      per.add(b.acc)
      per.divide(ticks)
      profilers[name .. "_per_tick"] = per
    end
  end
  if reset then
    buckets = {}
    since_tick = now
  end
  return out, profilers
end

return perf
