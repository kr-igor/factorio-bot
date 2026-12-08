-- Wires the modules to events and RCON commands. No logic of its own.

local bridge = require("scripts.bridge")
local run = require("scripts.run")
local gui = require("scripts.gui")
local observe = require("scripts.observe")

local TAKE_BACK_INPUTS = {
  "autopilot-move-up", "autopilot-move-down", "autopilot-move-left", "autopilot-move-right",
  "autopilot-build", "autopilot-mine", "autopilot-shoot",
}

run.set_on_change(gui.refresh_all)

local function init()
  run.init()
  gui.ensure_all()
end

script.on_init(init)
script.on_configuration_changed(init)

script.on_event({defines.events.on_player_created, defines.events.on_player_joined_game},
  function(event)
    local player = game.get_player(event.player_index)
    if player then gui.ensure(player) end
  end)

script.on_event(defines.events.on_gui_click, gui.on_click)

-- The run's player pressing their own movement / build / mine / shoot keys takes back control.
-- These inputs fire while the game is paused, so this works while Claude is thinking.
local function on_take_back_input(player_index)
  local r = run.current()
  if r.state == "running" and r.player_index == player_index then
    run.request_take_back()
  end
end

for _, name in ipairs(TAKE_BACK_INPUTS) do
  script.on_event(name, function(event) on_take_back_input(event.player_index) end)
end

------------------------------------------------------------------------------ RCON commands

local function run_command_summary()
  return nil -- the action runner (next task) reports its current command here
end

bridge.register("ap_poll", function(args)
  local r = run.current()
  return {
    state = r.state,
    run_id = r.run_id,
    objective = r.objective,
    command = run_command_summary(),
    paused = game.tick_paused,
    tick = game.tick,
  }
end)

bridge.register("ap_start", function(args)
  local run_id = bridge.string_arg(args, "run_id")
  if not run.start(run_id) then
    local r = run.current()
    bridge.fail("no_run", "no requested run " .. run_id .. " (state " .. r.state .. ")")
  end
  return {paused = true}
end)

bridge.register("ap_end", function(args)
  local run_id = bridge.string_arg(args, "run_id")
  local reason = bridge.string_arg(args, "reason")
  local r = run.current()
  if r.state == "idle" or r.run_id ~= run_id then
    bridge.fail("no_run", "no live run " .. run_id .. " (state " .. r.state .. ")")
  end
  run.finish(reason)
  return {}
end)

bridge.register("ap_setup", function(args)
  return observe.setup()
end)

------------------------------------------------------------------------------ test harness only

-- Only when the dev-only autopilot-devtools mod is active (the in-game test server; never a
-- player's run, and the companion flags any extra mod in a run's setup). It lets the server-only
-- harness, which has no connected player, drive the same Take over / key-press paths a player
-- would: autopilot-devtools wraps it in RCON-only dev_* commands.
if script.active_mods["autopilot-devtools"] then
  remote.add_interface("claude-autopilot-test", {
    -- remote.call returns one value, so the results come back as a table.
    take_over = function(player_index, objective)
      local ok, res = run.request(player_index, objective)
      return ok and {ok = true, run_id = res} or {ok = false, error = res}
    end,
    press_input = function(player_index) on_take_back_input(player_index) end,
  })
end
