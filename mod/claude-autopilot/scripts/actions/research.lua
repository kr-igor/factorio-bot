-- set_research {technology} or {queue = [names]}: choose what the force researches, as a player
-- does in the technology screen. Instant and from anywhere (no reach, no tick: ticks = 0).
-- Research only progresses in labs that have science packs and power; setting it does nothing
-- else.
--
--   technology  research this next: it goes to the front of the queue (it becomes the current
--               research) and the rest of the queue stays after it (if it was queued already it
--               moves to the front). Already current: nothing changes (report.unchanged).
--   queue       replace the whole queue with this list, in order (0 to QUEUE_MAX names; [] stops
--               researching).
--
-- Every entry is checked in order with honesty.research_check, given what is queued before it
-- (measured on 2.1.25: the game queues a technology whose prerequisites are researched or queued
-- earlier, refuses one with a prerequisite neither researched nor earlier in the queue
-- (add_research false; research_queue assignment silently drops it), refuses trigger technologies
-- (electronics, steam-power, automation-science-pack: researched by crafting, not in labs), and
-- keeps at most 7 entries (assignment silently truncates)):
--   bad_args (error, no command)  neither or both of technology / queue, queue not a list of
--                                 names, a duplicate, more than QUEUE_MAX, an unknown technology;
--   blocked / already_researched;
--   blocked / unavailable         disabled, hidden, or a trigger technology (report.trigger says
--                                 what completes it);
--   blocked / prerequisites_missing  report.missing lists the prerequisites to research (or queue
--                                 before it) first;
--   blocked / queue_full          technology: the queue already holds QUEUE_MAX others.
-- Blocked changes nothing. After the change the queue is read back; if the game did not take it
-- exactly, the old queue is put back and the result is blocked / rejected.
-- Report: {current, queue (names, current first), technology / asked, unchanged?, missing?,
-- trigger?, detail?, ticks = 0}.

local honesty = require("scripts.honesty")

local research = {interrupt_on = {}}

research.QUEUE_MAX = 7

local function queue_names(force)
  local out = {}
  local ok, q = pcall(function() return force.research_queue end)
  for _, t in pairs(ok and q or {}) do out[#out + 1] = t.name end
  return out
end

local function current_name(force)
  local t = force.current_research
  return t and t.name or nil
end

local function is_list(t)
  if type(t) ~= "table" then return false end
  local n = 0
  for _ in pairs(t) do n = n + 1 end
  return n == #t
end

local function same(a, b)
  if #a ~= #b then return false end
  for i = 1, #a do if a[i] ~= b[i] then return false end end
  return true
end

-- The requested new queue; or nil and {error, detail} (bad_args) or a blocked result.
local function wanted(force, args, report)
  if (args.technology == nil) == (args.queue == nil) then
    return nil, {error = "bad_args", detail = "give technology (a name) or queue (a list of "
                 .. "names), not both"}
  end
  local old = queue_names(force)
  if args.technology ~= nil then
    local name = args.technology
    if type(name) ~= "string" or name == "" then
      return nil, {error = "bad_args", detail = "technology must be a technology name, e.g. "
                   .. "automation"}
    end
    report.technology = name
    local new = {name}
    for _, n in ipairs(old) do
      if n ~= name then new[#new + 1] = n end
    end
    return new
  end
  local q = args.queue
  if not is_list(q) then
    return nil, {error = "bad_args", detail = "queue must be a list of technology names"}
  end
  if #q > research.QUEUE_MAX then
    return nil, {error = "bad_args", detail = "the research queue holds at most "
                 .. research.QUEUE_MAX .. " technologies"}
  end
  local seen = {}
  for _, n in ipairs(q) do
    if type(n) ~= "string" or n == "" then
      return nil, {error = "bad_args", detail = "queue must be a list of technology names"}
    end
    if seen[n] then return nil, {error = "bad_args", detail = n .. " is in the queue twice"} end
    seen[n] = true
  end
  report.asked = q
  local new = {}
  for i, n in ipairs(q) do new[i] = n end
  return new
end

function research.start(ctx, args)
  local force = ctx.character.force
  local report = {}
  local new, err = wanted(force, args, report)
  if new == nil then return err end
  -- unknown names are bad_args before anything else
  for _, n in ipairs(new) do
    local ok, t = pcall(function() return force.technologies[n] end)
    if not ok or t == nil then
      return {error = "bad_args", detail = "unknown technology " .. n}
    end
  end
  local old = queue_names(force)
  report.current, report.queue = current_name(force), old
  local function blocked(reason, detail)
    report.detail = detail
    return {status = "blocked", reason = reason, report = report}
  end
  if args.technology ~= nil and old[1] == args.technology then
    report.unchanged = true
    return {status = "finished", report = report}
  end
  if args.technology ~= nil and #new > research.QUEUE_MAX then
    return blocked("queue_full", "the research queue already holds " .. #old .. " technologies "
                   .. "(at most " .. research.QUEUE_MAX .. "): set the whole queue instead")
  end
  local earlier = {}
  for _, n in ipairs(new) do
    local _, refused = honesty.research_check(force, n, earlier)
    if refused then
      if refused.missing then report.missing = refused.missing end
      if refused.trigger then report.trigger = refused.trigger end
      if n ~= args.technology then report.refused = n end
      return blocked(refused.error, refused.detail)
    end
    earlier[n] = true
  end
  force.research_queue = new  -- audit: 11
  local got = queue_names(force)
  if not same(got, new) then
    pcall(function() force.research_queue = old end)  -- audit: 11
    report.current, report.queue = current_name(force), queue_names(force)
    return blocked("rejected", "the game did not take that queue (it kept: "
                   .. table.concat(got, ", ") .. "); the old queue was put back")
  end
  report.current, report.queue = current_name(force), got
  return {status = "finished", report = report}
end

function research.report(ctx)
  return {}
end

function research.stop(ctx)
end

return research
