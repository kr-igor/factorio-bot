-- The run state machine: idle -> requested -> running -> (take_back) -> idle.
--
--   request(player_index, objective)  Take over: idle -> requested; pauses the game.
--   start(run_id, pause_while_thinking)  the companion starts the run: requested -> running.
--                                     pause_while_thinking (ap_start's run option; nil = true):
--                                     true: the game stays paused whenever no command runs (the
--                                     runner pauses it on the tick a command ends); false: the
--                                     game runs from here on, between commands too (the player's
--                                     decision, 2026-12-09: the factory keeps producing while
--                                     Claude thinks; the character stands still meanwhile).
--   pauses_while_thinking()           the live run's option (true when no run or none was given).
--   request_take_back()               the player takes back: requested/running -> take_back; the
--                                     current command is interrupted, then the game unpauses.
--   finish(reason)                    the companion ends the run (ap_end): any -> idle; the
--                                     current command is interrupted, then the game unpauses.
--   note_poll()                       the companion polled (ap_poll).
--   check_take_back_timeout()         on_tick: a take_back that no companion has polled for
--                                     TAKE_BACK_TIMEOUT_TICKS ends itself (reason
--                                     take_back_no_companion). Without it, Take over with no
--                                     companion running, then Take back, would never get back
--                                     to idle. The game runs in take_back, so ticks advance.
--
-- The idle record keeps last_ended = {run_id, reason, tick} of the run that ended last; ap_poll
-- reports it, so a companion that missed the end can tell why its run is gone. It also keeps
-- last_objective (shown by the GUI after the objective box is cleared; not in ap_poll).
--
-- Kept in storage.run. Run ids are "run-<tick>-<player_index>"; they can repeat across maps
-- started from the same seed, so the companion adds a timestamp to its run directory name.

local run = {}

run.TAKE_BACK_TIMEOUT_TICKS = 300

local interrupt = nil -- function(reason): stop the current command and clear what it set
local changed = nil   -- function(): the state changed (refresh the GUI)

function run.set_interrupt(fn) interrupt = fn end
function run.set_on_change(fn) changed = fn end

local function data()
  local r = storage.run
  if r == nil then
    r = {state = "idle"}
    storage.run = r
  end
  return r
end

local function notify()
  if changed then changed() end
end

function run.init()
  data()
end

function run.state()
  return data().state
end

-- The current run record (state, run_id, objective, player_index, ...). Don't modify it.
function run.current()
  return data()
end

-- `choice`: {model = id, effort, executor_model, executor_effort, pause_while_thinking} the
-- window's drop-downs and "Pause while thinking" box showed (nil: none; the companion's own
-- defaults apply); kept in the record for ap_poll.
function run.request(player_index, objective, choice)
  local r = data()
  if r.state ~= "idle" then return false, "busy" end
  if type(objective) ~= "string" then return false, "no_objective" end
  objective = objective:match("^%s*(.-)%s*$")
  if objective == "" then return false, "no_objective" end
  game.tick_paused = true  -- audit: 3
  local pause = type(choice) == "table" and choice.pause_while_thinking
  if type(pause) ~= "boolean" then pause = nil end
  storage.run = {
    state = "requested",
    run_id = string.format("run-%d-%d", game.tick, player_index),
    objective = objective,
    player_index = player_index,
    requested_tick = game.tick,
    choice = type(choice) == "table" and {
      model = choice.model, effort = choice.effort, executor_model = choice.executor_model,
      executor_effort = choice.executor_effort,
      pause_while_thinking = pause} or nil,
  }
  notify()
  return true, storage.run.run_id
end

function run.start(run_id, pause_while_thinking)
  local r = data()
  if r.state ~= "requested" or r.run_id ~= run_id then return false end
  r.state = "running"
  r.started_tick = game.tick
  r.pause_while_thinking = pause_while_thinking ~= false
  game.tick_paused = r.pause_while_thinking  -- audit: 3
  notify()
  return true
end

function run.pauses_while_thinking()
  return data().pause_while_thinking ~= false
end

function run.request_take_back()
  local r = data()
  if r.state ~= "requested" and r.state ~= "running" then return false end
  if interrupt then interrupt("take_back") end
  r.state = "take_back"
  r.take_back_tick = game.tick
  game.tick_paused = false  -- audit: 3
  notify()
  return true
end

function run.finish(reason)
  local r = data()
  if r.state == "idle" then return false end
  if interrupt then interrupt("run_ended") end
  storage.run = {state = "idle",
                 last_ended = {run_id = r.run_id, reason = reason, tick = game.tick},
                 last_objective = r.objective}
  game.tick_paused = false  -- audit: 3
  notify()
  return true
end

function run.note_poll()
  data().last_poll_tick = game.tick
end

function run.check_take_back_timeout()
  local r = data()
  if r.state ~= "take_back" then return end
  local since = math.max(r.take_back_tick or 0, r.last_poll_tick or 0)
  if game.tick - since >= run.TAKE_BACK_TIMEOUT_TICKS then
    run.finish("take_back_no_companion")
  end
end

return run
