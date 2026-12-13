-- The outdated_machines news (machines.lua's sweep calls visit for each machine and report at the
-- end of a sweep, so it adds no entity read of its own). Reads only; it changes nothing.
--
-- A sweep counts the force's machines by name (assembling machines, furnaces, drills, labs, ...:
-- machines.TYPES). A name whose prototype has a next_upgrade the force can craft now (the
-- recipe of an item that places it is enabled) is outdated. Reported when there are at least
-- MIN_COUNT of them:
--   {event = "outdated_machines", groups = [{from, to, count, places = [{x, y, count}] (<= 3,
--    32-tile cells, most first)}]}
-- at most MAX_GROUPS, most first. Raised when a group is new or its count at least doubled;
-- again every REMIND_TICKS while any remains. (Live run 2026-12-13: assembling machine 2 was
-- researched and crafted, yet one machine of many was upgraded in 73 minutes.)

local outdated = {}

outdated.MIN_COUNT = 4
outdated.MAX_GROUPS = 4
outdated.REMIND_TICKS = 108000  -- 30 game minutes
outdated.CELL = 32

local function try(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

function outdated.new_acc() return {} end

function outdated.visit(acc, e)
  local g = acc[e.name]
  if g == nil then
    g = {count = 0, cells = {}}
    acc[e.name] = g
  end
  g.count = g.count + 1
  local p = e.position
  local key = math.floor(p.x / outdated.CELL) .. "," .. math.floor(p.y / outdated.CELL)
  local c = g.cells[key]
  if c == nil then
    c = {x = math.floor(p.x), y = math.floor(p.y), count = 0}
    g.cells[key] = c
  end
  c.count = c.count + 1
end

-- The better tier of `name` the force can craft now, or nil.
local function upgrade_to(force, name)
  return try(function()
    local to = prototypes.entity[name].next_upgrade
    if to == nil then return nil end
    for _, it in pairs(to.items_to_place_this or {}) do
      local item = type(it) == "table" and it.name or it
      local r = force.recipes[item]
      if r and r.enabled then return to.name end
    end
    return nil
  end)
end

function outdated.report(st, tick, push, acc, force)
  st.outdated = st.outdated or {counts = {}, last = nil}
  local o = st.outdated
  local groups = {}
  for name, g in pairs(acc) do
    if g.count >= outdated.MIN_COUNT then
      local to = upgrade_to(force, name)
      if to then
        local places = {}
        for _, c in pairs(g.cells) do places[#places + 1] = c end
        table.sort(places, function(a, b) return a.count > b.count end)
        while #places > 3 do table.remove(places) end
        groups[#groups + 1] = {from = name, to = to, count = g.count, places = places}
      end
    end
  end
  table.sort(groups, function(a, b) return a.count > b.count end)
  while #groups > outdated.MAX_GROUPS do table.remove(groups) end
  local new = false
  local counts = {}
  for _, g in ipairs(groups) do
    counts[g.from] = g.count
    local before = o.counts[g.from]
    if before == nil or g.count >= 2 * before then new = true end
  end
  if #groups == 0 then
    o.counts, o.last = {}, nil
    return
  end
  if new or o.last == nil or tick - o.last >= outdated.REMIND_TICKS then
    push({event = "outdated_machines", groups = groups})
    o.last = tick
    o.counts = counts
  end
end

return outdated
