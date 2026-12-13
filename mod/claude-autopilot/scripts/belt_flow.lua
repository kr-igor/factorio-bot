-- Measured belt flow for belt_line (reads only; writes mod storage: storage.belt_flow).
--
-- A read takes no game time, so a flow can't be measured inside it. Instead a belt_line read
-- puts a probe on one plain belt of the line (the belt asked about, or the nearest transport
-- belt to it along the line) and every SAMPLE_TICKS the probe reads that belt's transport lines
-- item by item (LuaTransportLine.get_detailed_contents: each item has a unique_id that stays
-- while it is on the line). An item seen at one sample and gone at the next left the belt (moved
-- on to the next belt, or taken by an inserter): the flow of a lane is the items that left it per
-- second, per item. A belt tile holds 4 items a lane and an item crosses it in at least 8 ticks
-- (turbo belt, 0.125 tiles a tick), so a sample every 2 ticks sees every item. The lane's
-- occupancy (items on it / 4 per tile of line) is averaged over the same samples.
--
-- Samples are summed in BIN_TICKS bins, the last MAX_BINS kept (a rolling window of 10 s). A
-- flow is told once MIN_TICKS were sampled (2 s); until then the read says when it will be. A
-- probe nobody read for EXPIRE_TICKS is dropped, at most MAX_PROBES are kept (the oldest read
-- goes). Every figure is what a player sees watching the belt.

local belt_flow = {}

belt_flow.SAMPLE_TICKS = 2
belt_flow.BIN_TICKS = 60
belt_flow.MAX_BINS = 10
belt_flow.MIN_TICKS = 120
belt_flow.EXPIRE_TICKS = 18000
belt_flow.MAX_PROBES = 8
local LANE_SLOTS = 4

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end
local function r2(v) return math.floor(v * 100 + 0.5) / 100 end

local function data()
  local d = storage.belt_flow
  if d == nil then
    d = {probes = {}}
    storage.belt_flow = d
  end
  return d
end

-- The items on each lane of belt `e` now: {left = {key = {name, count}}, right = ...} and the
-- item count per lane; nil when the game gives no item ids.
local function snapshot(e)
  local out, count, length = {left = {}, right = {}}, {left = 0, right = 0}, {left = 0, right = 0}
  local n = try(function() return e.get_max_transport_line_index() end) or 0
  for i = 1, n do
    local lane = ((i - 1) % 2 == 0) and "left" or "right"
    local line = try(function() return e.get_transport_line(i) end)
    if line then
      length[lane] = length[lane] + (try(function() return line.line_length end) or 1)
      local items = try(function() return line.get_detailed_contents() end)
      if items == nil then return nil end
      for _, it in pairs(items) do
        local name = try(function() return it.stack.name end)
        local c = try(function() return it.stack.count end) or 1
        if name and it.unique_id ~= nil then
          out[lane][i .. ":" .. it.unique_id] = {name = name, count = c}
          count[lane] = count[lane] + c
        end
      end
    end
  end
  return out, count, length
end

local function new_bin(t)
  return {t0 = t, out = {left = {}, right = {}}, occ = {left = 0, right = 0}, samples = 0}
end

local function sample(p, t)
  local cur, count, length = snapshot(p.e)
  if cur == nil then p.no_ids = true return end
  local bin = p.bins[#p.bins]
  if bin == nil or t - bin.t0 >= belt_flow.BIN_TICKS then
    bin = new_bin(t)
    p.bins[#p.bins + 1] = bin
    while #p.bins > belt_flow.MAX_BINS do table.remove(p.bins, 1) end
  end
  if p.last ~= nil then
    for _, lane in ipairs({"left", "right"}) do
      for k, it in pairs(p.last[lane]) do
        if cur[lane][k] == nil then
          bin.out[lane][it.name] = (bin.out[lane][it.name] or 0) + it.count
        end
      end
    end
  end
  for _, lane in ipairs({"left", "right"}) do
    bin.occ[lane] = bin.occ[lane] + count[lane] / math.max(1, length[lane] * LANE_SLOTS)
  end
  bin.samples = bin.samples + 1
  p.last, p.last_tick = cur, t
end

-- Every SAMPLE_TICKS (control.lua's on_tick): each probe samples its belt.
function belt_flow.on_tick()
  local d = storage.belt_flow
  if d == nil or next(d.probes) == nil then return end
  local t = game.tick
  for id, p in pairs(d.probes) do
    if not p.e.valid or t - p.read > belt_flow.EXPIRE_TICKS then
      d.probes[id] = nil
    elseif not p.no_ids then
      sample(p, t)
    end
  end
end

-- The probe on belt `e` (made now if there is none; the oldest read is dropped past MAX_PROBES)
-- and its measurement: nil, ready_in_s while fewer than MIN_TICKS were sampled; else
-- {ticks, lanes = {left = {flow_per_s, items_per_s = {item = n}, occupancy}, right = ...}}.
function belt_flow.measure(e)
  local d = data()
  local t = game.tick
  local p = d.probes[e.unit_number]
  if p == nil then
    local count, oldest = 0, nil
    for id, q in pairs(d.probes) do
      count = count + 1
      if oldest == nil or q.read < d.probes[oldest].read then oldest = id end
    end
    if count >= belt_flow.MAX_PROBES and oldest then d.probes[oldest] = nil end
    p = {e = e, made = t, read = t, bins = {}}
    d.probes[e.unit_number] = p
    sample(p, t)
  end
  p.read = t
  if p.no_ids then return nil, nil, "the game gives no item ids on this belt" end
  local first = p.bins[1]
  local span = first and (p.last_tick or t) - first.t0 or 0
  if span < belt_flow.MIN_TICKS then
    return nil, math.ceil((belt_flow.MIN_TICKS - span) / 60 * 10) / 10
  end
  local out = {ticks = span, lanes = {}}
  for _, lane in ipairs({"left", "right"}) do
    local items, total, occ, samples = {}, 0, 0, 0
    for _, b in ipairs(p.bins) do
      for k, v in pairs(b.out[lane]) do
        items[k] = (items[k] or 0) + v
        total = total + v
      end
      occ, samples = occ + b.occ[lane], samples + b.samples
    end
    local s = span / 60
    local per = {}
    for k, v in pairs(items) do per[k] = r2(v / s) end
    out.lanes[lane] = {flow_per_s = r2(total / s), items_per_s = per,
                       occupancy = r2(samples > 0 and math.min(1, occ / samples) or 0)}
  end
  return out
end

function belt_flow.reset() storage.belt_flow = nil end

return belt_flow
