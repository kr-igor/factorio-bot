-- Damaged defences: the force's turrets, walls and gates below full health. Reads only; it changes
-- nothing (honesty.lua's audit list, R). Used by three places:
--   damaged.summary(entities)   {count, worst = [{name, unit_number, position, health_pct}]} or nil:
--                               area_status's and the defence rating's site rows (rating.lua).
--   damaged.check(d, ...)       the buildings_damaged alert (watch.lua calls it per surface).
--
-- buildings_damaged: {count, worst = [{name, unit_number, position, health_pct}] (<= MAX_WORST,
-- lowest first), places = [{place (centre of the 32-tile cell), count}] (<= MAX_PLACES), more?}.
-- A defence counts when its health is under LOW_FRAC and no enemy hit it for QUIET_TICKS
-- (events.last_hit: the attack there is over, so a repair is not walked into a fight). A sweep
-- (sweep.lua's chunk cursor) starts every CHECK_TICKS and visits PER_TICK defences per tick. Fired
-- when a defence newly counts; again after REMIND_TICKS while any does. A defence is re-armed
-- (news again when it falls under LOW_FRAC) once it is back at OK_FRAC.

local sweep = require("scripts.sweep")
local events = require("scripts.events")

local damaged = {}

damaged.TYPES = {"ammo-turret", "fluid-turret", "electric-turret", "artillery-turret", "wall",
                 "gate"}
damaged.LOW_FRAC = 0.5
damaged.OK_FRAC = 0.75
damaged.QUIET_TICKS = 1800       -- 30 s without an enemy hit: the attack there is over
damaged.CHECK_TICKS = 1800
damaged.PER_TICK = 20
damaged.REMIND_TICKS = 18000
damaged.MAX_WORST = 5
damaged.MAX_PLACES = 5
damaged.CELL = 32

local IS_DEFENCE = {}
for _, t in ipairs(damaged.TYPES) do IS_DEFENCE[t] = true end

local function r2(v) return math.floor(v * 100 + 0.5) / 100 end
local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

function damaged.is_defence(e) return IS_DEFENCE[e.type] == true end

-- The health fraction of `e` (0..1), or nil when it has none.
function damaged.ratio(e)
  local r = try(function() return e.get_health_ratio() end)
  if type(r) == "number" then return r end
  return nil
end

function damaged.row(e, ratio)
  ratio = ratio or damaged.ratio(e) or 1
  return {name = e.name, unit_number = e.unit_number,
          position = {x = r2(e.position.x), y = r2(e.position.y)},
          health_pct = math.floor(ratio * 100)}
end

-- The damaged defences among `entities` (any list; others are skipped): {count, worst} or nil.
function damaged.summary(entities, max_worst)
  local rows = {}
  for _, e in ipairs(entities or {}) do
    if e.valid and IS_DEFENCE[e.type] then
      local r = damaged.ratio(e)
      if r and r < 1 then rows[#rows + 1] = {e = e, r = r} end
    end
  end
  if #rows == 0 then return nil end
  table.sort(rows, function(a, b) return a.r < b.r end)
  local worst = {}
  for i = 1, math.min(#rows, max_worst or 3) do worst[i] = damaged.row(rows[i].e, rows[i].r) end
  return {count = #rows, worst = worst}
end

local function build(rows)
  table.sort(rows, function(a, b) return a.r < b.r end)
  local worst = {}
  for i = 1, math.min(#rows, damaged.MAX_WORST) do worst[i] = damaged.row(rows[i].e, rows[i].r) end
  local cells, order = {}, {}
  for _, r in ipairs(rows) do
    local cx = math.floor(r.e.position.x / damaged.CELL)
    local cy = math.floor(r.e.position.y / damaged.CELL)
    local key = cx .. "," .. cy
    local g = cells[key]
    if g == nil then
      g = {place = {x = cx * damaged.CELL + damaged.CELL / 2, y = cy * damaged.CELL + damaged.CELL / 2},
           count = 0}
      cells[key] = g
      order[#order + 1] = g
    end
    g.count = g.count + 1
  end
  table.sort(order, function(a, b) return a.count > b.count end)
  local places = {}
  for i = 1, math.min(#order, damaged.MAX_PLACES) do places[i] = order[i] end
  local ev = {event = "buildings_damaged", count = #rows, worst = worst, places = places}
  if #order > #places then ev.more = #order - #places end
  return ev
end

-- One step; `d` is watch's storage table (d.damaged is ours).
function damaged.check(d, force, surface, push)
  local tick = game.tick
  local st = d.damaged
  if st == nil then
    st = {units = {}, lasts = {}}
    d.damaged = st
  end
  local cur
  if not sweep.active(st, surface) then
    local last = st.lasts[sweep.index(surface)]
    if last ~= nil and tick - last < damaged.CHECK_TICKS then return end
    st.lasts[sweep.index(surface)] = tick
    cur = sweep.cursor(d, st, surface, tick)
    cur.scratch = {no = sweep.stamp(st), rows = {}, fresh = false}
  else
    cur = st.cursors[sweep.index(surface)]
  end
  local function find(area)
    return surface.find_entities_filtered{force = force, type = damaged.TYPES, area = area}
  end
  local batch, done, ticks = sweep.next(st, surface, cur, find, damaged.PER_TICK, tick)
  local sc = cur.scratch
  for _, e in ipairs(batch) do
    local n = e.valid and e.unit_number
    local r = n and damaged.ratio(e)
    if r then
      local u = st.units[n]
      if r < 1 and u == nil then
        u = {s = sweep.index(surface)}
        st.units[n] = u
      end
      if u then
        u.sw = sc.no
        if r >= damaged.OK_FRAC then u.reported = nil end
        if r >= 1 then st.units[n] = nil end
        local hit = events.last_hit(n)
        if r < damaged.LOW_FRAC and not (hit and tick - hit < damaged.QUIET_TICKS) then
          sc.rows[#sc.rows + 1] = {e = e, r = r, n = n}
          if not u.reported then sc.fresh = true end
        end
      end
    end
  end
  if not done then return end
  sweep.prune(st.units, sc.no, sweep.index(surface))
  local rows = {}
  for _, r in ipairs(sc.rows) do
    if r.e.valid then rows[#rows + 1] = r end
  end
  if #rows == 0 then st.reported_tick = nil return end
  local remind = st.reported_tick ~= nil and tick - st.reported_tick >= damaged.REMIND_TICKS
  if not (sc.fresh or remind) then return end
  st.reported_tick = tick
  for _, r in ipairs(rows) do
    local u = st.units[r.n]
    if u then u.reported = true end
  end
  local ev = build(rows)
  ev.sweep_s = sweep.seconds(ticks)
  push(ev)
end

return damaged
