-- The player's GUI: the "Autopilot" window. Display and the player's own controls only:
-- nothing here is read by any observation or action (honesty.lua's audit list, item R).
--
-- Where it sits: in player.gui.screen, at the left edge a quarter of the way down the screen, and
-- draggable by its header (the player can move it anywhere). Not in player.gui.top / gui.left
-- (stage 1): those start at the screen's top-left corner, where the debug FPS counter ("show
-- FPS") is drawn over them (plumbing checklist, item 1). The window keeps the location the player
-- drags it to (the element keeps it in the save). Fixed width (WIDTH px).
--
-- The element tree (names without the "autopilot_" prefix):
--
--   window              frame, vertical, width 560, tags {autopilot_gui = VERSION}
--     header            flow, horizontal
--       title           label "Autopilot" (style frame_title), drags the window
--       drag            empty-widget (style draggable_space_header, stretches), drags the window
--       status          label (style bold_label, coloured): the status chip (panel.status)
--       action          button "Take over" (idle) / "Take back" (a run is live)
--       minimise        sprite-button (style frame_action_button): collapse / expand the body
--     body              flow, vertical; hidden while minimised (per player, storage.gui)
--       goal            label (bold_label), wraps onto two lines: "Goal: ..." (run live only)
--       now             label (grey_label), one line: "Now: kind: why" / "Last: ..."
--       usage           label (grey_label), one line: the run's tokens (ap_usage)
--       progress        flow, horizontal (run live and the objective has a rate target only)
--         progress_label  label "Green science 3.8 / 10 per s"
--         progress_bar    progressbar, measured / target
--       objective_row   flow, horizontal (run live only)
--         objective_line    label, the objective on one line
--         objective_toggle  sprite-button (mini_button): show / hide the whole objective
--       objective       text-box: editable while idle; read-only, shown only when expanded,
--                       while a run is live
--       choice_row      flow, horizontal (when the companion has sent its models, ap_models)
--         model_label     label "Model"
--         model_dd        drop-down: the companion's models; enabled while idle only (the choice
--                         goes with Take over; while a run is live it shows the run's model)
--         effort_label    label "Effort"
--         effort_dd       drop-down: low, medium, high, default (the companion's own)
--       exec_row        flow, horizontal (with choice_row): the model that carries out what the
--                       model above delegates (none: the same model, no delegation)
--         exec_label      label "Executor"
--         exec_model_dd   drop-down: "Same as planner", then the companion's models
--         exec_effort_label  label "Effort"
--         exec_effort_dd  drop-down: Same as planner, low, medium, high
--       pause           checkbox "Pause while thinking" (always): enabled while idle only (the
--                       choice goes with Take over; while a run is live it shows the run's).
--                       Default: the player's last choice (prefs), else the companion's setting
--                       (ap_models' current.pause_while_thinking), else off
--       choice_notice   label (red): why a Take over was refused (an unknown model), idle only
--       last            label "Last objective: ..." (idle, after a run)
--       note_row        flow, horizontal (always)
--         note_label    label "Add for the player" (bold_label)
--         note_state    label (grey_label, default-small): "sent" / "seen" for the player's
--                       latest note (hidden before the first)
--         note_toggle   sprite-button (mini_button): show / hide the note box (collapsed by default)
--       note_box        text-box (at most notes.MAX_TEXT characters), shown only when expanded
--       note_buttons    flow, horizontal, shown only when expanded
--         note_rule     button "Add rule": a constraint the player must follow in this game
--         note_lesson   button "Add lesson": a fact about this game
--       The note goes to notes.lua (storage); the companion writes it to this game's adjustments.
--
-- Each refresh computes a model (gui.model, plain data) and writes only what changed into the
-- elements. A window from an older version (no or another tags.autopilot_gui) is rebuilt at its
-- location, keeping the objective text typed into it.
--
-- When a run ends, the objective box is cleared (typing the next objective no longer appends to
-- the old one); the last objective stays readable in a small label under the box and in the box's
-- tooltip.

local run = require("scripts.run")
local panel = require("scripts.panel")
local notes = require("scripts.notes")

local gui = {}

local VERSION = 6
local WINDOW = "autopilot_window"
local HEADER = "autopilot_header"
local TITLE = "autopilot_title"
local DRAG = "autopilot_drag"
local STATUS = "autopilot_status"
local ACTION = "autopilot_action"
local MINIMISE = "autopilot_minimise"
local BODY = "autopilot_body"
local GOAL = "autopilot_goal"
local NOW = "autopilot_now"
local MODEL = "autopilot_model"
local USAGE = "autopilot_usage"
local PROGRESS = "autopilot_progress"
local PROGRESS_LABEL = "autopilot_progress_label"
local PROGRESS_BAR = "autopilot_progress_bar"
local OBJECTIVE_ROW = "autopilot_objective_row"
local OBJECTIVE_LINE = "autopilot_objective_line"
local OBJECTIVE_TOGGLE = "autopilot_objective_toggle"
local OBJECTIVE = "autopilot_objective"
local LAST = "autopilot_last"
local CHOICE_ROW = "autopilot_choice_row"
local MODEL_DD = "autopilot_model_dd"
local EFFORT_DD = "autopilot_effort_dd"
local EXEC_ROW = "autopilot_exec_row"
local EXEC_MODEL_DD = "autopilot_exec_model_dd"
local EXEC_EFFORT_DD = "autopilot_exec_effort_dd"
local PAUSE = "autopilot_pause"
local CHOICE_NOTICE = "autopilot_choice_notice"
local NOTE_ROW = "autopilot_note_row"
local NOTE_LABEL = "autopilot_note_label"
local NOTE_STATE = "autopilot_note_state"
local NOTE_TOGGLE = "autopilot_note_toggle"
local NOTE_BOX = "autopilot_note_box"
local NOTE_BUTTONS = "autopilot_note_buttons"
local NOTE_RULE = "autopilot_note_rule"
local NOTE_LESSON = "autopilot_note_lesson"
-- stage 1's names (gui.top button, gui.left frame), removed from older saves
local OLD_TOGGLE = "autopilot_toggle"
local OLD_FRAME = "autopilot_frame"

local WIDTH = 560
local TEXT_WIDTH = 536  -- the body's width inside the frame's padding
-- Initial location: left edge, this fraction of the screen height down.
local TOP_FRACTION = 0.25

gui.WINDOW, gui.BODY, gui.MINIMISE, gui.VERSION = WINDOW, BODY, MINIMISE, VERSION

-- function() -> true while a command is running (set by control.lua: the runner's live command)
local command_running = function() return false end
function gui.set_command_running(fn) command_running = fn end

-- function(item) -> items per second the run's force produced over the last game minute, or nil
-- when it cannot be read (set by control.lua: production statistics, reads only)
local read_rate = function() return nil end
function gui.set_rate_reader(fn) read_rate = fn end

-- function() -> spm.read's table for the run's force (last game minute), or nil (set by control.lua)
local read_spm = function() return nil end
function gui.set_spm_reader(fn) read_spm = fn end

------------------------------------------------------------------------------ per-player state

-- storage.gui[player_index] = {minimised = bool, objective_open = bool, note_open = bool,
-- model_id?, effort?, executor_id?, executor_effort?, pause_while_thinking?}: the player's own
-- view, drop-down and checkbox choices (mod storage only).
local function prefs(index)
  local all = storage.gui
  if all == nil then
    all = {}
    storage.gui = all
  end
  local p = all[index]
  if p == nil then
    p = {minimised = false, objective_open = false, note_open = false}
    all[index] = p
  end
  return p
end

------------------------------------------------------------------------------ the model

-- The status lines every player's panel shows now ({goal, now, thinking}: {caption, tooltip}
-- each, thinking nil when not thinking), or nil when no run is live (the lines are hidden).
function gui.status_lines()
  if run.state() ~= "running" then return nil end
  return panel.lines(command_running(), game.tick_paused)
end

-- The progress row now ({caption, tooltip, value}), or nil when hidden (no run live, or the
-- objective has no rate target the companion sent for this run, or the rate cannot be read).
function gui.progress()
  local r = run.current()
  if r.state ~= "running" then return nil end
  local target = panel.rate_target(r.run_id)
  if target == nil then return nil end
  local per_s = panel.measured_rate(target, read_rate)
  if per_s == nil then return nil end
  return panel.progress(target, per_s)
end

-- What a window shows, as plain data. `p`: the player's prefs (nil: the defaults, for dev_panel
-- on a server with no player). Reads only.
function gui.model(p, player_index)
  p = p or {minimised = false, objective_open = false, note_open = false}
  local r = run.current()
  local idle = r.state == "idle"
  local running = command_running()
  local m = {
    status = panel.status(r.state, running, game.tick_paused),
    action = {caption = idle and "Take over" or "Take back",
              enabled = idle or r.state == "requested" or r.state == "running"},
    minimised = p.minimised == true,
    note = {expanded = p.note_open == true},
  }
  local latest = player_index and notes.latest(player_index)
  if latest then
    m.note.state = latest.seen and "seen" or "sent"
    m.note.tooltip = (latest.seen and "The companion has taken your last note: "
                      or "Waiting for the companion to pick up your last note: ")
                     .. latest.kind .. ": " .. panel.shorten(latest.text, panel.LAST_CUT)
  end
  local lines = gui.status_lines()
  if lines then
    m.goal, m.now = lines.goal, lines.now
    m.thinking = lines.thinking
  end
  m.model = panel.model_line(not idle)
  if not idle then
    -- "SPM n (limited by x)" rides on the existing model line (no new element)
    local text = panel.spm_text(read_spm)
    if text then
      local tip = "SPM: full science sets the labs consumed per minute (the lowest consumption "
                  .. "among the current research's packs), last game minute."
      if m.model then
        m.model.caption = m.model.caption .. " · " .. text
        m.model.tooltip = m.model.tooltip .. " " .. tip
      else
        m.model = {caption = text, tooltip = tip}
      end
    end
  end
  m.usage = panel.usage_line(not idle)
  m.choice = gui.choice_model(p, r, idle)
  m.pause = gui.pause_model(p, r, idle)
  m.progress = gui.progress()
  if idle then
    m.objective = {editable = true}
    local last = r.last_objective
    if last then
      local reason = r.last_ended and r.last_ended.reason
      m.last = {caption = "Last objective: " .. panel.shorten(last, panel.LAST_CUT),
                tooltip = last .. (reason and ("\n(ended: " .. reason .. ")") or "")}
      m.objective.tooltip = "Last objective: " .. last
    end
  else
    local text = r.objective or ""
    local line = "Objective: " .. text:gsub("%s+", " ")
    m.objective = {editable = false, text = text, expanded = p.objective_open == true,
                   line = {caption = panel.shorten(line, panel.OBJECTIVE_CUT), tooltip = text}}
  end
  return m
end

-- The drop-downs' state: {models = {labels}, efforts, model_index, effort_index, enabled, notice},
-- or nil until the companion has sent its models. Idle: the player's own pick (kept in prefs),
-- else the companion's current; live: the model and effort the run was requested with.
function gui.choice_model(p, r, idle)
  local c = panel.choices()
  if c == nil then return nil end
  local labels = {}
  for i, o in ipairs(c.options) do labels[i] = o.label end
  local want_model, want_effort
  if idle then
    want_model, want_effort = p.model_id or c.current.id, p.effort or c.current.effort
  else
    local pick = r.choice or {}
    want_model, want_effort = pick.model or c.current.id, pick.effort or c.current.effort
  end
  local exec_labels = {panel.SAME_LABEL}
  for i, o in ipairs(c.options) do exec_labels[i + 1] = o.label end
  local want_exec, want_exec_effort
  if idle then
    want_exec, want_exec_effort = p.executor_id or c.current.executor,
                                  p.executor_effort or c.current.executor_effort
  else
    local pick = r.choice or {}
    want_exec = pick.executor_model or c.current.executor
    want_exec_effort = pick.executor_effort or c.current.executor_effort
  end
  local xi, xei = 1, 1
  for i, o in ipairs(c.options) do
    if o.id == want_exec then xi = i + 1 end
  end
  for i, e in ipairs(panel.EXECUTOR_EFFORTS) do
    if e == want_exec_effort then xei = i end
  end
  local mi, ei = 1, #panel.EFFORTS
  for i, o in ipairs(c.options) do
    if o.id == want_model then mi = i end
  end
  for i, e in ipairs(panel.EFFORTS) do
    if e == want_effort then ei = i end
  end
  return {models = labels, efforts = panel.EFFORTS, model_index = mi, effort_index = ei,
          executor_models = exec_labels, executor_efforts = panel.EXECUTOR_EFFORT_LABELS,
          executor_model_index = xi, executor_effort_index = xei,
          enabled = idle, notice = idle and c.notice or nil}
end

gui.PAUSE_TOOLTIP = "The game pauses while the player decides its next move; thinking costs "
                    .. "no game time. Off: the game runs on meanwhile and your character stands "
                    .. "still."

-- The "Pause while thinking" box: {state, enabled}. Idle: the player's last choice, else the
-- companion's setting (ap_models), else off; live: the run's (as started, else as requested).
function gui.pause_model(p, r, idle)
  local c = panel.choices()
  local default = c ~= nil and c.current.pause_while_thinking == true
  local state
  if idle then
    state = p.pause_while_thinking
  elseif r.pause_while_thinking ~= nil then
    state = r.pause_while_thinking
  elseif r.choice then
    state = r.choice.pause_while_thinking
  end
  if state == nil then state = default end
  return {state = state == true, enabled = idle}
end

------------------------------------------------------------------------------ building

local function window_of(player)
  local w = player.gui.screen[WINDOW]
  if w ~= nil and w.valid then return w end
  return nil
end

local function body_of(player)
  local w = window_of(player)
  return w and w[BODY] or nil
end

local function build_window(player, location, typed)
  local w = player.gui.screen.add{type = "frame", name = WINDOW, direction = "vertical",
                                  tags = {autopilot_gui = VERSION}}
  w.style.width = WIDTH
  local header = w.add{type = "flow", name = HEADER, direction = "horizontal"}
  header.style.vertical_align = "center"
  header.style.horizontal_spacing = 6
  local title = header.add{type = "label", name = TITLE, caption = "Autopilot",
                           style = "frame_title", tooltip = "Drag to move this window"}
  title.drag_target = w
  local drag = header.add{type = "empty-widget", name = DRAG, style = "draggable_space_header"}
  drag.style.height = 24
  drag.style.minimal_width = 8
  drag.style.horizontally_stretchable = true
  drag.drag_target = w
  header.add{type = "label", name = STATUS, caption = "", style = "bold_label"}
  -- (the default button is at least 108 px wide: narrower, so the header fits 560 px)
  local button = header.add{type = "button", name = ACTION, caption = "Take over"}
  button.style.minimal_width = 72
  button.style.height = 28
  header.add{type = "sprite-button", name = MINIMISE, style = "frame_action_button",
             sprite = "utility/collapse", tooltip = "Minimise"}

  local body = w.add{type = "flow", name = BODY, direction = "vertical"}
  local goal = body.add{type = "label", name = GOAL, caption = "", style = "bold_label"}
  goal.style.single_line = false
  goal.style.maximal_width = TEXT_WIDTH
  local now = body.add{type = "label", name = NOW, caption = "", style = "grey_label"}
  now.style.single_line = true
  now.style.maximal_width = TEXT_WIDTH
  local model = body.add{type = "label", name = MODEL, caption = "", style = "grey_label"}
  model.style.single_line = true
  model.style.maximal_width = TEXT_WIDTH
  model.visible = false
  local usage = body.add{type = "label", name = USAGE, caption = "", style = "grey_label"}
  usage.style.single_line = true
  usage.style.maximal_width = TEXT_WIDTH
  usage.visible = false
  local prog = body.add{type = "flow", name = PROGRESS, direction = "horizontal"}
  prog.style.vertical_align = "center"
  local pl = prog.add{type = "label", name = PROGRESS_LABEL, caption = ""}
  pl.style.single_line = true
  local bar = prog.add{type = "progressbar", name = PROGRESS_BAR, value = 0}
  bar.style.minimal_width = 60
  bar.style.horizontally_stretchable = true
  local row = body.add{type = "flow", name = OBJECTIVE_ROW, direction = "horizontal"}
  row.style.vertical_align = "center"
  local ol = row.add{type = "label", name = OBJECTIVE_LINE, caption = ""}
  ol.style.single_line = true
  ol.style.maximal_width = TEXT_WIDTH - 24
  ol.style.horizontally_stretchable = true
  row.add{type = "sprite-button", name = OBJECTIVE_TOGGLE, style = "mini_button",
          sprite = "utility/expand", tooltip = "Show the whole objective"}
  local box = body.add{type = "text-box", name = OBJECTIVE, text = typed or ""}
  box.word_wrap = true
  box.style.width = TEXT_WIDTH
  box.style.height = 120
  local crow = body.add{type = "flow", name = CHOICE_ROW, direction = "horizontal"}
  crow.style.vertical_align = "center"
  crow.add{type = "label", name = "autopilot_model_label", caption = "Model", style = "bold_label"}
  local mdd = crow.add{type = "drop-down", name = MODEL_DD, items = {}, selected_index = 0,
                       tooltip = "The model for the next Take over"}
  mdd.style.horizontally_stretchable = true
  crow.add{type = "label", name = "autopilot_effort_label", caption = "Effort", style = "bold_label"}
  crow.add{type = "drop-down", name = EFFORT_DD, items = {}, selected_index = 0,
           tooltip = "The reasoning effort for the next Take over (default: the companion's own)"}
  crow.visible = false
  local xrow = body.add{type = "flow", name = EXEC_ROW, direction = "horizontal"}
  xrow.style.vertical_align = "center"
  xrow.add{type = "label", name = "autopilot_exec_label", caption = "Executor", style = "bold_label"}
  local xdd = xrow.add{type = "drop-down", name = EXEC_MODEL_DD, items = {}, selected_index = 0,
                       tooltip = "The model that carries out the routine work the model above delegates (same: no delegation)"}
  xdd.style.horizontally_stretchable = true
  xrow.add{type = "label", name = "autopilot_exec_effort_label", caption = "Effort", style = "bold_label"}
  xrow.add{type = "drop-down", name = EXEC_EFFORT_DD, items = {}, selected_index = 0,
           tooltip = "The executor's reasoning effort (same: the planner's)"}
  xrow.visible = false
  body.add{type = "checkbox", name = PAUSE, caption = "Pause while thinking", state = false,
           tooltip = gui.PAUSE_TOOLTIP}
  local cn = body.add{type = "label", name = CHOICE_NOTICE, caption = ""}
  cn.style.font_color = {r = 1, g = 0.4, b = 0.3}
  cn.style.maximal_width = TEXT_WIDTH
  cn.style.single_line = false
  cn.visible = false
  local last = body.add{type = "label", name = LAST, caption = ""}
  last.style.maximal_width = TEXT_WIDTH
  last.style.single_line = false
  for _, el in pairs({goal, now, prog, row, last}) do el.visible = false end
  local nrow = body.add{type = "flow", name = NOTE_ROW, direction = "horizontal"}
  nrow.style.vertical_align = "center"
  nrow.add{type = "label", name = NOTE_LABEL, caption = "Add for the player", style = "bold_label",
           tooltip = "Type a rule or a lesson for this game. It is kept with this game only."}
  local ns = nrow.add{type = "label", name = NOTE_STATE, caption = "", style = "grey_label"}
  ns.style.font = "default-small"
  ns.style.horizontally_stretchable = true
  ns.visible = false
  nrow.add{type = "sprite-button", name = NOTE_TOGGLE, style = "mini_button",
           sprite = "utility/expand", tooltip = "Show the box"}
  local nbox = body.add{type = "text-box", name = NOTE_BOX, text = ""}
  nbox.word_wrap = true
  nbox.style.width = TEXT_WIDTH
  nbox.style.height = 56
  nbox.tooltip = "At most " .. notes.MAX_TEXT .. " characters."
  nbox.visible = false
  local nb = body.add{type = "flow", name = NOTE_BUTTONS, direction = "horizontal"}
  nb.add{type = "button", name = NOTE_RULE, caption = "Add rule",
         tooltip = "A constraint the player must follow in this game"}
  nb.add{type = "button", name = NOTE_LESSON, caption = "Add lesson",
         tooltip = "A fact about this game"}
  nb.visible = false

  if location == nil then
    local res = player.display_resolution or {width = 1920, height = 1080}
    location = {x = 0, y = math.floor(res.height * TOP_FRACTION)}
  end
  w.location = location
  return w
end

local function set(el, field, value)
  if el[field] ~= value then el[field] = value end
end

------------------------------------------------------------------------------ refresh

local refresh

local function same_items(a, b)
  if a == nil or #a ~= #b then return false end
  for i = 1, #b do
    if a[i] ~= b[i] then return false end
  end
  return true
end

local function refresh_window(player, w)
  local p = prefs(player.index)
  local m = gui.model(p, player.index)
  local header, body = w[HEADER], w[BODY]

  local chip = header[STATUS]
  set(chip, "caption", m.status.caption)
  set(chip, "tooltip", m.status.tooltip)
  chip.style.font_color = m.status.color
  local button = header[ACTION]
  set(button, "caption", m.action.caption)
  set(button, "enabled", m.action.enabled)  -- audit: R
  local mini = header[MINIMISE]
  set(mini, "sprite", m.minimised and "utility/expand" or "utility/collapse")
  set(mini, "tooltip", m.minimised and "Show the panel" or "Minimise")
  set(body, "visible", not m.minimised)

  for _, name in ipairs({GOAL, NOW}) do
    local line = name == GOAL and m.goal or m.now
    local el = body[name]
    set(el, "visible", line ~= nil)
    set(el, "caption", line and line.caption or "")
    set(el, "tooltip", line and line.tooltip or "")
  end

  local mel = body[MODEL]
  set(mel, "visible", m.model ~= nil)
  set(mel, "caption", m.model and m.model.caption or "")
  set(mel, "tooltip", m.model and m.model.tooltip or "")

  local uel = body[USAGE]
  set(uel, "visible", m.usage ~= nil)
  set(uel, "caption", m.usage and m.usage.caption or "")
  set(uel, "tooltip", m.usage and m.usage.tooltip or "")

  local prog = body[PROGRESS]
  set(prog, "visible", m.progress ~= nil)
  if m.progress then
    set(prog[PROGRESS_LABEL], "caption", m.progress.caption)
    set(prog[PROGRESS_LABEL], "tooltip", m.progress.tooltip)
    set(prog[PROGRESS_BAR], "value", m.progress.value)
    set(prog[PROGRESS_BAR], "tooltip", m.progress.tooltip)
  end

  local o, box, row = m.objective, body[OBJECTIVE], body[OBJECTIVE_ROW]
  if o.editable then
    if box.read_only then
      -- the box was showing a run that has now ended: clear it for the next objective
      box.text = ""
    end
    set(box, "read_only", false)
    set(box, "visible", true)
    set(box, "tooltip", o.tooltip or "")
    set(row, "visible", false)
  else
    set(box, "read_only", true)
    set(box, "text", o.text)
    set(box, "tooltip", "")
    set(box, "visible", o.expanded)
    set(row, "visible", true)
    set(row[OBJECTIVE_LINE], "caption", o.line.caption)
    set(row[OBJECTIVE_LINE], "tooltip", o.line.tooltip)
    set(row[OBJECTIVE_TOGGLE], "sprite", o.expanded and "utility/collapse" or "utility/expand")
    set(row[OBJECTIVE_TOGGLE], "tooltip", o.expanded and "Hide the whole objective"
                                          or "Show the whole objective")
  end

  local ch, crow = m.choice, body[CHOICE_ROW]
  set(crow, "visible", ch ~= nil)
  if ch then
    for _, spec in ipairs({{MODEL_DD, ch.models, ch.model_index}, {EFFORT_DD, ch.efforts, ch.effort_index}}) do
      local dd = crow[spec[1]]
      if not same_items(dd.items, spec[2]) then dd.items = spec[2] end
      set(dd, "selected_index", spec[3])
      set(dd, "enabled", ch.enabled)
    end
    local xrow = body[EXEC_ROW]
    for _, spec in ipairs({{EXEC_MODEL_DD, ch.executor_models, ch.executor_model_index},
                           {EXEC_EFFORT_DD, ch.executor_efforts, ch.executor_effort_index}}) do
      local dd = xrow[spec[1]]
      if not same_items(dd.items, spec[2]) then dd.items = spec[2] end
      set(dd, "selected_index", spec[3])
      set(dd, "enabled", ch.enabled)
    end
  end
  set(body[EXEC_ROW], "visible", ch ~= nil)
  local pause = body[PAUSE]
  set(pause, "state", m.pause.state)
  set(pause, "enabled", m.pause.enabled)  -- audit: R
  local cn = body[CHOICE_NOTICE]
  set(cn, "visible", ch ~= nil and ch.notice ~= nil)
  set(cn, "caption", ch and ch.notice or "")

  local nrow = body[NOTE_ROW]
  local ns = nrow[NOTE_STATE]
  set(ns, "visible", m.note.state ~= nil)
  set(ns, "caption", m.note.state or "")
  set(ns, "tooltip", m.note.tooltip or "")
  set(nrow[NOTE_TOGGLE], "sprite", m.note.expanded and "utility/collapse" or "utility/expand")
  set(nrow[NOTE_TOGGLE], "tooltip", m.note.expanded and "Hide the box" or "Show the box")
  set(body[NOTE_BOX], "visible", m.note.expanded)
  set(body[NOTE_BUTTONS], "visible", m.note.expanded)

  local last = body[LAST]
  set(last, "visible", m.last ~= nil)
  set(last, "caption", m.last and m.last.caption or "")
  set(last, "tooltip", m.last and m.last.tooltip or "")
end

-- What player `player`'s window shows, read back from its elements: {version, status, action,
-- minimised, goal, now, progress, objective_line, objective_expanded, last} (nil: hidden), or nil
-- when the player has no window. Reads only (the devtools' dev_panel, through the test interface).
function gui.captions(player)
  local w = window_of(player)
  if w == nil then return nil end
  local header, body = w[HEADER], w[BODY]
  local function shown(el) return el.visible and el.caption or nil end
  local out = {version = (w.tags or {}).autopilot_gui, status = header[STATUS].caption,
               action = header[ACTION].caption, minimised = not body.visible,
               goal = shown(body[GOAL]), now = shown(body[NOW]), model = shown(body[MODEL]), usage = shown(body[USAGE]), last = shown(body[LAST])}
  if body[PROGRESS].visible then
    out.progress = {caption = body[PROGRESS][PROGRESS_LABEL].caption,
                    value = body[PROGRESS][PROGRESS_BAR].value}
  end
  local crow = body[CHOICE_ROW]
  if crow.visible then
    out.choice = {models = crow[MODEL_DD].items, model_index = crow[MODEL_DD].selected_index,
                  efforts = crow[EFFORT_DD].items, effort_index = crow[EFFORT_DD].selected_index,
                  executor_models = body[EXEC_ROW][EXEC_MODEL_DD].items,
                  executor_model_index = body[EXEC_ROW][EXEC_MODEL_DD].selected_index,
                  executor_efforts = body[EXEC_ROW][EXEC_EFFORT_DD].items,
                  executor_effort_index = body[EXEC_ROW][EXEC_EFFORT_DD].selected_index,
                  enabled = crow[MODEL_DD].enabled and crow[EFFORT_DD].enabled,
                  notice = body[CHOICE_NOTICE].visible and body[CHOICE_NOTICE].caption or nil}
  end
  out.pause = {state = body[PAUSE].state, enabled = body[PAUSE].enabled}
  out.note_state = body[NOTE_ROW][NOTE_STATE].visible and body[NOTE_ROW][NOTE_STATE].caption or nil
  out.note_expanded = body[NOTE_BOX].visible
  if body[OBJECTIVE_ROW].visible then
    out.objective_line = body[OBJECTIVE_ROW][OBJECTIVE_LINE].caption
    out.objective_expanded = body[OBJECTIVE].visible
  end
  return out
end

-- Elements from older versions: stage 1's gui.top button / gui.left frame, removed; a window of
-- another version, rebuilt at its location with the text typed into its objective box.
local function upgrade(player)
  local old = player.gui.top[OLD_TOGGLE]
  if old ~= nil and old.valid then old.destroy() end  -- audit: R
  old = player.gui.left[OLD_FRAME]
  if old ~= nil and old.valid then old.destroy() end  -- audit: R
  local w = window_of(player)
  if w == nil then return nil, nil end
  if (w.tags or {}).autopilot_gui == VERSION then return w, nil end
  local location, typed = w.location, nil
  local f = w[BODY] or w[OLD_FRAME]
  local box = f and f[OBJECTIVE]
  if box ~= nil and box.valid and not box.read_only then typed = box.text end
  w.destroy()  -- audit: R
  return nil, {location = location, typed = typed}
end

function gui.ensure(player)
  local w, keep = upgrade(player)
  if w == nil then
    w = build_window(player, keep and keep.location, keep and keep.typed)
  end
  refresh_window(player, w)
end

-- A window of another version (a save from before; refreshes can come before
-- on_configuration_changed's ensure) is rebuilt first.
refresh = function(player)
  local w = window_of(player)
  if w == nil then return end
  if (w.tags or {}).autopilot_gui ~= VERSION then return gui.ensure(player) end
  refresh_window(player, w)
end

function gui.ensure_all()
  for _, player in pairs(game.players) do gui.ensure(player) end
end

function gui.refresh_all()
  for _, player in pairs(game.players) do refresh(player) end
end

-- While a run is live (requested / running / take_back), every LIVE_EVERY ticks: the whole window
-- again, so it can never stay behind the run (run state, pause or not, thinking, progress). It
-- is cheap: the model is recomputed and only fields that differ are written (see `set`). A
-- player whose window is missing gets it rebuilt. Idle: nothing (the state changes call
-- refresh_all themselves; the game paused: no ticks).
gui.LIVE_EVERY = 60
function gui.on_tick()
  if game.tick % gui.LIVE_EVERY ~= 0 then return end
  if run.state() == "idle" then return end
  for _, player in pairs(game.players) do
    if window_of(player) == nil then gui.ensure(player) else refresh(player) end
  end
end

local function action(player)
  local body = body_of(player)
  local state = run.state()
  if state == "idle" then
    local choice = {}
    local c = panel.choices()
    if c then
      local row = body[CHOICE_ROW]
      local o = c.options[row[MODEL_DD].selected_index]
      local xrow = body[EXEC_ROW]
      local xo = c.options[xrow[EXEC_MODEL_DD].selected_index - 1]
      choice = {model = o and o.id, effort = panel.EFFORTS[row[EFFORT_DD].selected_index],
                executor_model = xo and xo.id or "same",
                executor_effort = panel.EXECUTOR_EFFORTS[xrow[EXEC_EFFORT_DD].selected_index] or "same"}
      panel.clear_notice()
    end
    choice.pause_while_thinking = body[PAUSE].state == true
    local ok, why = run.request(player.index, body[OBJECTIVE].text, choice)
    if not ok and why == "no_objective" then
      player.print("Autopilot: type an objective first.")
      if prefs(player.index).minimised then
        prefs(player.index).minimised = false
        refresh(player)
      end
    end
  elseif state == "requested" or state == "running" then
    run.request_take_back()
  end
end

-- on_gui_selection_state_changed: the player's own pick in a drop-down is kept per player (so a
-- rebuilt window and the next refresh show it again); returns true when it was ours.
function gui.on_selection(event)
  local el = event.element
  if not (el and el.valid) then return false end
  if el.name ~= MODEL_DD and el.name ~= EFFORT_DD and el.name ~= EXEC_MODEL_DD
     and el.name ~= EXEC_EFFORT_DD then return false end
  local c = panel.choices()
  local p = prefs(event.player_index)
  if c and el.name == MODEL_DD then
    local o = c.options[el.selected_index]
    p.model_id = o and o.id or p.model_id
  elseif el.name == EFFORT_DD then
    p.effort = panel.EFFORTS[el.selected_index] or p.effort
  elseif c and el.name == EXEC_MODEL_DD then
    local o = c.options[el.selected_index - 1]
    p.executor_id = o and o.id or "same"
  elseif el.name == EXEC_EFFORT_DD then
    p.executor_effort = panel.EXECUTOR_EFFORTS[el.selected_index] or p.executor_effort
  end
  return true
end

-- on_gui_checked_state_changed: the player's "Pause while thinking" pick is kept per player (the
-- next Take over's default); returns true when it was ours.
function gui.on_checked(event)
  local el = event.element
  if not (el and el.valid) or el.name ~= PAUSE then return false end
  prefs(event.player_index).pause_while_thinking = el.state == true
  return true
end

-- Send the text in the player's note box as a note of `kind`. The box is cleared only when the
-- note was taken; otherwise the player is told why and the text stays.
local REFUSED = {
  blank = "type the note first.",
  too_long = "a note is at most " .. notes.MAX_TEXT .. " characters; shorten it.",
  full = "too many notes are waiting for the companion; try again in a moment.",
}
function gui.send_note(player, kind)
  local body = body_of(player)
  if body == nil then return false end
  local n, why = notes.add(player, kind, body[NOTE_BOX].text)
  if n == nil then
    player.print("Autopilot: " .. (REFUSED[why] or "the note was refused."))
    return false
  end
  body[NOTE_BOX].text = ""
  refresh(player)
  return true
end

-- on_gui_click; returns true when the click was ours.
function gui.on_click(event)
  local el = event.element
  if not (el and el.valid) then return false end
  local player = game.get_player(event.player_index)
  if player == nil then return false end
  if el.name == ACTION then
    action(player)
  elseif el.name == MINIMISE then
    local p = prefs(player.index)
    p.minimised = not p.minimised
    refresh(player)
  elseif el.name == NOTE_TOGGLE then
    local p = prefs(player.index)
    p.note_open = not p.note_open
    refresh(player)
  elseif el.name == NOTE_RULE then
    gui.send_note(player, "rule")
  elseif el.name == NOTE_LESSON then
    gui.send_note(player, "lesson")
  elseif el.name == OBJECTIVE_TOGGLE then
    local p = prefs(player.index)
    p.objective_open = not p.objective_open
    refresh(player)
  else
    return false
  end
  return true
end

return gui
