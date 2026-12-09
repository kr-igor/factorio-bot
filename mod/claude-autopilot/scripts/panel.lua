-- The status lines of the Autopilot panel, for the player watching Claude play. Display only:
-- nothing here is read by any observation or action, and it writes mod storage only
-- (storage.panel; honesty.lua's audit list, item R).
--
--   Goal:      Claude's current short-term goal, one sentence (ap_goal, from the companion's
--              `goal` tool). Kept until changed, across runs of this game (the companion keeps
--              it too, per game lineage, and sends it again when a session starts).
--   Now:       the running command and its `why` ("walk_to: Go to the labs ..."), set when each
--              command starts (ap_act's display-only `why`). Once it ended: "Last: ...".
--   Thinking:  while the run waits for Claude between commands (no command running, the game
--              paused): "Thinking…", with the seconds the companion counted ("Thinking… 40 s").
--              Real time does not pass in the mod while paused, so the seconds come from the
--              companion (ap_poll's thinking_s, sent at most once per 5 s); they are cleared when
--              a command starts or ends, so a figure never outlives the wait it measured.

local panel = {}

panel.GOAL_MAX = 120  -- characters; the companion refuses longer goals
panel.WHY_MAX = 200   -- characters kept of a command's why (the label truncates further)
panel.LINE_MAX = 52   -- characters a panel line shows (320 px at the default UI scale)
panel.ELLIPSIS = "…"

local function data()
  local d = storage.panel
  if d == nil then
    d = {}
    storage.panel = d
  end
  return d
end

local function trim(s)
  return (s:gsub("^%s+", ""):gsub("%s+$", ""):gsub("%s+", " "))
end

-- Cut `s` to at most `n` characters (UTF-8 aware), ending with an ellipsis when cut.
function panel.shorten(s, n)
  local count, cut = 0, nil
  for pos in s:gmatch("()[^\128-\191][\128-\191]*") do
    count = count + 1
    if count == n then cut = pos end
  end
  if count <= n then return s end
  return s:sub(1, cut - 1) .. panel.ELLIPSIS
end

-- The goal, trimmed and capped; "" clears it. Returns the goal kept (nil when cleared).
function panel.set_goal(text)
  local d = data()
  text = trim(text)
  if text == "" then
    d.goal = nil
  else
    d.goal = panel.shorten(text, panel.GOAL_MAX)
  end
  d.goal_tick = game.tick
  return d.goal
end

function panel.goal()
  return data().goal
end

-- A command started: what it is and why (both display only).
function panel.command_started(kind, why)
  local d = data()
  local w = type(why) == "string" and trim(why) or ""
  d.now = {kind = kind, why = w ~= "" and panel.shorten(w, panel.WHY_MAX) or nil}
  d.thinking_s = nil
end

-- A command ended: the wait for Claude starts; seconds come from the companion again.
function panel.command_ended()
  data().thinking_s = nil
end

-- The companion's count of seconds Claude has been thinking (display only).
function panel.set_thinking(seconds)
  data().thinking_s = math.floor(seconds)
end

-- A new run: no command yet, no thinking count (the goal stays: see the top).
function panel.reset_run()
  local d = data()
  d.now = nil
  d.thinking_s = nil
end

-- The three lines for a live run: {goal, now, thinking} (each {caption, tooltip}; thinking is
-- nil when Claude is not being waited for). `running`: a command is running now; `paused`: the
-- game is paused.
function panel.lines(running, paused)
  local d = data()
  local out = {}
  local goal = d.goal and ("Goal: " .. d.goal) or "Goal: (none set yet)"
  out.goal = {caption = panel.shorten(goal, panel.LINE_MAX), tooltip = goal}
  local now
  if d.now then
    now = (running and "Now: " or "Last: ") .. d.now.kind .. (d.now.why and (": " .. d.now.why)
                                                                 or "")
  else
    now = "Now: (no command yet)"
  end
  out.now = {caption = panel.shorten(now, panel.LINE_MAX), tooltip = now}
  if not running and paused then
    local t = "Thinking" .. panel.ELLIPSIS
    if d.thinking_s then t = t .. " " .. d.thinking_s .. " s" end
    out.thinking = {caption = t, tooltip = "Claude is deciding what to do next; the game is "
                                           .. "paused meanwhile"}
  end
  return out
end

return panel
