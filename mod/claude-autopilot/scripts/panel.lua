-- The status lines of the Autopilot panel, for the player watching the model play. Display only:
-- nothing here is read by any observation or action, and it writes mod storage only
-- (storage.panel; honesty.lua's audit list, item R).
--
--   Goal:      the player's current short-term goal, one sentence (ap_goal, from the companion's
--              `goal` tool). Kept until changed, across runs of this game (the companion keeps
--              it too, per game lineage, and sends it again when a session starts).
--   Now:       the running command and its `why` ("walk_to: Go to the labs ..."), set when each
--              command starts (ap_act's display-only `why`). Once it ended: "Last: ...".
--   Thinking:  while the run waits for the player between commands (no command running; the game
--              paused or, without the run's pause_while_thinking, running on): "Thinking…", with
--              the seconds the companion counted ("Thinking… 40 s"). Real time does not pass in
--              the mod while paused, so the seconds come from the companion (ap_poll's
--              thinking_s, sent at most once per 5 s; the same either way); they are cleared when
--              a command starts or ends, so a figure never outlives the wait it measured.
--              Shown in the window's status chip ("Thinking 40 s").
--   Progress:  the objective's measured rate against its target ("Green science 3.8 / 10 per s").
--              The target comes from the companion (ap_poll's objective_rate, parsed from the
--              objective by the same parser as its objective check, judge.parse_objective; sent
--              once per session, after ap_start), tagged with the run it came for and cleared
--              when a run starts; the measured rate is read by
--              gui.lua from the force's production statistics (one_minute window) at most once
--              per RATE_EVERY ticks.

local panel = {}

panel.GOAL_MAX = 120  -- characters; the companion refuses longer goals
panel.WHY_MAX = 200   -- characters kept of a command's why (the label truncates further)
-- Characters a line shows at the window's 536 px of text width (default UI scale): the goal
-- (default-bold, ~75 a line) wraps onto two lines, the Now line is one line, the
-- collapsed objective one line beside its toggle. Past that: an ellipsis, the whole text in the
-- tooltip.
panel.GOAL_CUT = 144
panel.NOW_CUT = 70
panel.OBJECTIVE_CUT = 75
panel.LAST_CUT = 90
panel.RATE_EVERY = 300  -- ticks between production-statistics reads for the progress row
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
  if w:lower() == kind:lower() then w = "" end
  d.now = {kind = kind, why = w ~= "" and panel.shorten(w, panel.WHY_MAX) or nil}
  d.thinking_s = nil
end

-- A command ended: the wait for the player starts; seconds come from the companion again.
function panel.command_ended()
  data().thinking_s = nil
end

-- The companion's count of seconds the player has been thinking (display only).
function panel.set_thinking(seconds)
  data().thinking_s = math.floor(seconds)
end

------------------------------------------------------------------------------ model

panel.PLAYER_NAMES = {claude = "Claude", ["local"] = "local", codex = "Codex", agy = "Antigravity", gemini = "Gemini"}
panel.MODEL_MAX = 80

-- The model the run's player uses (display only; the companion sends it with ap_start / ap_model):
-- `model` a string or nil, `player` "claude" | "local" | "codex" | "agy" | "gemini" or nil. nil/"" model: none.
function panel.set_model(model, player)
  local d = data()
  if type(model) ~= "string" or trim(model) == "" then
    d.model = nil
    return nil
  end
  local name = type(player) == "string" and panel.PLAYER_NAMES[player] or nil
  d.model = {model = panel.shorten(trim(model), panel.MODEL_MAX), player = name}
  return d.model
end

-- The model line: {caption, tooltip}, or nil when no model is known. `live`: a run is live
-- ("Model: x (Codex)"); idle shows the last run's ("Last model: x").
function panel.model_line(live)
  local m = data().model
  if m == nil then return nil end
  local text = m.model .. (m.player and (" (" .. m.player .. ")") or "")
  return {caption = (live and "Model: " or "Last model: ") .. text,
          tooltip = live and "The model playing this run." or "The model of the last run."}
end

------------------------------------------------------------------------------ token usage

-- The run's token use, sent by the companion (ap_usage; display only): {run = totals,
-- session = totals?, sessions = n}, totals {in, cache_write, cache_read, out, usd?}. `in` is the
-- uncached input; the input side shown is in + cache_write + cache_read. A new run clears it
-- (reset_run); an ended run keeps its last totals for the idle window.
local USAGE_KEYS = {"in", "cache_write", "cache_read", "out"}

local function clean_totals(t)
  if type(t) ~= "table" then return nil end
  local out = {}
  for _, k in ipairs(USAGE_KEYS) do
    local v = t[k]
    if type(v) ~= "number" or v ~= v or v < 0 then return nil end
    out[k] = v
  end
  if t.usd ~= nil then
    if type(t.usd) ~= "number" or t.usd ~= t.usd or t.usd < 0 then return nil end
    out.usd = t.usd
  end
  return out
end

-- Returns the stored usage, or nil and a message when the arguments are not numbers.
function panel.set_usage(run_totals, session_totals, sessions, executor_totals)
  local r = clean_totals(run_totals)
  if r == nil then return nil, "run needs in, cache_write, cache_read, out (numbers >= 0)" end
  local s = nil
  if session_totals ~= nil then
    s = clean_totals(session_totals)
    if s == nil then return nil, "session needs in, cache_write, cache_read, out (numbers >= 0)" end
  end
  if sessions ~= nil and (type(sessions) ~= "number" or sessions < 0) then
    return nil, "sessions must be a number >= 0"
  end
  local x = nil
  if executor_totals ~= nil then
    x = clean_totals(executor_totals)
    if x == nil then return nil, "executor needs in, cache_write, cache_read, out (numbers >= 0)" end
  end
  local d = data()
  d.usage = {run = r, session = s, sessions = sessions and math.floor(sessions) or nil,
             executor = x}
  return d.usage
end

-- 950 -> "950", 48200 -> "48.2k", 610000 -> "0.61M", 48200000 -> "48.2M".
function panel.tokens(n)
  if n < 1000 then return string.format("%d", math.floor(n + 0.5)) end
  if n < 100000 then return string.format("%.1fk", n / 1000) end
  if n < 10000000 then return string.format("%.2fM", n / 1e6) end
  return string.format("%.1fM", n / 1e6)
end

local function usd_text(v)
  if v < 100 then return string.format("$%.2f", v) end
  return string.format("$%d", math.floor(v + 0.5))
end

local function totals_text(t)
  local cache = t.cache_write + t.cache_read
  return panel.tokens(t["in"] + cache) .. " (cache " .. panel.tokens(cache) .. ") · out "
         .. panel.tokens(t.out)
end

-- The usage line: {caption, tooltip}, or nil when none was sent. `live`: a run is live; idle
-- shows the last run's totals.
function panel.usage_line(live)
  local u = data().usage
  if u == nil then return nil end
  local r = u.run
  local caption = (live and "Tokens: " or "Last run tokens: ") .. totals_text(r)
  if r.usd then caption = caption .. " · ~" .. usd_text(r.usd) end
  if u.sessions then
    caption = caption .. " · " .. u.sessions .. (u.sessions == 1 and " session" or " sessions")
  end
  local lines = {"Tokens used by " .. (live and "this run" or "the last run")
                 .. ": input side (uncached + cache writes + cache reads) and output."}
  lines[#lines + 1] = string.format("Run: uncached in %s, cache write %s, cache read %s, out %s",
    panel.tokens(r["in"]), panel.tokens(r.cache_write), panel.tokens(r.cache_read),
    panel.tokens(r.out))
  local s = u.session
  if s then
    lines[#lines + 1] = string.format("This session: uncached in %s, cache write %s, cache read %s, out %s%s",
      panel.tokens(s["in"]), panel.tokens(s.cache_write), panel.tokens(s.cache_read),
      panel.tokens(s.out), s.usd and (", ~" .. usd_text(s.usd)) or "")
  end
  local x = u.executor
  if x then
    lines[#lines + 1] = string.format("executor: %s tokens%s", panel.tokens(x["in"] + x.cache_write
      + x.cache_read + x.out), x.usd and (" ~" .. usd_text(x.usd)) or "")
  end
  lines[#lines + 1] = r.usd
    and "The price is approximate: on-demand API rates, not what a subscription bills."
    or "No price: the model's rates are unknown."
  return {caption = caption, tooltip = table.concat(lines, "\n")}
end

------------------------------------------------------------------------------ model choices

-- What the window's Model / Effort drop-downs offer, sent by the companion (ap_models; the mod
-- keeps no list of its own): {options = {{id, label, player}}, current = {id, effort, executor,
-- executor_effort, pause_while_thinking}, notice}.
-- Display and a request field only: the choice is stored with Take over and read by the companion.
panel.EFFORTS = {"low", "medium", "high", "default"}
panel.MAX_OPTIONS = 20
-- The executor row: the model that carries out what the chosen model delegates ("same": none).
panel.SAME_LABEL = "Same as planner"
panel.EXECUTOR_EFFORTS = {"same", "low", "medium", "high"}
panel.EXECUTOR_EFFORT_LABELS = {panel.SAME_LABEL, "low", "medium", "high"}

-- Returns the stored choices, or nil and a message when `options` is not a list of
-- {id, label, player?} (at most MAX_OPTIONS, ids distinct).
function panel.set_choices(options, current, notice)
  if type(options) ~= "table" or #options == 0 or #options > panel.MAX_OPTIONS then
    return nil, "options must be a list of 1 to " .. panel.MAX_OPTIONS .. " models"
  end
  local list, seen = {}, {}
  for _, o in ipairs(options) do
    if type(o) ~= "table" or type(o.id) ~= "string" or trim(o.id) == "" or #o.id > panel.MODEL_MAX
       or type(o.label) ~= "string" or trim(o.label) == "" or seen[o.id]
       or (o.player ~= nil and panel.PLAYER_NAMES[o.player] == nil) then
      return nil, "each option needs a distinct id and a label (and player claude, local, codex, agy or gemini)"
    end
    seen[o.id] = true
    list[#list + 1] = {id = o.id, label = panel.shorten(trim(o.label), panel.MODEL_MAX),
                       player = o.player}
  end
  local cur = type(current) == "table" and current or {}
  local d = data()
  d.choices = {options = list,
               current = {id = type(cur.id) == "string" and cur.id or nil,
                          effort = type(cur.effort) == "string" and cur.effort or nil,
                          executor = type(cur.executor) == "string" and cur.executor or nil,
                          executor_effort = type(cur.executor_effort) == "string"
                                            and cur.executor_effort or nil,
                          pause_while_thinking = cur.pause_while_thinking == true},
               notice = type(notice) == "string" and notice ~= "" and panel.shorten(notice, 200) or nil}
  return d.choices
end

function panel.choices()
  return data().choices
end

-- The notice under the drop-downs (a refused Take over) is dropped by the next Take over.
function panel.clear_notice()
  local c = data().choices
  if c then c.notice = nil end
end

-- A new run: no command yet, no thinking count, no rate target until the companion sends this
-- run's (the goal stays: see the top).
function panel.reset_run()
  local d = data()
  d.now = nil
  d.thinking_s = nil
  d.rate_target = nil
  d.rate = nil
  d.usage = nil
end

-- The three lines for a live run: {goal, now, thinking} (each {caption, tooltip}; thinking is
-- nil when the player is not being waited for). `running`: a command is running now; `paused`: the
-- game is paused (the tooltip says whether the game waits or runs on meanwhile).
function panel.lines(running, paused)
  local d = data()
  local out = {}
  local goal = d.goal and ("Goal: " .. d.goal) or "Goal: (none set yet)"
  out.goal = {caption = panel.shorten(goal, panel.GOAL_CUT), tooltip = goal}
  local now
  if d.now then
    now = (running and "Now: " or "Last: ") .. d.now.kind .. (d.now.why and (": " .. d.now.why)
                                                                 or "")
  else
    now = "Now: (no command yet)"
  end
  out.now = {caption = panel.shorten(now, panel.NOW_CUT), tooltip = now}
  if not running then
    local t = "Thinking" .. panel.ELLIPSIS
    if d.thinking_s then t = t .. " " .. d.thinking_s .. " s" end
    out.thinking = {caption = t, tooltip = "The player is deciding what to do next; "
                                           .. panel.meanwhile(paused)}
  end
  return out
end

------------------------------------------------------------------------------ status chip

local COLORS = {
  idle = {r = 0.70, g = 0.70, b = 0.70},      -- grey
  starting = {r = 1.00, g = 0.82, b = 0.30},  -- yellow
  playing = {r = 0.40, g = 0.86, b = 0.40},   -- green
  thinking = {r = 0.50, g = 0.75, b = 1.00},  -- light blue
  handing_back = {r = 1.00, g = 0.55, b = 0.20},  -- orange
}
panel.COLORS = COLORS

-- What the game does while the player thinks: paused, or running on (no pause_while_thinking).
function panel.meanwhile(paused)
  if paused then return "the game is paused meanwhile" end
  return "the game runs on meanwhile and your character stands still"
end

-- The header's status chip for run state `state` (run.lua: idle / requested / running /
-- take_back): {key, caption, tooltip, color}. `running`: a command runs now (while the run is
-- live and none runs: the player is thinking, paused or not); `paused`: the game is paused.
function panel.status(state, running, paused)
  if state == "idle" then
    return {key = "idle", caption = "Idle", color = COLORS.idle,
            tooltip = "You are playing. Type an objective and press Take over."}
  elseif state == "requested" then
    return {key = "starting", caption = "Starting", color = COLORS.starting,
            tooltip = "Take over requested: waiting for the companion to start the player."}
  elseif state == "take_back" then
    return {key = "handing_back", caption = "Handing back", color = COLORS.handing_back,
            tooltip = "Taking back: waiting for the companion to end the run."}
  end
  local back = "\nPress Take back or any movement key to take over."
  if not running then
    local s = data().thinking_s
    return {key = "thinking", caption = "Thinking" .. (s and (" " .. s .. " s") or ""),
            color = COLORS.thinking,
            tooltip = "The player is deciding what to do next; " .. panel.meanwhile(paused) .. "."
                      .. back}
  end
  return {key = "playing", caption = "Playing", color = COLORS.playing,
          tooltip = "The player is playing." .. back}
end

------------------------------------------------------------------------------ progress row

-- Short names for the objective items players name by colour (judge.ITEM_ALIASES); other items:
-- the prototype name with spaces ("iron-gear-wheel" -> "Iron gear wheel").
local ITEM_LABELS = {
  ["automation-science-pack"] = "Red science", ["logistic-science-pack"] = "Green science",
  ["military-science-pack"] = "Military science", ["chemical-science-pack"] = "Blue science",
  ["production-science-pack"] = "Purple science", ["utility-science-pack"] = "Yellow science",
  ["space-science-pack"] = "White science",
}

function panel.item_label(item)
  local label = ITEM_LABELS[item]
  if label then return label end
  local s = item:gsub("-", " ")
  return s:sub(1, 1):upper() .. s:sub(2)
end

-- The companion's rate target for run `run_id` (ap_poll objective_rate: item, per_s, unit "s" |
-- "min"). Replaces the one before; the measured rate is read again.
function panel.set_rate_target(run_id, item, per_s, unit)
  local d = data()
  d.rate_target = {run_id = run_id, item = item, per_s = per_s, unit = unit}
  d.rate = nil
end

-- The target for run `run_id`, or nil (none sent, or sent for another run).
function panel.rate_target(run_id)
  local t = data().rate_target
  if t == nil or run_id == nil or t.run_id ~= run_id then return nil end
  return t
end

-- The measured rate (items per second) of the target's item: read with `read(item)` (nil when it
-- cannot be read), at most once per RATE_EVERY-tick block of game time (kept in
-- storage.panel.rate; gui.on_tick refreshes at each block's start).
function panel.measured_rate(target, read)
  local d = data()
  local r = d.rate
  local block = math.floor(game.tick / panel.RATE_EVERY)
  if r == nil or r.item ~= target.item or math.floor(r.tick / panel.RATE_EVERY) ~= block then
    r = {item = target.item, tick = game.tick, per_s = read(target.item)}
    d.rate = r
  end
  return r.per_s
end

-- The SPM text for the model line ("SPM 12 (limited by red science)"), or nil when it cannot be
-- read or no research needs packs. `read()` -> spm.read's table or nil; asked at most once per
-- RATE_EVERY ticks (display only).
function panel.spm_text(read)
  local d = data()
  local block = math.floor(game.tick / panel.RATE_EVERY)
  local s = d.spm
  if s == nil or math.floor(s.tick / panel.RATE_EVERY) ~= block then
    local r = read()
    local text = nil
    if r ~= nil and r.limited_by ~= nil then
      local n = r.full_set < 10 and string.format("%.1f", r.full_set)
                or string.format("%d", math.floor(r.full_set + 0.5))
      text = "SPM " .. n .. " (limited by " .. panel.item_label(r.limited_by):lower() .. ")"
    end
    s = {tick = game.tick, text = text}
    d.spm = s
  end
  return s.text
end

local function fmt(x)
  if x >= 100 then return string.format("%d", math.floor(x + 0.5)) end
  local s = string.format("%.1f", x)
  return s
end

local function fmt_target(x)
  local s = string.format("%.2f", x):gsub("0+$", ""):gsub("%.$", "")
  return s
end

-- The progress row for `target` at `per_s` measured: {caption, tooltip, value (0..1)}.
function panel.progress(target, per_s)
  local scale = target.unit == "min" and 60 or 1
  local unit = target.unit == "min" and "per min" or "per s"
  local caption = panel.item_label(target.item) .. " " .. fmt(per_s * scale) .. " / "
                  .. fmt_target(target.per_s * scale) .. " " .. unit
  local value = target.per_s > 0 and math.min(1, math.max(0, per_s / target.per_s)) or 0
  return {caption = caption, value = value,
          tooltip = target.item .. " produced by your force on this surface, averaged over the "
                    .. "last game minute (hand-crafting included), against the objective's "
                    .. "target. The objective check itself counts machines' output over 10 "
                    .. "game minutes."}
end

return panel
