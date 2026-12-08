-- The player's GUI: an "Autopilot" button at the top left opens a frame with the objective box,
-- the run state and one button: "Take over" when idle, "Take back" while a run is live.

local run = require("scripts.run")

local gui = {}

local TOGGLE = "autopilot_toggle"
local FRAME = "autopilot_frame"
local STATE = "autopilot_state"
local OBJECTIVE = "autopilot_objective"
local ACTION = "autopilot_action"

local STATE_TEXT = {
  idle = "Idle: you are playing.",
  requested = "Take over requested: waiting for the companion.",
  running = "Claude is playing (running). Press Take back or any movement key to take over.",
  take_back = "Taking back: waiting for the companion to end the run.",
}

local function refresh(player)
  local f = player.gui.left[FRAME]
  if f == nil or not f.valid then return end
  local r = run.current()
  local idle = r.state == "idle"
  f[STATE].caption = "State: " .. (STATE_TEXT[r.state] or r.state)
  local box = f[OBJECTIVE]
  box.read_only = not idle
  if not idle then box.text = r.objective or "" end
  local button = f[ACTION]
  button.caption = idle and "Take over" or "Take back"
  button.enabled = idle or r.state == "requested" or r.state == "running"
end

local function build_frame(player)
  local f = player.gui.left.add{type = "frame", name = FRAME, caption = "Claude Autopilot",
                                direction = "vertical"}
  f.add{type = "label", name = STATE, caption = ""}
  local box = f.add{type = "text-box", name = OBJECTIVE, text = ""}
  box.word_wrap = true
  box.style.width = 320
  box.style.height = 80
  f.add{type = "button", name = ACTION, caption = "Take over"}
  return f
end

function gui.ensure(player)
  if player.gui.top[TOGGLE] == nil then
    player.gui.top.add{type = "button", name = TOGGLE, caption = "Autopilot",
                       tooltip = "Claude Autopilot: objective, Take over / Take back"}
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
  local f = player.gui.left[FRAME]
  if f == nil then
    build_frame(player)
  else
    f.visible = not f.visible
  end
  refresh(player)
end

local function action(player)
  local f = player.gui.left[FRAME]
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
