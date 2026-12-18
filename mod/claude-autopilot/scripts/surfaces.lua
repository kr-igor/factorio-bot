-- The surfaces the run's force has buildings on (nauvis, planets it landed on, its space
-- platforms), for the alerts (watch.lua, events.lua) and for remote reads: a player looks at any
-- of them in remote view, so a read of another surface is honest; it is of what the force's map
-- shows there (honesty.sight) and only of a surface the force is present on. Reads only.
--
--   surfaces.name(s)                 the surface's name
--   surfaces.presence(force)         every surface the force has a building or a platform on:
--                                    [{surface, name, platform?}], by surface index
--   surfaces.watched(force)          the same, cached for CACHE_TICKS (the alert checks)
--   surfaces.lookup(force, ref, character)  the surface named by `ref` (a surface name, a platform
--                                    name, or a number: a platform index) -> surface, or nil, why;
--                                    ref nil: the character's surface
--   surfaces.read(force, character, player, args)  the `surfaces` read: one row per surface,
--                                    at most PAGE from args.start (next_start: the next page);
--                                    the platforms other than the character's one line
--                                    {count, states = {state = n}} unless args.platforms;
--                                    args.names: only {names = [every surface's name]}

local surfaces = {}
-- (at load: the game refuses require at run time, so a lazy one there reads as nil)
local space = require("scripts.space")

surfaces.CACHE_TICKS = 300
surfaces.PAGE = 20

local function try(fn)
  local ok, v = pcall(fn)
  if ok then return v end
  return nil
end

function surfaces.name(s) return try(function() return s.name end) end

local function platforms_of(force)
  local list = try(function() return force.platforms end)
  local out = {}
  for _, p in pairs(list or {}) do
    if p.valid ~= false then out[#out + 1] = p end
  end
  table.sort(out, function(a, b) return (a.index or 0) < (b.index or 0) end)
  return out
end

local function has_buildings(surface, force)
  local n = try(function()
    return surface.count_entities_filtered{force = force, limit = 1}
  end)
  return type(n) == "number" and n > 0
end

local function index_of(s) return try(function() return s.index end) or 0 end

function surfaces.presence(force)
  local rows, by_name = {}, {}
  for _, p in ipairs(platforms_of(force)) do
    local s = try(function() return p.surface end)
    if s ~= nil and s.valid ~= false then
      local row = {surface = s, name = s.name, platform = p}
      rows[#rows + 1] = row
      by_name[s.name] = row
    end
  end
  for name, s in pairs(game.surfaces) do
    if type(name) == "string" and by_name[name] == nil and s.valid ~= false and
       has_buildings(s, force) then
      rows[#rows + 1] = {surface = s, name = name}
    end
  end
  table.sort(rows, function(a, b) return index_of(a.surface) < index_of(b.surface) end)
  return rows
end

local cache = nil   -- {tick, force, rows}

function surfaces.watched(force)
  local now = game.tick
  if cache ~= nil and cache.force == force and now >= cache.tick and
     now - cache.tick < surfaces.CACHE_TICKS then
    local ok = true
    for _, r in ipairs(cache.rows) do
      if r.surface.valid == false then ok = false end
    end
    if ok then return cache.rows end
  end
  local rows = surfaces.presence(force)
  cache = {tick = now, force = force, rows = rows}
  return rows
end

function surfaces.reset_cache() cache = nil end

function surfaces.lookup(force, ref, character)
  if ref == nil then return character.surface end
  if type(ref) ~= "string" and type(ref) ~= "number" then
    return nil, "surface must be a surface name, a platform name or a platform index"
  end
  local rows = surfaces.presence(force)
  local names = {}
  for _, r in ipairs(rows) do
    local label = r.name
    if r.platform then
      label = r.name .. " (platform " .. tostring(r.platform.name) .. ", index " ..
              tostring(r.platform.index) .. ")"
    end
    names[#names + 1] = label
    if type(ref) == "number" then
      if r.platform and r.platform.index == ref then return r.surface end
    elseif r.name == ref or (r.platform and r.platform.name == ref) then
      return r.surface
    end
  end
  if type(ref) == "string" and character ~= nil and character.surface.name == ref then
    return character.surface
  end
  local shown = {}
  for i = 1, math.min(#names, 10) do shown[i] = names[i] end
  local suffix = #names > 10 and (", ... (" .. #names .. " total; see surfaces)") or ""
  return nil, "no surface " .. tostring(ref) .. " with your buildings; yours: " ..
         (#shown > 0 and (table.concat(shown, ", ") .. suffix) or "none")
end

local function power_summary(surface, force)
  local poles = try(function()
    return surface.find_entities_filtered{type = "electric-pole", force = force}
  end) or {}
  local nets, order = {}, {}
  for _, p in ipairs(poles) do
    if p.valid then
      local id = try(function() return p.electric_network_id end) or ("pole" .. tostring(p.unit_number))
      local g = nets[id]
      if g == nil then
        g = {pole = p, count = 0}
        nets[id] = g
        order[#order + 1] = g
      end
      g.count = g.count + 1
    end
  end
  local worst_real, worst_any = nil, nil
  for _, g in ipairs(order) do
    local flow = try(function() return g.pole.electric_network.parent_network.flow_last_tick end)
    if flow ~= nil and (flow.maximum_consumption or 0) > 0 then
      local s = flow.consumption_satisfaction or 0
      if worst_any == nil or s < worst_any then worst_any = s end
      if g.count >= 2 or (flow.maximum_production or 0) > 0 then
        if worst_real == nil or s < worst_real then worst_real = s end
      end
    end
  end
  local worst = worst_real ~= nil and worst_real or worst_any
  return {networks = #order, poles = #poles,
          worst_satisfaction = worst and math.floor(worst * 100 + 0.5) / 100 or nil}
end

local function alerts_count(player, surface)
  if player == nil then return nil end
  local all = try(function() return player.get_alerts{surface = surface} end)
  if type(all) ~= "table" then return nil end
  local n = 0
  for _, by_type in pairs(all) do
    for _, list in pairs(by_type) do
      for _ in pairs(list) do n = n + 1 end
    end
  end
  return n
end

function surfaces.read(force, character, player, args)
  args = args or {}
  local rows = surfaces.presence(force)
  if args.names then
    local names = {}
    for _, r in ipairs(rows) do names[#names + 1] = r.name end
    return {names = names, count = #names, tick = game.tick}
  end
  local mine = character ~= nil and character.valid ~= false and character.surface or nil
  local out = {}
  local function row_of(r)
    local s = r.surface
    local row = {surface = r.name, index = try(function() return s.index end),
                 character = (mine ~= nil and mine == s) or nil}
    row.buildings = try(function()   -- (the force's characters are not buildings)
      return s.count_entities_filtered{force = force} -
             s.count_entities_filtered{force = force, type = "character"}
    end) or 0
    row.power = power_summary(s, force)
    local labs = try(function() return s.find_entities_filtered{type = "lab", force = force} end) or {}
    local working = 0
    for _, l in ipairs(labs) do
      if l.valid and try(function() return l.status == defines.entity_status.working end) then
        working = working + 1
      end
    end
    row.labs = {count = #labs, working = working}
    row.alerts = alerts_count(player, s)
    if r.platform then
      local p = r.platform
      local loc = try(function() return p.space_location end)
      row.platform = {index = p.index, name = p.name, location = loc and loc.name or nil,
                      state = try(function() return space.state_name(p.state) end)}
    end
    return row
  end
  local listed, grouped, seen_mine = {}, nil, false
  for _, r in ipairs(rows) do
    if mine ~= nil and mine == r.surface then seen_mine = true end
    if r.platform and not args.platforms and not (mine ~= nil and mine == r.surface) then
      grouped = grouped or {count = 0, states = {}}
      grouped.count = grouped.count + 1
      local st = try(function() return space.state_name(r.platform.state) end)
                 or "unknown"
      grouped.states[st] = (grouped.states[st] or 0) + 1
    else
      listed[#listed + 1] = r
    end
  end
  if mine ~= nil and not seen_mine then
    -- the character's own surface counts even with no building of the force yet
    listed[#listed + 1] = {surface = mine, name = mine.name}
  end
  local start = args.start or 1
  for i = start, math.min(#listed, start + surfaces.PAGE - 1) do out[#out + 1] = row_of(listed[i]) end
  local result = {surfaces = out, count = #listed + (grouped and grouped.count or 0),
                  tick = game.tick}
  if grouped then result.platforms = grouped end
  if start + surfaces.PAGE - 1 < #listed then result.next_start = start + surfaces.PAGE end
  return result
end

return surfaces
