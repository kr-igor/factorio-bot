-- Science per minute (ap_spm, and the window's "SPM n (limited by x)"). Reads only.
--
-- SPM counts full sets consumed by labs: per minute, the lowest consumption rate among the packs
-- the current research needs. Flooding one pack cannot raise it. Per pack: made and consumed per
-- minute from the force's item production statistics ("input" = made, "output" = consumed, which
-- for science packs is the labs'), summed over every surface the force has (surfaces.watched).
-- The statistics windows are the game's: 1 minute (seconds <= 60) or 10 minutes (longer).
--   {full_set, limited_by?, window_s, research?, packs = {name = {made_per_min,
--    consumed_per_min}}, labs = {count, working, missing_packs, productivity_pct?}, research_per_min?,
--    reason?, tick}
-- With labs: productivity_pct is the working labs' mean productivity bonus (modules, beacons and
-- the force's lab research), and research_per_min = full_set x (1 + that): the research the packs
-- give, so lab productivity raises it where full_set stays.

local surfaces = require("scripts.surfaces")

local spm = {}

spm.DEFAULT_SECONDS, spm.MIN_SECONDS, spm.MAX_SECONDS = 300, 60, 600

local function get(f)
  local ok, v = pcall(f)
  if ok then return v end
  return nil
end

local function r1(v) return math.floor(v * 10 + 0.5) / 10 end

function spm.window(seconds)
  return seconds <= 60 and 60 or 600
end

-- The packs the force's current research needs (names), or nil and a reason.
local function packs_needed(force)
  local cur = get(function() return force.current_research end)
  if cur == nil then return nil, "no research is running" end
  local out = {}
  for _, ing in pairs(get(function() return cur.research_unit_ingredients end) or {}) do
    if ing.name then out[#out + 1] = ing.name end
  end
  table.sort(out)
  if #out == 0 then return nil, "the current research (" .. cur.name .. ") needs no packs", cur.name end
  return out, nil, cur.name
end

local function rows_of(force, fallback_surface)
  local rows = {}
  for _, r in ipairs(surfaces.watched(force)) do rows[#rows + 1] = r.surface end
  if #rows == 0 and fallback_surface then rows[1] = fallback_surface end
  return rows
end

-- Per-minute made and consumed of `item` over every surface in `list`, `idx` the window.
local function flows(force, list, item, idx)
  local made, used = 0, 0
  for _, s in ipairs(list) do
    local stats = get(function() return force.get_item_production_statistics(s) end)
    if stats then
      made = made + (get(function() return stats.get_flow_count{
        name = item, category = "input", precision_index = idx} end) or 0)
      used = used + (get(function() return stats.get_flow_count{
        name = item, category = "output", precision_index = idx} end) or 0)
    end
  end
  return made, used
end

-- The SPM figures for `force`. `with_labs`: also count the labs (a scan; the window skips it).
function spm.read(force, seconds, fallback_surface, with_labs)
  seconds = seconds or spm.DEFAULT_SECONDS
  local window = spm.window(seconds)
  local idx = window == 60 and defines.flow_precision_index.one_minute
              or defines.flow_precision_index.ten_minutes
  local out = {full_set = 0, window_s = window, packs = {}, tick = game.tick}
  local list = rows_of(force, fallback_surface)
  local needed, why, tech = packs_needed(force)
  out.research = tech
  if needed == nil then
    out.reason = why
  else
    local low, limit
    for _, name in ipairs(needed) do
      local made, used = flows(force, list, name, idx)
      out.packs[name] = {made_per_min = r1(made), consumed_per_min = r1(used)}
      if low == nil or used < low then low, limit = used, name end
    end
    out.full_set = r1(low or 0)
    out.limited_by = limit
  end
  if with_labs then
    local labs = {count = 0, working = 0, missing_packs = 0}
    local prod = 0
    for _, s in ipairs(list) do
      for _, e in pairs(get(function() return s.find_entities_filtered{
        type = "lab", force = force} end) or {}) do
        labs.count = labs.count + 1
        local st = get(function() return e.status end)
        if st == defines.entity_status.working then
          labs.working = labs.working + 1
          prod = prod + (get(function() return e.productivity_bonus end) or 0)
        end
        if st == defines.entity_status.missing_science_packs then
          labs.missing_packs = labs.missing_packs + 1
        end
      end
    end
    if labs.working > 0 and prod > 0 then
      local mean = prod / labs.working
      labs.productivity_pct = math.floor(mean * 100 + 0.5)
      out.research_per_min = r1(out.full_set * (1 + mean))
    end
    out.labs = labs
  end
  return out
end

return spm
