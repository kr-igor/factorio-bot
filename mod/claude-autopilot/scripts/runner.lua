-- The action runner: one command at a time, driven tick by tick, under player rules.
--
--   runner.act(command_id, kind, args)   start a command (ap_act); unpauses the game
--   runner.status(command_id)            its status, reason, report (progress so far), events
--   runner.yield / continue / cancel     the real-time cap and Claude's cancel
--   runner.interrupt(reason)             run.lua's hook: take_back, run_ended
--   runner.on_tick / on_path / on_damaged / on_died   from control.lua's events
--
-- On every end (finished, blocked, interrupted) the runner calls the action's stop(ctx), which
-- clears every state the action set, and pauses the game in the same tick, before returning.
--
-- Action module contract (scripts/actions/*.lua):
--   interrupt_on = {"damaged", ...}       interrupts besides take_back / died / run_ended
--   start(ctx, args) -> nil                accepted, runs from the next tick
--                     | {error=code, detail=...}  refused, nothing changed (bad_args)
--                     | {status=..., reason=...}  accepted and ended at once (no tick runs)
--   tick(ctx)        -> nil | {status, reason?, report?}
--   on_event(ctx, name, event) -> same as tick   (name: "path")
--   report(ctx)      -> table                    progress so far
--   stop(ctx)                                   clear walking / mining state
-- ctx = {player = LuaPlayer or nil, character = LuaEntity, slot = the command's own storage}.
-- The runner adds `ticks` (game ticks the command ran) to every report.
--
-- The character driven is the run's player's character. On the in-game test server there is no
-- player: the test interface (control.lua, only with autopilot-devtools) names a test character.

local bridge = require("scripts.bridge")
local run = require("scripts.run")

local runner = {}

local HISTORY = 50 -- ended commands kept for ap_status

local kinds = {}

function runner.register(name, module)
  kinds[name] = module
end

local function data()
  local r = storage.runner
  if r == nil then
    r = {live = nil, commands = {}, order = {}}
    storage.runner = r
  end
  return r
end

function runner.init()
  data()
end


-- The run's player (nil on the test server) and the character the runner drives.
function runner.resolve()
  local r = run.current()
  local player = nil
  local idx = r.player_index
  if type(idx) == "number" and idx >= 1 then player = game.get_player(idx) end
  local character = player and player.valid and player.character or nil
  if character == nil or not character.valid then
    local tc = storage.test_character
    character = (tc and tc.valid) and tc or nil
  end
  return player, character
end

local function event(cmd, name, reason, extra)
  local e = {tick = game.tick, event = name, reason = reason}
  if extra then for k, v in pairs(extra) do e[k] = v end end
  cmd.events[#cmd.events + 1] = e
end

-- ctx.note(name, extra) adds an event to the command's event list.
local function make_ctx(cmd, player, character)
  return {player = player, character = character, slot = cmd.slot,
          note = function(name, extra) event(cmd, name, nil, extra) end}
end

local function ctx_of(cmd)
  local player, character = runner.resolve()
  return make_ctx(cmd, player, character)
end

local function report_of(cmd, ctx, report)
  local module = kinds[cmd.kind]
  if report == nil and module and module.report then
    local ok, res = pcall(module.report, ctx or ctx_of(cmd))
    report = ok and res or {}
  end
  report = report or {}
  report.ticks = cmd.ticks
  return report
end

-- End the live command: stop what it set, record, pause, in this tick.
local function finish(cmd, status, reason, report, ctx)
  ctx = ctx or ctx_of(cmd)
  local module = kinds[cmd.kind]
  if module and module.stop then
    local ok, err = pcall(module.stop, ctx)
    if not ok then log("[claude-autopilot] stop failed for " .. cmd.kind .. ": " .. tostring(err)) end
  end
  cmd.report = report_of(cmd, ctx, report)
  cmd.status = status
  cmd.reason = reason
  cmd.ended_tick = game.tick
  event(cmd, status, reason)
  local d = data()
  if d.live == cmd then d.live = nil end
  game.tick_paused = true  -- audit: 3
end

local function end_with(cmd, res, ctx)
  finish(cmd, res.status, res.reason, res.report, ctx)
end

local function remember(cmd)
  local d = data()
  d.commands[cmd.command_id] = cmd
  d.order[#d.order + 1] = cmd.command_id
  while #d.order > HISTORY do
    local old = table.remove(d.order, 1)
    if d.live == nil or d.live.command_id ~= old then d.commands[old] = nil end
  end
end

local refuse = bridge.fail

local function guarded(cmd, ctx, fn, ...)
  local ok, res = pcall(fn, ...)
  if ok then return res end
  log("[claude-autopilot] " .. cmd.kind .. " failed: " .. tostring(res))
  return {status = "blocked", reason = "internal_error", report = {error = tostring(res)}}
end

---------------------------------------------------------------------------- protocol

function runner.act(command_id, kind, args)
  if run.state() ~= "running" then refuse("no_run", "state is " .. run.state()) end
  local module = kinds[kind]
  if module == nil then refuse("unknown_kind", tostring(kind)) end
  local d = data()
  if d.commands[command_id] then refuse("bad_args", "command_id " .. command_id .. " already used") end
  local live = d.live
  if live and live.status == "running" then
    refuse("busy", "command " .. live.command_id .. " is running")
  end
  local player, character = runner.resolve()
  if character == nil then refuse("no_character", "the run's player has no character") end

  local cmd = {command_id = command_id, kind = kind, args = args, status = "running",
               events = {}, ticks = 0, slot = {}, started_tick = game.tick}
  event(cmd, "started")
  local ctx = make_ctx(cmd, player, character)
  local res = guarded(cmd, ctx, module.start, ctx, args)
  if res and res.error then refuse(res.error, res.detail) end

  -- Accepted: a yielded command still live is superseded by this one.
  if live then finish(live, "interrupted", "superseded") end
  remember(cmd)
  d.live = cmd
  if res and res.status then
    end_with(cmd, res, ctx) -- ended at once; the game stays paused
  else
    game.tick_paused = false  -- audit: 3
  end
  return {accepted = true, command_id = command_id}
end

local function get(command_id)
  local cmd = data().commands[command_id]
  if cmd == nil then refuse("unknown_command_id", tostring(command_id)) end
  return cmd
end

function runner.status(command_id)
  local cmd = get(command_id)
  local report = cmd.report
  if data().live == cmd then report = report_of(cmd, nil, nil) end
  return {command_id = cmd.command_id, status = cmd.status, reason = cmd.reason,
          report = report, events = cmd.events, tick = game.tick}
end

function runner.yield(command_id)
  local cmd = get(command_id)
  if cmd.status == "running" then
    cmd.status = "yielded"
    event(cmd, "yielded")
    game.tick_paused = true  -- audit: 3
  end
  return runner.status(command_id)
end

function runner.continue(command_id)
  local cmd = get(command_id)
  if cmd.status ~= "yielded" then
    refuse("bad_args", "command " .. command_id .. " is " .. cmd.status .. ", not yielded")
  end
  if run.state() ~= "running" then refuse("no_run", "state is " .. run.state()) end
  cmd.status = "running"
  event(cmd, "continued")
  game.tick_paused = false  -- audit: 3
  return runner.status(command_id)
end

function runner.cancel(command_id)
  local cmd = get(command_id)
  if cmd.status == "running" or cmd.status == "yielded" then
    finish(cmd, "interrupted", "cancelled")
  end
  return runner.status(command_id)
end

-- For ap_poll: the live command, or nil.
function runner.summary()
  local cmd = data().live
  if cmd == nil then return nil end
  return {command_id = cmd.command_id, kind = cmd.kind, status = cmd.status}
end

---------------------------------------------------------------------------- interrupts / events

function runner.interrupt(reason)
  local cmd = data().live
  if cmd then finish(cmd, "interrupted", reason) end
end

local function declares(cmd, name)
  local module = kinds[cmd.kind]
  for _, n in ipairs(module and module.interrupt_on or {}) do
    if n == name then return true end
  end
  return false
end

function runner.on_tick()
  local cmd = data().live
  if cmd == nil or cmd.status ~= "running" then return end
  local ctx = ctx_of(cmd)
  if ctx.character == nil then
    finish(cmd, "interrupted", "died", nil, ctx)
    return
  end
  cmd.ticks = cmd.ticks + 1
  local res = guarded(cmd, ctx, kinds[cmd.kind].tick, ctx)
  if res then end_with(cmd, res, ctx) end
end

-- on_script_path_request_finished: handed to the live command's action.
function runner.on_path(ev)
  local cmd = data().live
  if cmd == nil then return end
  local module = kinds[cmd.kind]
  if not module.on_event then return end
  local ctx = ctx_of(cmd)
  local res = guarded(cmd, ctx, module.on_event, ctx, "path", ev)
  if res then end_with(cmd, res, ctx) end
end

local function is_our_character(entity)
  if entity == nil then return false end
  local _, character = runner.resolve()
  return character ~= nil and entity == character
end

function runner.on_damaged(ev)
  local cmd = data().live
  if cmd == nil or not declares(cmd, "damaged") then return end
  if is_our_character(ev.entity) then finish(cmd, "interrupted", "damaged") end
end

-- on_player_died (player_index) or on_entity_died (entity): the run's character died.
function runner.on_died(ev)
  local cmd = data().live
  if cmd == nil then return end
  local mine = false
  if ev.player_index ~= nil then
    mine = ev.player_index == run.current().player_index
  else
    local tc = storage.test_character
    mine = ev.entity ~= nil and tc ~= nil and ev.entity == tc
    if not mine then
      local player = runner.resolve()
      mine = player ~= nil and ev.entity ~= nil and player.character == ev.entity
    end
  end
  if mine then finish(cmd, "interrupted", "died") end
end

-- A new run starts with no command history (ap_start): command ids are per run.
function runner.reset()
  local d = data()
  if d.live then finish(d.live, "interrupted", "run_ended") end
  storage.runner = nil
  data()
end

return runner
