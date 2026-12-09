-- The player's GUI: a small window with an "Autopilot" button; the button shows / hides the panel
-- below it with the objective box, the run state, the last run's objective and one button:
-- "Take over" when idle, "Take back" while a run is live.
--
-- Where it sits: in player.gui.screen, at the left edge a quarter of the way down the screen, and
-- draggable by its "Claude Autopilot" title (the player can move it anywhere). Not in
-- player.gui.top / gui.left (stage 1): those start at the screen's top-left corner, where the debug
-- FPS counter ("show FPS") is drawn over them and covered the button (plumbing checklist, item 1).
-- A mod_gui button flow or a sprite button in gui.top would sit in the same corner, so neither
-- avoids it. The window keeps the location the player drags it to (the element keeps it in the
-- save). Older saves' gui.top button / gui.left frame are removed by ensure().
--
-- When a run ends, the objective box is cleared (typing the next objective no longer appends to
-- the old one); the last objective stays readable in a small label under the box and in the box's
-- tooltip.
--
-- While a run is live, three status lines under the state (panel.lua, display only): "Goal:"
-- (Claude's short-term goal), "Now:" / "Last:" (the command and its why) and "Thinking… 42 s"
-- (while the paused game waits for Claude). Each is one line, cut with an ellipsis at
-- panel.LINE_MAX characters (320 px at the default UI scale), the whole text in its tooltip.

local run = require("scripts.run")
local panel = require("scripts.panel")

local gui = {}

local WINDOW = "autopilot_window"
local HEADER = "autopilot_header"
local TITLE = "autopilot_title"
local TOGGLE = "autopilot_toggle"
local FRAME = "autopilot_frame" -- the panel (a flow inside the window), shown / hidden by TOGGLE
local STATE = "autopilot_state"
local OBJECTIVE = "autopilot_objective"
local LAST = "autopilot_last"
local ACTION = "autopilot_action"
local GOAL = "autopilot_goal"
local NOW = "autopilot_now"
local THINKING = "autopilot_thinking"
local LINE_WIDTH = 320

-- function() -> true while a command is running (set by control.lua: the runner's live command)
local command_running = function() return false end
function gui.set_command_running(fn) command_running = fn end

gui.WINDOW, gui.TOGGLE, gui.FRAME = WINDOW, TOGGLE, FRAME

local LAST_MAX_CHARS = 60
-- Initial location: left edge, this fraction of the screen height down.
local TOP_FRACTION = 0.25

local STATE_TEXT = {
  idle = "Idle: you are playing.",
  requested = "Take over requested: waiting for the companion.",
  running = "Claude is playing (running). Press Take back or any movement key to take over.",
  take_back = "Taking back: waiting for the companion to end the run.",
}

local function window_of(player)
  local w = player.gui.screen[WINDOW]
  if w ~= nil and w.valid then return w end
  return nil
end

local function panel_of(player)
  local w = window_of(player)
  return w and w[FRAME] or nil
end

local function short(text)
  if #text <= LAST_MAX_CHARS then return text end
  return text:sub(1, LAST_MAX_CHARS - 3) .. "..."
end

local function refresh(player)
  local f = panel_of(player)
  if f == nil then return end
  local r = run.current()
  local idle = r.state == "idle"
  f[STATE].caption = "State: " .. (STATE_TEXT[r.state] or r.state)
  local box = f[OBJECTIVE]
  if idle and box.read_only then
    -- the box was showing a run that has now ended: clear it for the next objective
    box.text = ""
  end
  box.read_only = not idle
  if not idle then box.text = r.objective or "" end
  local last = f[LAST]
  local last_objective = idle and r.last_objective or nil
  if last_objective then
    local reason = r.last_ended and r.last_ended.reason
    last.caption = "Last objective: " .. short(last_objective)
    last.tooltip = last_objective .. (reason and ("\n(ended: " .. reason .. ")") or "")
    box.tooltip = "Last objective: " .. last_objective
  else
    last.caption = ""
    last.tooltip = ""
    box.tooltip = ""
  end
  last.visible = last_objective ~= nil
  local button = f[ACTION]
  button.caption = idle and "Take over" or "Take back"
  button.enabled = idle or r.state == "requested" or r.state == "running"  -- audit: R
  local lines = gui.status_lines()
  for name, key in pairs({[GOAL] = "goal", [NOW] = "now", [THINKING] = "thinking"}) do
    local el = f[name]
    if el ~= nil then
      local line = lines and lines[key]
      el.visible = line ~= nil
      local caption, tooltip = line and line.caption or "", line and line.tooltip or ""
      if el.caption ~= caption then el.caption = caption end
      if el.tooltip ~= tooltip then el.tooltip = tooltip end
    end
  end
end

-- The status lines every player's panel shows now ({goal, now, thinking}: {caption, tooltip}
-- each, thinking nil when not thinking), or nil when no run is live (the lines are hidden).
function gui.status_lines()
  if run.state() ~= "running" then return nil end
  return panel.lines(command_running(), game.tick_paused)
end

-- What player `player`'s panel shows: {state, goal, now, thinking} captions (nil: hidden), or
-- nil when the player has no panel. Reads only (the devtools' dev_panel, through the test
-- interface).
function gui.captions(player)
  local f = panel_of(player)
  if f == nil then return nil end
  local out = {state = f[STATE].caption}
  for name, key in pairs({[GOAL] = "goal", [NOW] = "now", [THINKING] = "thinking"}) do
    local el = f[name]
    if el ~= nil and el.visible then out[key] = el.caption end
  end
  return out
end

local function status_label(f, name, index)
  local el = f.add{type = "label", name = name, caption = "", index = index}
  el.style.maximal_width = LINE_WIDTH
  el.style.single_line = true
  el.visible = false
  return el
end

local function build_panel(window)
  local f = window.add{type = "flow", name = FRAME, direction = "vertical"}
  f.visible = false
  f.add{type = "label", name = STATE, caption = ""}
  status_label(f, GOAL)
  status_label(f, NOW)
  status_label(f, THINKING)
  local box = f.add{type = "text-box", name = OBJECTIVE, text = ""}
  box.word_wrap = true
  box.style.width = 320
  box.style.height = 80
  local last = f.add{type = "label", name = LAST, caption = ""}
  last.style.maximal_width = 320
  last.style.single_line = false
  last.visible = false
  f.add{type = "button", name = ACTION, caption = "Take over"}
  return f
end

local function build_window(player)
  local w = player.gui.screen.add{type = "frame", name = WINDOW, direction = "vertical"}
  local header = w.add{type = "flow", name = HEADER, direction = "horizontal"}
  header.add{type = "button", name = TOGGLE, caption = "Autopilot",
             tooltip = "Claude Autopilot: objective, Take over / Take back"}
  local title = header.add{type = "label", name = TITLE, caption = "Claude Autopilot",
                           tooltip = "Drag to move this window"}
  title.drag_target = w
  build_panel(w)
  local res = player.display_resolution or {width = 1920, height = 1080}
  w.location = {x = 0, y = math.floor(res.height * TOP_FRACTION)}
  return w
end

-- Elements from stage 1 (gui.top button, gui.left frame), removed when a save is upgraded.
local function remove_old(player)
  local old = player.gui.top[TOGGLE]
  if old ~= nil and old.valid then old.destroy() end  -- audit: R
  old = player.gui.left[FRAME]
  if old ~= nil and old.valid then old.destroy() end  -- audit: R
end

function gui.ensure(player)
  remove_old(player)
  if window_of(player) == nil then build_window(player) end
  -- a window from before the status lines: add them after the state label
  local f = panel_of(player)
  if f ~= nil and f[GOAL] == nil then
    local idx = f[STATE] and f[STATE].get_index_in_parent() or 1
    for i, name in ipairs({GOAL, NOW, THINKING}) do status_label(f, name, idx + i) end
  end
  refresh(player)
end

function gui.ensure_all()
  for _, player in pairs(game.players) do gui.ensure(player) end
end

function gui.refresh_all()
  for _, player in pairs(game.players) do refresh(player) end
end

local function toggle(player)
  if window_of(player) == nil then build_window(player) end
  local f = panel_of(player)
  f.visible = not f.visible
  refresh(player)
end

local function action(player)
  local f = panel_of(player)
  local state = run.state()
  if state == "idle" then
    local ok, why = run.request(player.index, f[OBJECTIVE].text)
    if not ok and why == "no_objective" then
      player.print("Claude Autopilot: type an objective first.")
    end
  elseif state == "requested" or state == "running" then
    run.request_take_back()
  end
end

-- on_gui_click; returns true when the click was ours.
function gui.on_click(event)
  local el = event.element
  if not (el and el.valid) then return false end
  local player = game.get_player(event.player_index)
  if player == nil then return false end
  if el.name == TOGGLE then
    toggle(player)
  elseif el.name == ACTION then
    action(player)
  else
    return false
  end
  return true
end

return gui
