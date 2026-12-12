-- The shared incremental sweep: how the watchers (machines, defences, construction, contamination)
-- visit every entity of the force on a surface, with a bounded cost per game tick and no cap on
-- the number of entities. watch.lua's alerts must cover a factory of any size, so none of them
-- reads the whole surface in one tick or stops at N entities.
--
-- Why a chunk cursor (and not a registry fed by build/mine/die events): the entities watched
-- are built by hand, by robots, by scripts, by blueprints and by space-platform events, and
-- removed in as many ways; one missed event leaves a machine that is never watched (or a dead
-- one watched forever), while a cursor over the surface's generated chunks sees whatever stands
-- there. The price is paid in time: a sweep takes as long as the factory is big; the alerts say
-- how long (sweep_s). (trains.lua and bases.lua already walk a list the game keeps: the train
-- manager's trains, watch.lua's spawner registry; they use sweep.List for the same bookkeeping.)
--
-- A cursor is plain data (it lives in the watcher's storage table, so a save/load and a joining
-- player see the same walk), one per watcher AND per surface (st.cursors[surface.index]), so
-- surfaces never share a position:
--   {chunks = list of {x, y} snapshot, ci = next chunk, cur = entities of the chunk in hand,
--    i = next in cur, started = tick the sweep began, scratch = {} for the watcher}
-- Per tick, a call to sweep.next hands out at most `per_tick` entities and reads at most
-- FIND_BUDGET points of chunk reads (an empty chunk costs 1, a chunk with entities 3: its find
-- result, up to ~1000 entities, is then handed out per_tick at a time). The chunk list is seeded from
-- surface.get_chunks() once per surface and shared by all watchers (storage.sweep_chunks[index]);
-- on_chunk_generated extends it, so a chunk generated later is on the next walk. A surface
-- that reports no chunks (the Lua tests' fake) is read whole as one pseudo-chunk.
--
-- Thresholds ("down for 2 minutes") must not count sweeps: watchers store the tick they SAW a
-- state begin per entity (u.since), so they stay right when one sweep outlasts the threshold.
-- The latency of an alert is the threshold plus at most one sweep; sweep.elapsed_s says how long
-- the last sweep took.

local sweep = {}

sweep.FIND_BUDGET = 1.5  -- credit per tick: an empty chunk costs 0.5, a chunk with entities 3
sweep.MAX_CREDIT = 3

local CHUNK = 32

-- The surface's key in the per-surface tables (0 for a stand-in without an index).
function sweep.index(surface) return surface.index or 0 end

-- The surface's generated chunks, one list in storage shared by every watcher: seeded once from
-- surface.get_chunks() (one pass, the first time any watcher needs it; an empty answer is not
-- kept) and extended by on_chunk_generated (control.lua calls sweep.on_chunk_generated), so no
-- tick ever lists all chunks again.
local function chunk_list(surface)
  storage.sweep_chunks = storage.sweep_chunks or {}
  local idx = sweep.index(surface)
  local list = storage.sweep_chunks[idx]
  if list ~= nil then return list end
  list = {}
  pcall(function()
    for ch in surface.get_chunks() do list[#list + 1] = {x = ch.x, y = ch.y} end
  end)
  if #list > 0 then storage.sweep_chunks[idx] = list end
  return list
end

function sweep.on_chunk_generated(ev)
  local lists = storage.sweep_chunks
  local list = lists and ev.surface and lists[sweep.index(ev.surface)]
  if list ~= nil and ev.position ~= nil then list[#list + 1] = {x = ev.position.x, y = ev.position.y} end
end

-- The surface's cursor for this watcher state `st`, started afresh when none is under way.
-- Returns it and whether it was just started.
function sweep.cursor(d, st, surface, tick)
  st.cursors = st.cursors or {}
  local cur = st.cursors[sweep.index(surface)]
  if cur ~= nil then return cur, false end
  local list = chunk_list(surface)
  cur = {chunks = list, ci = 1, i = 1, started = tick, scratch = {}}
  st.cursors[sweep.index(surface)] = cur
  return cur, true
end

function sweep.active(st, surface)
  return st.cursors ~= nil and st.cursors[sweep.index(surface)] ~= nil
end

-- The next batch (<= per_tick entities) of the sweep, `done` (true when this batch is the last
-- of the sweep: the cursor is then dropped) and the sweep's duration in ticks when done.
-- `find(area)` reads one chunk's entities (area = {{x1, y1}, {x2, y2}}, or nil to read the whole
-- surface when it has no chunk list); the watcher's filter lives in it.
function sweep.next(st, surface, cur, find, per_tick, tick)
  local batch = {}
  cur.credit = math.min((cur.credit or 0) + sweep.FIND_BUDGET, sweep.MAX_CREDIT)
  local n_chunks = #cur.chunks
  while #batch < per_tick do
    if cur.cur ~= nil and cur.i <= #cur.cur then
      batch[#batch + 1] = cur.cur[cur.i]
      cur.i = cur.i + 1
    elseif (n_chunks == 0 and cur.whole) or cur.ci > n_chunks and n_chunks > 0 then
      break
    elseif cur.credit <= 0 then
      break
    else
      cur.credit = cur.credit - 0.5
      local ok, list
      if n_chunks == 0 then
        cur.whole = true
        ok, list = pcall(find, nil)
      else
        local c = cur.chunks[cur.ci]
        cur.ci = cur.ci + 1
        ok, list = pcall(find, {{c.x * CHUNK, c.y * CHUNK}, {c.x * CHUNK + CHUNK, c.y * CHUNK + CHUNK}})
        if ok then
          -- an area find also returns entities that only overlap the chunk: keep the ones whose
          -- position is in it, so a big machine on a border is visited once, not twice
          local mine, floor = {}, math.floor
          for _, e in ipairs(list) do
            local p = e.position
            if floor(p.x / CHUNK) == c.x and floor(p.y / CHUNK) == c.y then mine[#mine + 1] = e end
          end
          list = mine
        end
      end
      cur.cur, cur.i = (ok and list) or {}, 1
      if #cur.cur > 0 then cur.credit = cur.credit - 2.5 end
    end
  end
  local exhausted = (cur.cur == nil or cur.i > #cur.cur) and
                    ((n_chunks == 0 and cur.whole) or (n_chunks > 0 and cur.ci > n_chunks))
  if exhausted then
    st.cursors[sweep.index(surface)] = nil
    st.last_sweep_ticks = tick - cur.started
    return batch, true, tick - cur.started
  end
  return batch, false, nil
end

-- A walk over a list the game or watch.lua keeps (trains, spawners): {list, i, started, scratch}.
sweep.List = {}
function sweep.List.new(list, tick)
  return {list = list, i = 1, started = tick, scratch = {}}
end
function sweep.List.next(l, per_tick, tick)
  local last = math.min(l.i + per_tick - 1, #l.list)
  local batch = {}
  for i = l.i, last do batch[#batch + 1] = l.list[i] end
  l.i = last + 1
  local done = l.i > #l.list
  return batch, done, done and tick - l.started or nil
end

-- A new stamp for a sweep: a watcher marks every unit it visits with it (u.sw = no), so the
-- units a sweep did not visit (their entity is gone) are known without a `seen` set.
function sweep.stamp(st)
  st.no = (st.no or 0) + 1
  return st.no
end

-- Units of `units` on surface `index` that the sweep stamped `no` did not visit are gone: drop them.
function sweep.prune(units, no, index)
  for n, u in pairs(units) do
    if (u.s == nil or u.s == index) and u.sw ~= no then units[n] = nil end
  end
end

-- Seconds of the last sweep of this watcher state (for the alerts' sweep_s), or nil.
function sweep.seconds(ticks)
  if ticks == nil then return nil end
  return math.floor(ticks / 60 * 10 + 0.5) / 10
end

return sweep
